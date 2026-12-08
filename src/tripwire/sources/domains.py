"""Find the website of public REITs that EDGAR lists without one.

Candidates come from (a) the company's own recent 8-K press releases on EDGAR and
(b) Wikidata (matched by SEC CIK, then by ticker). A candidate is accepted only if the
domain contains a distinctive word from the company name or its ticker. Otherwise the
domain stays blank: we never guess.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

import httpx

from tripwire.config import normalize_name
from tripwire.http import HttpClient
from tripwire.models import Company

WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
PRESS_ITEMS = ("2.02", "7.01", "8.01")  # 8-K items that usually carry a press release
MAX_8KS = 4

# Domains that show up in press releases but belong to someone else.
_BLOCK = re.compile(
    r"(sec\.gov|businesswire|prnewswire|globenewswire|nareit|nyse|nasdaq|q4cdn|q4ir|accesswire|"
    r"gaap|xbrl|w3\.org|fasb|edgar|investis|notified|issuerdirect|youtube|linkedin|twitter|"
    r"facebook|instagram|x\.com|zoom|webcast|choruscall|edge\.media|on24|veracast|webcaster|"
    r"mediaserver|dfinsolutions|proxyvote|broadridge|computershare|equiniti|astfinancial)"
)
_WWW = re.compile(
    r"\b(?:https?://)?(?:www\.)([a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.[a-z]{2,})", re.I
)
# Words too common in REIT names to prove a domain belongs to a specific company.
GENERIC_WORDS = set(
    [
        "real",
        "estate",
        "realty",
        "investment",
        "investments",
        "properties",
        "property",
        "capital",
        "financial",
        "trust",
        "reit",
        "residential",
        "hotel",
        "hotels",
        "hospitality",
        "income",
        "fund",
        "partners",
        "mortgage",
        "healthcare",
        "office",
        "industrial",
        "net",
        "lease",
        "global",
        "american",
        "national",
        "value",
        "plus",
        "holdings",
        "first",
        "communities",
        "apartments",
        "apartment",
        "homes",
        "home",
        "storage",
        "self",
        "lodging",
        "medical",
        "diversified",
        "commercial",
    ]
)


@dataclass
class DomainMatch:
    domain: str
    via: str  # 'edgar_8k' | 'wikidata'
    evidence: str  # URL


def host_of(url: str) -> str:
    h = httpx.URL(url if "://" in url else "https://" + url).host.lower()
    for prefix in ("www.", "ir.", "investors.", "investor."):
        if h.startswith(prefix):
            h = h[len(prefix) :]
    return h


def _label(host: str) -> str:
    return host.rsplit(".", 1)[0].replace(".", "").replace("-", "")


def name_matches(name: str, host: str) -> bool:
    tokens = [t for t in normalize_name(name).split() if len(t) >= 4 and t not in GENERIC_WORDS]
    return any(t in _label(host) for t in tokens)


def ticker_matches(ticker: str | None, host: str) -> bool:
    if not ticker or len(ticker) < 2:
        return False
    return ticker.lower().split("-")[0] in _label(host)


def choose_domain(
    name: str,
    ticker: str | None,
    from_8k: list[tuple[str, str]],
    from_wikidata: list[tuple[str, str]],
) -> DomainMatch | None:
    """Name match beats ticker match; the company's own 8-K beats Wikidata."""
    for check, pool, via in (
        ("name", from_8k, "edgar_8k"),
        ("name", from_wikidata, "wikidata"),
        ("ticker", from_8k, "edgar_8k"),
        ("ticker", from_wikidata, "wikidata"),
    ):
        for host, evidence in pool:
            ok = name_matches(name, host) if check == "name" else ticker_matches(ticker, host)
            if ok:
                return DomainMatch(host, via, evidence)
    return None


