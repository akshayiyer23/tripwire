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


# A job board that failed for a reason a later run can fix: the feed refused us (Workday rate-limits
# cloud IPs) or the site blocked the server. "No public feed" or "no website" won't change overnight.
RETRYABLE_BOARD = ("hiring: ats_feed_failed", "hiring: homepage_http_")


def board_retry_worth_it(result: dict) -> bool:
    return any(n.startswith(RETRYABLE_BOARD) for n in result.get("could_not_check") or [])


def queue_board(job_id: str) -> bool:
    """Queue the firm of lookup `job_id` for the next daily run, which reads its job board in full
    from GitHub's runners. A separate row (status board_daily), so today's result stays visible;
    one pending row per firm."""
    base, headers = _rest()
    row = httpx.get(f"{base}/lookups", params={"id": f"eq.{job_id}", "select": "query,domain,query_hash"},
                    headers=headers, timeout=20).json()  # fmt: skip
    if not row:
        return False
    row = row[0]
    pending = httpx.get(f"{base}/lookups", params={"query_hash": f"eq.{row['query_hash']}", "status": "eq.board_daily",
                        "select": "id"}, headers=headers, timeout=20).json()  # fmt: skip
    if not pending:
        httpx.post(f"{base}/lookups", json={"id": f"{job_id}-board", "query": row["query"], "domain": row.get("domain"),
                   "query_hash": row["query_hash"], "mode": "daily", "status": "board_daily", "progress": []},
                   headers={**headers, "Content-Type": "application/json"}, timeout=20).raise_for_status()  # fmt: skip
    return True


def run_daily_queue(limit: int = 10) -> tuple[int, int]:
    """In the daily CI run, oldest first:
    - status 'daily': lookups the site queued when live lookups are switched to the daily run
    - status 'board_daily': live lookups whose job board failed; rerun here (GitHub's runners read
      Workday fine) and stored as the firm's newest finished lookup, which the site then shows."""
    from tripwire import lookup as lk
    from tripwire.config import load_config

    base, headers = _rest()
    r = httpx.get(f"{base}/lookups", params={"select": "id,query,domain,query_hash,status",
                  "status": "in.(daily,board_daily)", "order": "created_at.asc", "limit": str(limit)},
                  headers=headers, timeout=20)  # fmt: skip
    r.raise_for_status()
    cfg = load_config(os.environ["TRIPWIRE_PRIVATE_CONFIG"])
    done = failed = 0
    for row in r.json():
        kind = row["status"]  # read before it's marked running
        update(row["id"], status="running", started_at=datetime.now(UTC).isoformat())
        try:
            res = lk.lookup(cfg, row["query"], row.get("domain"), fresh=True, public=True)
            result = json.loads(res.to_json())
            check_result(result)
            if kind == "board_daily":
                httpx.post(f"{base}/lookups", json={"id": f"{row['id']}-full", "query": row["query"],
                           "domain": row.get("domain"), "query_hash": row["query_hash"], "mode": "daily",
                           "status": "done", "progress": [], "result": result, "cost_usd": result.get("cost_usd")},
                           headers={**headers, "Content-Type": "application/json"}, timeout=20).raise_for_status()  # fmt: skip
                update(row["id"], status="consumed")
            else:
                update(row["id"], status="done", result=result, cost_usd=result.get("cost_usd"))
            done += 1
        except Exception as e:
            update(row["id"], status="failed", error=type(e).__name__)
            failed += 1
    return done, failed
