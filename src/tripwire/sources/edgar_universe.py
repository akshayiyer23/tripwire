"""Company universe = public REITs from SEC EDGAR + your seed CSV, minus exclusions.

Endpoints (all free, no key):
  - browse-edgar?SIC=6798&output=atom  -> every company ever filed under a SIC code (100/page)
  - files/company_tickers_exchange.json -> every *currently listed* ticker with its CIK
Keeping only SIC companies that still have a ticker removes thousands of dead shells.
"""

from __future__ import annotations

import csv
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from tripwire.config import Config, Exclusion, normalize_name
from tripwire.geo import STATES
from tripwire.http import HttpClient
from tripwire.models import Company

BROWSE_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
ATOM = "{http://www.w3.org/2005/Atom}"
PAGE_SIZE = 100
# Operating partnerships file their own 10-Ks but are the same business as the parent REIT
# ("ERP Operating LP" = Equity Residential). Keeping them would double-count an account.
OPERATING_PARTNERSHIP = re.compile(r"\bOP\b|operating (?:ltd |limited )?partnership|\bO\.P\.", re.I)
MAX_PAGES = 60  # safety stop; SIC 6798 is ~20 pages


def company_page_url(cik: str) -> str:
    return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}"


# -- parsers (pure functions, tested with saved fixtures) -------------------


def parse_sic_atom(xml_text: str) -> list[dict]:
    """Parse one page of the browse-edgar Atom feed into [{cik, name, state, sic}]."""
    root = ET.fromstring(xml_text)
    out = []
    for entry in root.iter(f"{ATOM}entry"):
        info = entry.find(f"{ATOM}content/{ATOM}company-info")
        if info is None:
            continue
        cik = (info.findtext(f"{ATOM}cik") or "").strip()
        name = (info.findtext(f"{ATOM}name") or "").strip()
        if not cik or not name:
            continue
        out.append(
            {
                "cik": cik.zfill(10),
                "name": name,
                "state": (info.findtext(f"{ATOM}state") or "").strip() or None,
                "sic": (info.findtext(f"{ATOM}sic") or "").strip() or None,
            }
        )
    return out


def parse_tickers(payload: dict) -> dict[str, dict]:
    """company_tickers_exchange.json -> {cik10: {ticker, exchange, name}}.
    A CIK can have several tickers (preferred shares etc.); the first listed is the common stock."""
    fields = payload["fields"]
    by_cik: dict[str, dict] = {}
    for row in payload["data"]:
        rec = dict(zip(fields, row, strict=False))
        cik = str(rec["cik"]).zfill(10)
        by_cik.setdefault(
            cik, {"ticker": rec["ticker"], "exchange": rec["exchange"], "name": rec["name"]}
        )
    return by_cik


def read_seed_csv(path: Path) -> list[Company]:
    if not path.exists():
        return []
    out = []
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            name = (row.get("name") or "").strip()
            if not name:
                continue
            domain = (row.get("domain") or "").strip().lower() or None
            emp = (row.get("employees") or "").strip()
            out.append(
                Company(
                    name=name,
                    source="seed",
                    company_type=(row.get("company_type") or "").strip() or None,
                    domain=domain,
                    employees=int(emp) if emp.isdigit() else None,
                    hq_state=(row.get("hq_state") or "").strip() or None,
                    ticker=(row.get("ticker") or "").strip().upper() or None,
                    careers_url=(row.get("careers_url") or "").strip() or None,
                    source_url=f"https://{domain}" if domain else None,
                )
            )
    return out


def is_excluded(company: Company, exclusions: list[Exclusion]) -> bool:
    """Match on ticker, or on name as a whole-word prefix:
    'Acme Partners' excludes 'Acme Partners Realty'."""
    norm = normalize_name(company.name)
    for ex in exclusions:
        if ex.ticker and company.ticker and ex.ticker.upper() == company.ticker.upper():
            return True
        if ex.name:
            ex_norm = normalize_name(ex.name)
            if ex_norm and (norm == ex_norm or norm.startswith(ex_norm + " ")):
                return True
    return False


# -- fetchers ---------------------------------------------------------------


def fetch_sic_companies(http: HttpClient, sic: int) -> list[dict]:
    rows: list[dict] = []
    for page in range(MAX_PAGES):
        resp = http.get(
            BROWSE_URL,
            source="edgar",
            params={
                "action": "getcompany",
                "SIC": str(sic),
                "owner": "include",
                "count": str(PAGE_SIZE),
                "start": str(page * PAGE_SIZE),
                "output": "atom",
            },
            ttl_hours=24 * 7,  # the SIC roster barely changes week to week
        )
        if not resp.ok:
            raise RuntimeError(f"EDGAR SIC listing failed: HTTP {resp.status}")
        batch = parse_sic_atom(resp.text)
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    return rows


