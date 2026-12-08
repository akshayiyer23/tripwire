"""Clay round trip (Clay has no API on this plan, so we exchange CSV files).

export: still-unchecked firms -> data/exports/clay_hiring_<config>_<date>.csv  (top 80 by fit)
import: the CSV you export back out of Clay -> bronze (postings, domains, employee counts)

Import columns (case-insensitive; extra columns are ignored):
  tripwire_key   required, copied through Clay untouched
  domain_found   optional, a domain Clay found (used when we had none)
  employee_count optional
  jobs           optional, the Google Jobs / Claygent output: a JSON array of objects with
                 a title and a link (see docs/clay-hiring.md)
  no_openings    optional, "yes" when Clay confirmed the company has no open roles
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from tripwire import db
from tripwire.config import Config
from tripwire.coverage import load_rows, top_by_fit
from tripwire.settings import DB_PATH, EXPORTS_DIR

EXPORT_COLUMNS = [
    "tripwire_key",
    "company_name",
    "domain",
    "careers_url",
    "company_type",
    "hq_state",
    "needs_domain",
    "reason",
]
_TITLE_KEYS = ("title", "job_title", "jobtitle", "name", "position")
_URL_KEYS = ("url", "link", "job_url", "joburl", "apply_link", "share_link", "apply_url", "href")
_DATE_KEYS = ("posted_at", "date_posted", "dateposted", "posted", "published_at")
_VIA_KEYS = ("via", "source", "publisher")


def export_hiring(
    cfg: Config, *, top_n: int | None = 80, out_dir: Path = EXPORTS_DIR
) -> tuple[Path, int, int]:
    """Returns (path, rows written, of which need a domain)."""
    rows = load_rows(cfg)
    unchecked = [r for r in rows if r.status == "unchecked"]
    ranked = top_by_fit(unchecked, cfg, top_n or len(unchecked))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"clay_hiring_{cfg.name}_{datetime.now(UTC):%Y%m%d}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(EXPORT_COLUMNS)
        for r in ranked:
            w.writerow(
                [
                    r.company.key,
                    r.company.name,
                    r.company.domain or "",
                    r.careers_url or "",
                    r.company.company_type or "",
                    r.company.hq_state or "",
                    "yes" if not r.company.domain else "no",
                    r.reason or "",
                ]
            )
    return path, len(ranked), sum(1 for r in ranked if not r.company.domain)


@dataclass
class ImportStats:
    companies: int = 0
    checked: int = 0
    jobs: int = 0
    jobs_dropped_no_link: int = 0
    domains: int = 0
    employee_counts: int = 0
    unknown_keys: int = 0


def _pick(d: dict, keys: tuple[str, ...]):
    low = {k.lower().replace(" ", "_"): v for k, v in d.items()}
    for k in keys:
        if low.get(k):
            return low[k]
    return None


def parse_jobs_cell(cell: str) -> list[dict]:
    """Clay exports list columns as JSON. Accept a list of objects, or a dict with a list inside."""
    cell = (cell or "").strip()
    if not cell:
        return []
    try:
        data = json.loads(cell)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [])
    out = []
    for j in data if isinstance(data, list) else []:
        if not isinstance(j, dict):
            continue
        title, url = _pick(j, _TITLE_KEYS), _pick(j, _URL_KEYS)
        posted = _pick(j, _DATE_KEYS)
        posted = (
            posted[:10]
            if isinstance(posted, str) and re.match(r"\d{4}-\d{2}-\d{2}", posted)
            else None
        )
        via = _pick(j, _VIA_KEYS)
        out.append(
            {
                "title": str(title).strip() if title else "",
                "url": url,
                "posted_at": posted,
                "via": str(via) if via else None,
            }
        )
    return out


def _clean_domain(value: str) -> str | None:
    v = (value or "").strip().lower()
    v = re.sub(r"^https?://", "", v).split("/")[0].removeprefix("www.")
    return v if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", v) else None


def import_hiring(cfg: Config, path: Path) -> ImportStats:
    known = {r.company.key for r in load_rows(cfg)}
    import_id = f"clay-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    stats = ImportStats()
    heads, postings, overrides = [], [], []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            norm = {
                k.strip().lower().replace(" ", "_"): (v or "").strip() for k, v in row.items() if k
            }
            key = norm.get("tripwire_key", "")
            if key not in known:
                stats.unknown_keys += 1
                continue
            stats.companies += 1
            jobs = parse_jobs_cell(norm.get("jobs", ""))
            kept = 0
            for j in jobs:
                if not j["title"] or not j["url"]:
                    stats.jobs_dropped_no_link += 1  # no source URL = no signal
                    continue
                via = (
                    "via Google Jobs"
                    if j["via"]
                    and "google" in j["via"].lower()
                    or re.search(r"linkedin\.com|indeed\.com", j["url"])
                    else (f"via {j['via']}" if j["via"] else None)
                )
                postings.append(
                    (import_id, "clay", cfg.name, key, j["title"], j["url"], j["posted_at"], via)
                )
                kept += 1
            no_openings = norm.get("no_openings", "").lower() in ("yes", "true", "1")
            checked = kept > 0 or no_openings
            stats.checked += checked
            stats.jobs += kept
            heads.append(
                (
                    import_id,
                    "clay",
                    cfg.name,
                    key,
                    norm.get("company_name"),
                    checked,
                    kept,
                    path.name,
                )
            )
            dom = _clean_domain(norm.get("domain_found", ""))
            if dom:
                overrides.append((cfg.name, key, "domain", dom, "clay", f"clay import {path.name}"))
                stats.domains += 1
            emp = re.sub(r"[^\d]", "", norm.get("employee_count", ""))
            if emp:
                overrides.append(
                    (cfg.name, key, "employees", emp, "clay", f"clay import {path.name}")
                )
                stats.employee_counts += 1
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
        db.insert(
            con,
            "bronze.raw_overrides",
            ("config_name", "company_key", "field", "value", "via", "evidence"),
            overrides,
        )
    finally:
        con.close()
    return stats