def domains_from_8ks(http: HttpClient, cik: str) -> list[tuple[str, str]]:
    r = http.get(f"https://data.sec.gov/submissions/CIK{cik}.json", source="edgar", ttl_hours=24)
    if not r.ok:
        return []
    recent = r.json()["filings"]["recent"]
    out: list[tuple[str, str]] = []
    seen = 0
    for i, form in enumerate(recent["form"]):
        if form != "8-K" or not any(x in recent["items"][i] for x in PRESS_ITEMS):
            continue
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{recent['accessionNumber'][i].replace('-', '')}"
        idx = http.get(base + "/index.json", source="edgar", ttl_hours=None)
        if not idx.ok:
            continue
        exhibits = [
            f["name"]
            for f in idx.json()["directory"]["item"]
            if re.search(r"ex[-_]?99|exhibit[-_]?99|dex99", f["name"], re.I)
            and f["name"].endswith((".htm", ".html"))
        ]
        if not exhibits:
            continue
        doc_url = f"{base}/{exhibits[0]}"
        doc = http.get(doc_url, source="edgar", ttl_hours=None)
        counts = Counter(host_of(m) for m in _WWW.findall(doc.text) if not _BLOCK.search(m))
        out += [(h, doc_url) for h, _ in counts.most_common()]
        seen += 1
        if seen >= MAX_8KS:
            break
    return out


def domains_from_wikidata(
    http: HttpClient, companies: list[Company]
) -> dict[str, list[tuple[str, str]]]:
    """One SPARQL query by CIK and one by ticker for the whole batch."""
    out: dict[str, list[tuple[str, str]]] = {}
    ciks = [c.cik for c in companies if c.cik]
    if not ciks:
        return out

    def run(query: str) -> list[dict]:
        r = http.get(
            WIKIDATA_SPARQL,
            source="wikidata",
            params={"query": query, "format": "json"},
            headers={"Accept": "application/sparql-results+json"},
            ttl_hours=24 * 30,
        )
        return r.json()["results"]["bindings"] if r.ok else []

    values = " ".join(f'"{c}" "{c.lstrip("0")}"' for c in ciks)
    for b in run(
        f"SELECT ?cik ?site WHERE {{ VALUES ?cik {{ {values} }} ?i wdt:P5531 ?cik; wdt:P856 ?site }}"
    ):
        cik = b["cik"]["value"].zfill(10)
        out.setdefault(cik, []).append(
            (host_of(b["site"]["value"]), f"https://www.wikidata.org/wiki/{b['cik']['value']}")
        )
    by_ticker = {c.ticker: c.cik for c in companies if c.ticker and c.cik}
    if by_ticker:
        tickers = " ".join(f'"{t}"' for t in by_ticker)
        q = f"SELECT ?t ?i ?site WHERE {{ VALUES ?t {{ {tickers} }} ?i p:P414 ?s . ?s pq:P249 ?t . ?i wdt:P856 ?site }}"
        for b in run(q):
            cik = by_ticker.get(b["t"]["value"])
            if cik:
                out.setdefault(cik, []).append((host_of(b["site"]["value"]), b["i"]["value"]))
    return out


def resolve_domains(http: HttpClient, companies: list[Company], max_workers: int = 6) -> int:
    """Fill `domain` for companies that have a CIK but no domain. Returns how many were found."""
    from concurrent.futures import ThreadPoolExecutor

    todo = [c for c in companies if c.cik and not c.domain]
    if not todo:
        return 0
    wiki = domains_from_wikidata(http, todo)
    with ThreadPoolExecutor(max_workers) as pool:
        eights = list(pool.map(lambda c: domains_from_8ks(http, c.cik), todo))
    found = 0
    for c, from_8k in zip(todo, eights, strict=True):
        m = choose_domain(c.name, c.ticker, from_8k, wiki.get(c.cik, []))
        if m:
            c.domain, c.domain_via, c.domain_evidence = m.domain, m.via, m.evidence
            found += 1
    return found
