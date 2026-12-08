"""Hard per-run spend caps. Code asks `guard.check(...)` BEFORE a paid call and
`guard.record(...)` after it. Going over a cap raises, so a bug can't run up a bill."""

from __future__ import annotations

import threading
from collections import Counter
from dataclasses import dataclass, field

from tripwire.config import Caps


class SpendCapExceeded(RuntimeError):
    pass


@dataclass
class SpendGuard:
    caps: Caps
    claude_usd: float = 0.0
    claude_input_tokens: int = 0
    claude_output_tokens: int = 0
    claude_calls: int = 0
    # Spend per purpose, e.g. {"careers_haiku": 0.031}. Some purposes have their own sub-cap.
    claude_by_bucket: Counter[str] = field(default_factory=Counter)
    apollo_people_calls: int = 0
    apollo_jobs_calls: int = 0
    # Money promised to calls that are still in flight (several pages are read in parallel).
    claude_reserved: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # -- Claude -------------------------------------------------------------

    def bucket_cap(self, bucket: str) -> float | None:
        return {
            "careers_haiku": self.caps.careers_haiku_usd,
            "events_haiku": self.caps.events_haiku_usd,
            "research_haiku": self.caps.research_haiku_usd,
            "copy_haiku": self.caps.copy_haiku_usd,
            "discovery_haiku": self.caps.discovery_haiku_usd,
        }.get(bucket)

    def reserve_claude(self, estimated_usd: float, bucket: str = "other") -> None:
        """Atomically check the caps and hold `estimated_usd` until `settle_claude`."""
        with self._lock:
            self.check_claude(estimated_usd + self.claude_reserved, bucket)
            self.claude_reserved += estimated_usd

    def settle_claude(
        self,
        estimated_usd: float,
        usd: float,
        input_tokens: int,
        output_tokens: int,
        bucket: str = "other",
    ) -> None:
        with self._lock:
            self.claude_reserved -= estimated_usd
            self.record_claude(usd, input_tokens, output_tokens, bucket)

    def release_claude(self, estimated_usd: float) -> None:
        with self._lock:
            self.claude_reserved -= estimated_usd

    def check_claude(self, estimated_usd: float, bucket: str = "other") -> None:
        if self.claude_usd + estimated_usd > self.caps.claude_usd:
            raise SpendCapExceeded(
                f"Claude cap ${self.caps.claude_usd:.2f} would be exceeded "
                f"(spent ${self.claude_usd:.4f}, next call ~${estimated_usd:.4f})"
            )
        cap = self.bucket_cap(bucket)
        if cap is not None and self.claude_by_bucket[bucket] + estimated_usd > cap:
            raise SpendCapExceeded(
                f"Claude '{bucket}' cap ${cap:.2f} would be exceeded "
                f"(spent ${self.claude_by_bucket[bucket]:.4f}, next call ~${estimated_usd:.4f})"
            )

    def record_claude(
        self, usd: float, input_tokens: int = 0, output_tokens: int = 0, bucket: str = "other"
    ) -> None:
        self.claude_usd += usd
        self.claude_by_bucket[bucket] += usd
        self.claude_input_tokens += input_tokens
        self.claude_output_tokens += output_tokens
        self.claude_calls += 1

    # -- Apollo -------------------------------------------------------------

    def check_apollo_people(self) -> None:
        if self.apollo_people_calls >= self.caps.apollo_people_calls:
            raise SpendCapExceeded(f"Apollo people cap ({self.caps.apollo_people_calls}) reached")

    def record_apollo_people(self) -> None:
        self.apollo_people_calls += 1

    def check_apollo_jobs(self) -> None:
        if self.apollo_jobs_calls >= self.caps.apollo_jobs_calls:
            raise SpendCapExceeded(f"Apollo jobs cap ({self.caps.apollo_jobs_calls}) reached")

    def record_apollo_jobs(self) -> None:
        self.apollo_jobs_calls += 1
