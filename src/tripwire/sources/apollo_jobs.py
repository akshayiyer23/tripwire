"""Waterfall layer 7 (OFF by default): Apollo job postings for the best-fit firms still unchecked.

Each firm needs its Apollo organization ID (1 enrich call, cached forever) and then
1 job-postings call. Apollo bills credits for both, so:
  * only the top 40 still-unchecked firms by fit are eligible,
  * a run stops at caps.apollo_jobs_calls (default 20) calls,
  * `plan()` prints the firms and the worst-case credits; nothing is called without --confirm.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import SecretStr

from tripwire import db
from tripwire.config import Config
from tripwire.coverage import load_rows, top_by_fit
from tripwire.http import HttpClient
from tripwire.models import Company
from tripwire.settings import DB_PATH
from tripwire.spend import SpendCapExceeded, SpendGuard

API = "https://api.apollo.io/api/v1"
ELIGIBLE_TOP_N = 40
CREDITS_PER_CALL_ESTIMATE = 1  # Apollo docs: ~1 credit per enrich / per job-postings page


@dataclass
class ApolloPlan:
    firms: list[Company]
    calls_needed: int
    calls_allowed: int

    @property
    def credits_worst_case(self) -> int:
        return min(self.calls_needed, self.calls_allowed) * CREDITS_PER_CALL_ESTIMATE


def plan(cfg: Config, http: HttpClient) -> ApolloPlan:
    rows = [r for r in load_rows(cfg) if r.status == "unchecked" and r.company.domain]
    firms = [r.company for r in top_by_fit(rows, cfg, ELIGIBLE_TOP_N)]
    # An org ID already in the cache costs nothing; otherwise the enrich call is one more call.
    calls = sum(1 if _cached_org(http, c) else 2 for c in firms)
    return ApolloPlan(firms, calls, cfg.caps.apollo_jobs_calls)


def _enrich_args(c: Company) -> dict:
    return {"params": {"domain": c.domain}, "ttl_hours": None}


def _cached_org(http: HttpClient, c: Company) -> bool:
    key = http.cache_key("GET", f"{API}/organizations/enrich", {"domain": c.domain}, None)
    return http._cache_path("apollo", key).exists()


def run(cfg: Config, http: HttpClient, spend: SpendGuard, api_key: SecretStr) -> tuple[int, int]:
    """Returns (firms checked, postings found). Stops cleanly at the call cap."""
    headers = {"x-api-key": api_key.get_secret_value(), "Cache-Control": "no-cache"}
    p = plan(cfg, http)
    import_id = f"apollo-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    heads, postings = [], []
    try:
        for c in p.firms:
            cached = _cached_org(http, c)
            if not cached:
                spend.check_apollo_jobs()
            org = http.get(
                f"{API}/organizations/enrich", source="apollo", headers=headers, **_enrich_args(c)
            )
            if not cached:
                spend.record_apollo_jobs()
            org_id = ((org.json() or {}).get("organization") or {}).get("id") if org.ok else None
            if not org_id:
                continue
            spend.check_apollo_jobs()
            r = http.get(
                f"{API}/organizations/{org_id}/job_postings",
                source="apollo",
                headers=headers,
                ttl_hours=24 * 6,
            )
            spend.record_apollo_jobs()
            if not r.ok:
                continue
            jobs = [
                j
                for j in r.json().get("organization_job_postings", [])
                if j.get("title") and j.get("url")
            ]
            heads.append(
                (import_id, "apollo", cfg.name, c.key, c.name, True, len(jobs), "apollo-api")
            )
            postings += [
                (
                    import_id,
                    "apollo",
                    cfg.name,
                    c.key,
                    j["title"],
                    j["url"],
                    (j.get("posted_at") or "")[:10] or None,
                    "via Apollo",
                )
                for j in jobs
            ]
    except SpendCapExceeded:
        pass  # cap reached: keep what we have
    con = db.connect(DB_PATH)
    try:
        db.insert(
            con,
            "bronze.raw_imported_hiring",
            (
                "import_id",
                "source",
                "config_name",
                "company_key",
                "company_name",
                "checked",
                "n_jobs",
                "file",
            ),
            heads,
        )
        db.insert(
            con,
            "bronze.raw_imported_postings",
            (
                "import_id",
                "source",
                "config_name",
                "company_key",
                "title",
                "url",
                "posted_at",
                "via_label",
            ),
            postings,
        )
    finally:
        con.close()
    return len(heads), len(postings)
