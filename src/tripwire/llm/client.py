"""Claude wrapper: structured output, disk cache, spend caps checked before every call."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TypeVar

import anthropic
from pydantic import BaseModel, SecretStr

from tripwire.http import OfflineCacheMiss
from tripwire.spend import SpendGuard

HAIKU = "claude-haiku-5-5"
# USD per million tokens: (input, output). Haiku 5.5 prices apply to prompts up to 100K tokens.
PRICES_PER_MTOK = {HAIKU: (0.10, 0.50)}
CHARS_PER_TOKEN_ESTIMATE = 3.0  # conservative: real English HTML-text is ~4 chars/token

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES_PER_MTOK[model]
    return (input_tokens * pin + output_tokens * pout) / 1_000_000


class LLM:
    def __init__(
        self,
        spend: SpendGuard,
        cache_dir: Path,
        api_key: SecretStr | None,
        *,
        offline: bool = False,
    ) -> None:
        self.spend = spend
        self.cache_dir = cache_dir / "llm"
        self.offline = offline
        # 60s per attempt (the SDK default is 10 minutes, which once held a discovery run for ~50)
        self._client = (
            anthropic.Anthropic(api_key=api_key.get_secret_value(), timeout=60.0, max_retries=2)
            if api_key
            else None
        )
        self.cache_hits = 0

    def parse(
        self,
        *,
        bucket: str,
        system: str,
        user: str,
        output_model: type[T],
        max_tokens: int = 4000,
        model: str = HAIKU,
        cache_key: str | None = None,
    ) -> T:
        """`cache_key` overrides the default (hash of the full prompt), e.g. so a news page whose
        set of links hasn't changed reuses yesterday's answer even if other page text changed."""
        schema = output_model.model_json_schema()
        key = hashlib.sha256(
            json.dumps(
                [model, system, cache_key or user, schema, max_tokens], sort_keys=True
            ).encode()
        ).hexdigest()
        path = self.cache_dir / f"{key}.json"
        if path.exists():
            self.cache_hits += 1
            return output_model.model_validate_json(json.loads(path.read_text())["output"])
        if self.offline:
            raise OfflineCacheMiss(f"[offline] LLM response not cached ({bucket})")
        if self._client is None:
            raise LLMError("ANTHROPIC_API_KEY is not set (see .env.example)")

        # Worst case: every output token is used. Checked against the caps BEFORE calling.
        est_in = (len(system) + len(user)) / CHARS_PER_TOKEN_ESTIMATE
        est = cost_usd(model, int(est_in), max_tokens)
        self.spend.reserve_claude(est, bucket=bucket)  # raises SpendCapExceeded if over a cap
        try:
            # messages.create (not .parse) so we always get usage back, even when the JSON
            # is cut off: a billed call must always be recorded against the cap.
            resp = self._client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={
                    "effort": "low",
                    "format": {
                        "type": "json_schema",
                        "schema": anthropic.transform_schema(output_model),
                    },
                },
            )
        except anthropic.APIError as exc:  # timeouts, overload, connection drops
            self.spend.release_claude(est)
            raise LLMError(f"Claude call failed ({type(exc).__name__}, bucket {bucket})") from exc
        except Exception:
            self.spend.release_claude(est)
            raise
        usage = resp.usage
        self.spend.settle_claude(
            est,
            cost_usd(model, usage.input_tokens, usage.output_tokens),
            usage.input_tokens,
            usage.output_tokens,
            bucket=bucket,
        )
        if resp.stop_reason == "refusal":
            raise LLMError("Refused")
        if resp.stop_reason == "max_tokens":
            raise LLMError(f"Output hit max_tokens={max_tokens} (bucket {bucket})")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            parsed = output_model.model_validate_json(text)
        except ValueError as exc:
            raise LLMError(f"Invalid JSON from model: {exc}") from exc
        out = parsed
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": model, "output": out.model_dump_json()}))
        return out