def fetch_tickers(http: HttpClient) -> dict[str, dict]:
    resp = http.get(TICKERS_URL, source="edgar", ttl_hours=24)
    if not resp.ok:
        raise RuntimeError(f"EDGAR tickers file failed: HTTP {resp.status}")
    return parse_tickers(resp.json())


# -- assembly ---------------------------------------------------------------


@dataclass
class UniverseResult:
    companies: list[Company]
    excluded: list[Company] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)


def build_universe(config: Config, http: HttpClient, *, pilot: bool = False) -> UniverseResult:
    tickers = fetch_tickers(http)
    cik_by_ticker = {v["ticker"]: cik for cik, v in tickers.items()}

    # 1) Seed rows. If a seed row has a ticker, attach its CIK so it merges with EDGAR.
    seeds: list[Company] = []
    for path in config.seed_paths():
        seeds.extend(read_seed_csv(path))
    for c in seeds:
        if c.ticker and c.ticker in cik_by_ticker:
            c.cik = cik_by_ticker[c.ticker]

    # 2) EDGAR REITs (skipped in pilot mode when the seed already has enough rows).
    edgar: list[Company] = []
    need_edgar = not pilot or len(seeds) < config.output.pilot_size
    if need_edgar:
        for sic in config.universe.edgar_sic_codes:
            for row in fetch_sic_companies(http, sic):
                listed = tickers.get(row["cik"])
                if config.universe.edgar_require_ticker and not listed:
                    continue
                if OPERATING_PARTNERSHIP.search(row["name"]):
                    continue
                edgar.append(
                    Company(
                        name=row["name"],
                        source="edgar",
                        company_type="reit" if sic == 6798 else None,
                        hq_state=row["state"],
                        ticker=listed["ticker"] if listed else None,
                        cik=row["cik"],
                        sic=row["sic"],
                        source_url=company_page_url(row["cik"]),
                    )
                )

    # 3) Merge: seed wins over EDGAR for the same company (you know your accounts better),
    #    but keeps EDGAR's CIK/SIC/state when the seed left them blank.
    merged: dict[str, Company] = {}

    def key(c: Company) -> str:
        return f"cik:{c.cik}" if c.cik else f"name:{normalize_name(c.name)}"

    for c in edgar:
        merged.setdefault(key(c), c)
    for c in seeds:
        k = key(c)
        if k in merged:
            e = merged[k]
            c.sic = c.sic or e.sic
            c.hq_state = c.hq_state or e.hq_state
            c.source_url = c.source_url or e.source_url
        merged[k] = c

    # 4) Exclusions (existing customers, do-not-contact).
    kept, excluded = [], []
    for c in merged.values():
        (excluded if is_excluded(c, config.universe.exclude) else kept).append(c)

    # 4b) US firms only. EDGAR's SIC list leaves the state blank for a foreign filer (Granite REIT,
    #     Toronto); its company record says where the business address is.
    us = set(STATES.values()) | {"DC", "PR"}
    non_us = 0
    for c in [c for c in kept if c.source == "edgar" and not c.hq_state and c.cik]:
        r = http.get(
            f"https://data.sec.gov/submissions/CIK{c.cik}.json", source="edgar", ttl_hours=24 * 7
        )
        if not r.ok:
            continue
        biz = (r.json().get("addresses") or {}).get("business") or {}
        where = (biz.get("stateOrCountry") or "").upper()
        if where in us:
            c.hq_state = where
        elif where or biz.get("isForeignLocation"):  # a foreign address has no state, just a flag
            kept.remove(c)
            non_us += 1

    # 5) Pilot: the first N seed rows, in file order, topped up with EDGAR rows if needed.
    if pilot:
        n = config.output.pilot_size
        seed_kept = [c for c in kept if c.source == "seed"]
        other = [c for c in kept if c.source != "seed"]
        kept = (seed_kept + other)[:n]
    for c in kept:
        c.is_pilot = pilot

    stats = {
        "seed_rows": len(seeds),
        "edgar_listed_reits": len(edgar),
        "merged": len(merged),
        "excluded": len(excluded),
        "kept": len(kept),
        "non_us": non_us,
    }
    return UniverseResult(companies=kept, excluded=excluded, stats=stats)
