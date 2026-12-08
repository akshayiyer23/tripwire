"""Find job boards for firms the hiring check left unchecked, and save the ones that work.

Many careers pages load their job list with JavaScript, so the first scan sees no board. The raw
HTML of the careers page (ours, and the one Clay found) still names the vendor: a Workday or ADP
link, an iCIMS host, a Phenom app (`phApp`), a SuccessFactors site (`rmkcdn`). Each candidate is
read with the normal board reader (robots.txt, 1 request / second per host); the first one that
returns jobs is saved as the firm's ATS board (raw_overrides, via=discovery), and the next
pipeline run reads it directly. Firms with nothing readable are reported for the weekly Clay CSV.
"""

from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from tripwire import db
from tripwire.config import Config
from tripwire.coverage import load_rows, top_by_fit
from tripwire.http import HttpClient
from tripwire.robots import Robots
from tripwire.settings import DB_PATH
from tripwire.sources.careers import detect_ats
from tripwire.sources.job_boards import LAYER_1, LAYER_2, BoardReader

READABLE = LAYER_1 + LAYER_2


def candidates(url: str, html: str, domain: str | None) -> list[tuple[str, str]]:
    """(platform, board id) the page points to, most specific first."""
    out = [(p, i) for p, i in detect_ats(url + " " + html) if p in READABLE]
    if "phApp" in html or "phenompeople" in html:
        m = re.match(r"(https://[^/]+/[a-z]{2}/[a-z]{2})(?:/|$)", url)
        if m:
            out.append(("phenom", m.group(1)))
    if "rmkcdn" in html or "successfactors" in html:
        m = re.match(r"(https://[^/]+)", url)
        if m:
            out.append(("sf_rmk", m.group(1)))
    if domain:  # iCIMS hosts follow a pattern: careers-<firm>.icims.com
        out.append(("icims", f"https://careers-{domain.split('.')[0]}.icims.com"))
    return list(dict.fromkeys(out))


@dataclass
class Found:
    firm: str
    key: str
    board: str = ""
    n_jobs: int = 0
    tried: list[str] = field(default_factory=list)
    reason: str = ""


def clay_pages(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    csv.field_size_limit(sys.maxsize)
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {r["id"]: r.get("Use AI Source Page") or "" for r in csv.DictReader(f)}


def discover(
    cfg: Config, http: HttpClient, top_n: int = 80, clay_csv: Path | None = None
) -> list[Found]:
    robots = Robots(http)
    reader = BoardReader(http, robots)
    clay = clay_pages(clay_csv) if clay_csv else {}
    rows = top_by_fit(load_rows(cfg), cfg, top_n)
    results, overrides = [], []
    for r in rows:
        if r.status == "checked":
            continue
        f = Found(r.company.name, r.company.key)
        pages = [u for u in (r.careers_url, clay.get(r.company.key)) if u and u.startswith("http")]
        cands: list[tuple[str, str]] = []
        for u in dict.fromkeys(pages):
            if not robots.allowed(u):
                f.tried.append(f"robots:{u}")
                continue
            try:
                page = http.get(u, source="pages", ttl_hours=None)
            except Exception as exc:
                f.tried.append(f"{type(exc).__name__}:{u}")
                continue
            if page.ok:
                cands += candidates(u, page.text, r.company.domain)
        if not pages and r.company.domain:
            cands += candidates("", "", r.company.domain)
        for platform, ident in dict.fromkeys(cands):
            postings, where = reader.read(platform, ident)
            f.tried.append(f"{platform}:{'ok' if postings else where[:60] or 'failed'}")
            if postings:
                f.board, f.n_jobs = f"{platform}|{ident}", len(postings)
                overrides.append(
                    (cfg.name, r.company.key, "ats_board", f.board, "discovery", where)
                )
                break
        if not f.board:
            f.reason = r.reason or "no readable board"
        results.append(f)
    con = db.connect(DB_PATH)
    try:
        db.insert(con, "bronze.raw_overrides",
                  ("config_name", "company_key", "field", "value", "via", "evidence"), overrides)  # fmt: skip
    finally:
        con.close()
    return results
