"""Lookup jobs in Supabase (public.lookups, server-only): status updates, the privacy check on
every result, and the daily queue (the fallback when live lookups don't fit the free worker).
Shared by the worker (worker.py) and the daily CI job; no web framework needed here."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import httpx


def _rest() -> tuple[str, dict]:
    from tripwire.publish import auth_headers, project_url

    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    return project_url(os.environ["SUPABASE_URL"]) + "/rest/v1", auth_headers(key)


def update(job_id: str, **fields) -> None:
    base, headers = _rest()
    fields["updated_at"] = datetime.now(UTC).isoformat()
    r = httpx.patch(f"{base}/lookups", params={"id": f"eq.{job_id}"}, json=fields,
                    headers={**headers, "Content-Type": "application/json"}, timeout=20)  # fmt: skip
    r.raise_for_status()


def check_result(result: dict) -> None:
    """The same check as the site's data: companies only, no drafts, labels or the config's name."""
    from tripwire.publish import check_public

    # a lookup's verdict (PURSUE NOW / WATCH / NOT A FIT) is public output, not a hand label
    check_public(
        {"lookup": [result]},
        [os.environ.get("TRIPWIRE_PRIVATE_CONFIG", "")],
        allow=frozenset({"verdict"}),
    )


def run_daily_queue(limit: int = 10) -> tuple[int, int]:
    """Run lookups the site queued for the daily job (status 'daily'), oldest first, in this process.
    Used when live lookups don't fit the free worker; the site then says "Added to tomorrow's run"."""
    from tripwire import lookup as lk
    from tripwire.config import load_config

    base, headers = _rest()
    r = httpx.get(f"{base}/lookups", params={"select": "id,query,domain", "status": "eq.daily",
                  "order": "created_at.asc", "limit": str(limit)}, headers=headers, timeout=20)  # fmt: skip
    r.raise_for_status()
    cfg = load_config(os.environ["TRIPWIRE_PRIVATE_CONFIG"])
    done = failed = 0
    for row in r.json():
        update(row["id"], status="running", started_at=datetime.now(UTC).isoformat())
        try:
            result = json.loads(
                lk.lookup(cfg, row["query"], row.get("domain"), public=True).to_json()
            )
            check_result(result)
            update(row["id"], status="done", result=result, cost_usd=result.get("cost_usd"))
            done += 1
        except Exception as e:
            update(row["id"], status="failed", error=type(e).__name__)
            failed += 1
    return done, failed
