"""PredictLeads job postings via Clay (weekly): hiring for firms whose job boards block
automated reads (Paycom, Dayforce, UKG's full list, ClearCompany) or have none we can find.

Input: data/imports/clay_predictleads_top23.csv (gitignored), one row per firm, matched on
tripwire_key. "Job Listings JSON" = [{title, url, first_seen_at, location}] (at most 10 per firm),
"Total Job Count" = all open jobs PredictLeads saw, "Find open jobs" = "No Jobs Found" when none.

Rules (every drop is logged):
  * corporate roles only, same filter and role weights as the Clay import; hospitality, store and
    building roles are dropped
  * first_seen_at is a real date: full recency weight, confidence=normal; older than 90 days or
    in the future is dropped
  * the same job listed twice (LinkedIn and the ATS) is kept once: same normalized title within
    7 days
  * Total Job Count is stored as the firm's hiring volume (for the dashboard), never scored
  * a firm with "No Jobs Found" counts as checked, with zero corporate hiring
"""

from __future__ import annotations

import csv
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from tripwire import db
from tripwire.clay_signals import LOOKBACK_DAYS, classify_job
from tripwire.config import Config
from tripwire.settings import DB_PATH, EXPORTS_DIR

SOURCE = "clay_predictleads"
DEDUPE_DAYS = 7


def norm_title(title: str) -> str:
    """'Manager, Tenant Coordination Req# 666' -> 'manager tenant coordination'."""
    t = re.sub(r"\breq\s*#?\s*\d+\b", " ", title.lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def first_seen(raw: str | None) -> date | None:
    try:
        return datetime.fromisoformat((raw or "").replace("Z", "+00:00")).date()
    except ValueError:
        return None


def dedupe(jobs: list[dict]) -> tuple[list[dict], list[dict]]:
    """(kept, duplicates): one per normalized title within DEDUPE_DAYS, the earliest kept."""
    kept, dups = [], []
    for j in sorted(jobs, key=lambda j: j["_date"]):
        if any(k["_norm"] == j["_norm"] and abs((k["_date"] - j["_date"]).days) <= DEDUPE_DAYS
               for k in kept):  # fmt: skip
            dups.append(j)
        else:
            kept.append(j)
    return kept, dups


@dataclass
class Stats:
    firms: int = 0
    firms_matched: int = 0
    no_jobs: int = 0
    jobs_in_file: int = 0
    jobs_kept: int = 0
    dropped: list[tuple[str, str, str]] = field(default_factory=list)  # firm, item, reason
    kept: list[tuple[str, str, str, str]] = field(default_factory=list)  # firm, title, date, cat
    log_path: Path | None = None


def read_rows(path: Path) -> list[dict]:
    csv.field_size_limit(sys.maxsize)
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def import_jobs(cfg: Config, path: Path, run_date: date | None = None) -> Stats:
    run_date = run_date or date.today()
    now = datetime.now(UTC)
    import_id = f"{SOURCE}-{now:%Y%m%dT%H%M%SZ}"
    st = Stats()
    con = db.connect(DB_PATH)
    try:
        known = {
            k
            for (k,) in con.execute(
                """select coalesce('cik:' || cik, 'domain:' || lower(domain),
                                   'name:' || lower(trim(name)))
                   from silver.stg_companies where config_name = ?""",
                [cfg.name],
            ).fetchall()
        }
        heads, imported, postings, overrides = [], [], [], []
        for row in read_rows(path):
            st.firms += 1
            key, name = row.get("tripwire_key", "").strip(), row.get("company_name", "")
            if key not in known:
                st.dropped.append((name, key, "tripwire_key not in this config"))
                continue
            st.firms_matched += 1
            total = re.sub(r"[^\d]", "", row.get("Total Job Count") or "")
            if total:
                overrides.append((cfg.name, key, "job_count_total", total, SOURCE,
                                  f"PredictLeads via Clay, {run_date}"))  # fmt: skip
            cell = (row.get("Job Listings JSON") or "").strip()
            jobs = json.loads(cell) if cell.startswith("[") else []
            st.jobs_in_file += len(jobs)
            if not jobs:
                st.no_jobs += "no jobs" in (row.get("Find open jobs") or "").lower()
                heads.append((import_id, SOURCE, cfg.name, key, name, True, 0, path.name))
                continue
            candidates = []
            for j in jobs:
                title, url = (j.get("title") or "").strip(), (j.get("url") or "").strip()
                d = first_seen(j.get("first_seen_at"))
                if not title or not url or d is None:
                    st.dropped.append((name, title or "?", "no title, URL or date"))
                    continue
                cat, why = classify_job(title)
                if cat is None:
                    st.dropped.append((name, title, why))
                    continue
                if d > run_date:
                    st.dropped.append((name, title, f"first seen {d}, in the future"))
                    continue
                if (run_date - d).days > LOOKBACK_DAYS:
                    st.dropped.append(
                        (name, title, f"first seen {d}, older than {LOOKBACK_DAYS} days")
                    )
                    continue
                candidates.append({**j, "_date": d, "_norm": norm_title(title), "_cat": cat})
            kept, dups = dedupe(candidates)
            st.dropped += [(name, j["title"], "same job listed twice within 7 days") for j in dups]
            heads.append(
                (import_id, SOURCE, cfg.name, key, name, True, int(total or len(jobs)), path.name)
            )
            for j in kept:
                loc = (j.get("location") or "").strip() or None
                imported.append((import_id, SOURCE, cfg.name, key, j["title"], j["url"], j["_date"],
                                 "via PredictLeads (Clay)", loc))  # fmt: skip
                postings.append((import_id, cfg.name, key, j["title"], j["url"], j["url"], SOURCE,
                                 "5_clay", j["_date"], loc, j["_cat"], "via PredictLeads (Clay)", now))  # fmt: skip
                st.kept.append((name, j["title"], str(j["_date"]), j["_cat"]))
            st.jobs_kept += len(kept)

        db.insert(con, "bronze.raw_imported_hiring",
                  ("import_id", "source", "config_name", "company_key", "company_name", "checked",
                   "n_jobs", "file"), heads)  # fmt: skip
        db.insert(con, "bronze.raw_imported_postings",
                  ("import_id", "source", "config_name", "company_key", "title", "url", "posted_at",
                   "via_label", "location"), imported)  # fmt: skip
        db.insert(con, "bronze.raw_job_postings",
                  ("run_id", "config_name", "company_key", "title", "url", "source_url", "source",
                   "layer", "posted_at", "location", "matched_keywords", "via_label", "seen_at"),
                  postings)  # fmt: skip
        db.insert(con, "bronze.raw_overrides",
                  ("config_name", "company_key", "field", "value", "via", "evidence"), overrides)  # fmt: skip
    finally:
        con.close()
    st.log_path = EXPORTS_DIR / f"predictleads_import_log_{cfg.name}.csv"
    st.log_path.parent.mkdir(parents=True, exist_ok=True)
    with st.log_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["firm", "item", "reason"])
        w.writerows(st.dropped)
    return st
