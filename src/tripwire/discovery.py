"""Discovery: US commercial real estate firms that aren't in the universe yet.

  tripwire discover --config <name> --days N

Funnel (each step is counted and every rejection keeps a plain reason):
  1. candidates   SEC Form D (real estate issuers and real estate pooled funds), SEC 8-K filers
                  in real estate SIC codes, and real estate newswire headlines
  2. dedupe       vehicles collapse to their sponsor (feeder / parallel / offshore / Fund I-IX /
                  LP / LLC are dropped from the name; same issuer address = same sponsor), then
                  anything already in the universe (CIK, domain or name) is dropped
  3. fit          rules first (US, offering >= min_offering_usd), then Haiku says what kind of
                  firm it is with a confidence: accepted / review queue / rejected
  4. scored       accepted firms join the universe (source = "discovery") and get the normal
                  signal stack (hiring, SEC, newsroom) and the same score

Companies only: Form D related persons are read to name the sponsor entity (a GP LLC), never
stored or shown. Every host, SEC included, is read at 1 request per second.
"""

from __future__ import annotations

import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel

from tripwire import db
from tripwire.config import Config, normalize_name
from tripwire.geo import NON_US, STATES, find_place
from tripwire.html_text import html_to_text
from tripwire.http import HttpClient
from tripwire.llm.classify_firms import FirmLabel, classify
from tripwire.llm.client import LLM, LLMError
from tripwire.robots import Robots
from tripwire.settings import DB_PATH
from tripwire.sources.form_d import REAL_ESTATE_INDUSTRIES, doc_url
from tripwire.spend import SpendCapExceeded
from tripwire.vehicles import DST_SPONSORS, single_asset_reason

EFTS = "https://efts.sec.gov/LATEST/search-index"
US_CODES = set(STATES.values()) | {"DC", "PR", "VI", "GU"}  # incl. US territories
FORM_D_QUERIES = ['"Real Estate"', "REIT", "Realty", "Multifamily", "Apartments", '"Value-Add"']
EIGHT_K_QUERIES = [
    '"Completion of Acquisition or Disposition of Assets"',
    '"real estate investment trust"',
    '"Departure of Directors or Certain Officers"',
]
MAX_PAGES = 10  # 100 hits a page
CLASSIFY_BATCH = 10
_RE_WORDS = re.compile(
    r"\b(real estate|realty|reit|propert(?:y|ies)|apartments?|multifamily|residential|industrial|"
    r"logistics|storage|housing|land|office|retail|hospitality|homes?|communities)\b",
    re.I,
)

# -- names: a vehicle's name -> its sponsor's key ---------------------------------------------

_LEGAL = {"llc", "l.l.c", "lp", "l.p", "llp", "inc", "ltd", "co", "corp", "corporation", "company",
          "plc", "sa", "sarl", "gp", "general", "partner"}  # fmt: skip
_VEHICLE = {"feeder", "parallel", "offshore", "onshore", "blocker", "aiv", "master", "domestic",
            "cayman", "delaware", "de", "co-invest", "coinvest", "co-investment", "series", "sidecar",
            "intermediate", "holdco", "reit"}  # fmt: skip
_STRATEGY = {"fund", "funds", "real", "estate", "realty", "property", "properties", "partners",
             "partnership", "capital", "investors", "investment", "investments", "holdings", "group",
             "management", "advisors", "advisers", "value", "add", "value-add", "core", "plus",
             "core-plus", "opportunity", "opportunities", "opportunistic", "income", "growth",
             "credit", "debt", "equity", "lending", "residential", "industrial", "multifamily",
             "apartments", "logistics", "storage", "office", "retail", "hospitality", "housing",
             "land", "development", "tax", "advantaged", "strategic", "select", "diversified", "us",
             "u.s", "usa", "america", "american", "north", "national", "global", "international",
             "trust", "the", "of", "and", "&", "program", "vehicle", "enhanced", "venture",
             "ventures", "net", "lease", "senior", "living", "student", "medical", "life",
             "science", "sciences", "infrastructure", "real-estate", "interval", "private",
             "evergreen", "perpetual"}  # fmt: skip
# a first word this common doesn't identify a firm on its own: keep two words ("bridge investment")
_COMMON = {"village", "global", "capital", "real", "new", "first", "west", "east", "north", "south", "blue", "green", "black", "red", "gold",
           "golden", "pacific", "atlantic", "great", "grand", "prime", "summit", "harbor", "bridge",
           "park", "city", "state", "united", "american", "western", "eastern", "southern",
           "northern", "central", "premier", "royal", "silver", "oak", "pine", "rock",
           "stone", "point", "crown", "eagle", "lake", "river", "bay", "hill", "peak", "star"}  # fmt: skip
_ROMAN = re.compile(r"^(?:[ivx]{1,5}|\d{1,4}|[a-z]|[ivx]+-[a-z0-9]+|\d+[a-z]?)$")


def _tokens(name: str) -> list[str]:
    t = name.lower().replace("’", "'")
    t = re.sub(r"\(.*?\)", " ", t)  # "(CIK 0001234)", "(DE)", tickers
    t = re.sub(r"\(.*$", " ", t)  # a name cut off inside a bracket: "BDT & MSD PARTNERS (..."
    t = re.sub(r"\b([a-z]+)-([ivx]+|\d+)\b", r"\1 \2", t)  # "trust-v" -> "trust v"
    return [w for w in re.split(r"[\s,/]+", t.strip(" .,")) if w and w.strip(".'")]


def sponsor_key(name: str) -> str | None:
    """'Heitman Core-Plus Real Estate Storage Trust-V Feeder, LP' -> 'heitman';
    'Bridge Investment Group Holdings Inc.' -> 'bridge investment'; generic names -> None."""
    toks = [w.strip(".'") for w in _tokens(name)]
    toks = [w for w in toks if w and w not in _LEGAL and w not in _VEHICLE and not _ROMAN.match(w)]
    if toks and toks[0] == "the":
        toks = toks[1:]
    if not toks:
        return None
    first = toks[0]
    if first in _STRATEGY:
        return None  # "U.S. Real Estate Investment Fund": nothing names a sponsor
    if (first in _COMMON or len(first.replace(".", "")) <= 3) and len(toks) > 1:
        return f"{first} {toks[1]}"
    return first


def brand_title(key: str, source_name: str = "") -> str:
    """The brand as the filing writes it ("JLLX", "Bridge33"), else title case."""
    words = []
    for w in key.split():
        m = re.search(r"\b" + re.escape(w) + r"\b", source_name, re.I)
        orig = m.group(0) if m else w
        shouting = orig.isupper() and len(orig) > 4  # "LARKSPUR" -> "Larkspur"; keep "JLLX", "DPEG"
        if m and not orig.islower() and not shouting:
            words.append(orig)
        else:
            words.append(w.upper() if len(w) <= 3 else w.capitalize())
    return " ".join(words)


# -- candidates ------------------------------------------------------------------------------------


@dataclass
class Vehicle:
    """One filer: a fund, an issuer or a company (an 8-K filer is its own sponsor)."""

    name: str
    cik: str
    source: str  # form_d | edgar_8k | wire
    url: str
    filed: str
    state: str | None = None
    accession: str | None = None
    sic: str | None = None
    query: str = ""
    # filled from the Form D document
    offering: float | None = None
    sold: float | None = None
    industry: str | None = None
    fund_type: str | None = None
    address: str | None = None
    entities: list[str] = field(default_factory=list)  # related persons that are companies
    # states / countries of the related persons' addresses (the GP and managers): where the
    # sponsor sits, which an offshore vehicle's own address doesn't show. Codes only, no names.
    sponsor_states: list[str] = field(default_factory=list)


@dataclass
class Candidate:
    key: str
    name: str
    vehicles: list[Vehicle] = field(default_factory=list)
    status: str = "candidate"  # known | rejected | review | accepted | deferred
    reason: str = ""
    label: FirmLabel | None = None
    domain: str | None = None
    domain_via: str | None = None

    @property
    def cik(self) -> str | None:
        """The firm's own CIK: an 8-K filer, never one of its funds."""
        return next((v.cik for v in self.vehicles if v.source == "edgar_8k"), None)

    @property
    def state(self) -> str | None:
        return (
            Counter(v.state for v in self.vehicles if v.state).most_common(1)[0][0]
            if any(v.state for v in self.vehicles)
            else None
        )

    @property
    def max_offering(self) -> float:
        return max([v.offering or 0 for v in self.vehicles] + [v.sold or 0 for v in self.vehicles])

    @property
    def sources(self) -> list[str]:
        return sorted({v.source for v in self.vehicles})

    @property
    def first_seen(self) -> str:
        return min(v.filed for v in self.vehicles)


def _efts(http: HttpClient, q: str, forms: str, start: date, end: date, page: int) -> dict:
    r = http.get(
        EFTS,
        source="edgar",
        ttl_hours=24,
        params={
            "q": q,
            "forms": forms,
            "dateRange": "custom",
            "startdt": start.isoformat(),
            "enddt": end.isoformat(),
            "from": page * 100,
        },  # fmt: skip
    )
    return r.json() if r.ok else {}


def _hits(http: HttpClient, q: str, forms: str, start: date, end: date):
    for page in range(MAX_PAGES):
        hits = _efts(http, q, forms, start, end, page).get("hits", {}).get("hits", [])
        yield from hits
        if len(hits) < 100:
            return


def _display(name: str) -> str:
    name = re.sub(r"\s*\((?:CIK [^)]*|[A-Z0-9.,\- ]{1,30})\)", "", name)
    return re.sub(r"\s*\([^)]*$", "", name).strip()  # an unclosed bracket: the name was cut off


def form_d_vehicles(http: HttpClient, today: date, days: int) -> list[Vehicle]:
    out: dict[str, Vehicle] = {}
    for q in FORM_D_QUERIES:
        for h in _hits(http, q, "D", today - timedelta(days=days), today):
            s = h["_source"]
            for name, cik, state in zip(s.get("display_names", []), s.get("ciks", []),
                                        s.get("biz_states", []) or [None] * 9, strict=False):  # fmt: skip
                acc = h["_id"].split(":")[0]
                prev = out.get(cik)
                if prev is None or s.get("file_date", "") > prev.filed:
                    out[cik] = Vehicle(_display(name), cik, "form_d", doc_url(cik, acc, rendered=True),
                                       s.get("file_date", ""), state, acc, query=q)  # fmt: skip
                break  # the first name on a Form D is the issuer
    return list(out.values())


def eight_k_vehicles(http: HttpClient, today: date, days: int, sics: set[str]) -> list[Vehicle]:
    out: dict[str, Vehicle] = {}
    for q in EIGHT_K_QUERIES:
        for h in _hits(http, q, "8-K", today - timedelta(days=days), today):
            s = h["_source"]
            if not set(s.get("sics", [])) & sics:
                continue
            name, cik = s["display_names"][0], s["ciks"][0]
            state = (s.get("biz_states") or [None])[0]
            acc, doc = h["_id"].split(":")
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"
            prev = out.get(cik)
            if prev is None or s.get("file_date", "") > prev.filed:
                out[cik] = Vehicle(_display(name), cik, "edgar_8k", url, s.get("file_date", ""), state,
                                   acc, sic=s["sics"][0], query=q)  # fmt: skip
    return list(out.values())


def read_form_d(http: HttpClient, v: Vehicle) -> None:
    """Offering, industry, issuer address and company-type related persons (never people)."""
    r = http.get(doc_url(v.cik, v.accession), source="edgar", ttl_hours=None)
    if not r.ok:
        return
    try:
        root = ET.fromstring(r.text)
    except ET.ParseError:
        return

    def first(tag: str) -> str | None:
        el = next((e for e in root.iter() if e.tag.split("}")[-1] == tag), None)
        return el.text.strip() if el is not None and el.text and el.text.strip() else None

    def num(tag: str) -> float | None:
        try:
            return float(first(tag) or "")
        except ValueError:
            return None  # "Indefinite"

    v.offering, v.sold = num("totalOfferingAmount"), num("totalAmountSold")
    v.industry, v.fund_type = first("industryGroupType"), first("investmentFundType")
    street, zipc = first("street1"), first("zipCode")
    v.address = normalize_name(f"{street or ''} {zipc or ''}") or None
    v.state = v.state or first("stateOrCountry")
    for rp in (e for e in root.iter() if e.tag.split("}")[-1] == "relatedPersonInfo"):
        names = {c.tag.split("}")[-1]: (c.text or "").strip() for c in rp.iter()}
        if names.get("stateOrCountry"):
            v.sponsor_states.append(names["stateOrCountry"])
        last, first_name = names.get("lastName", ""), names.get("firstName", "")
        # a company listed as a related person (the GP): "Acme Fund III GP, LLC" in lastName
        if re.search(r"\b(llc|l\.?p\.?|inc|ltd|partners|capital|management|advisors|corp)\b", last, re.I) \
                and first_name.upper() in ("", "N/A", "NA", "-"):  # fmt: skip
            v.entities.append(last)


def is_real_estate_form_d(v: Vehicle) -> bool:
    if v.industry and v.industry != "Pooled Investment Fund":
        return v.industry in REAL_ESTATE_INDUSTRIES
    return bool(_RE_WORDS.search(v.name))  # a pooled fund: its name has to say real estate


# -- dedupe ------------------------------------------------------------------------------------------


_RE_ARM = re.compile(
    r"^(?P<brand>.+?)\s+(?:(?:core|income|credit|value|value-add|opportunit\w*|growth|diversified|"
    r"strategic|tax[- ]advantaged|select|enhanced|global|u\.?s\.?)\s+)*real estate\b"
    r"(?=.*\b(?:fund|trust|reit|income|partners|l\.?p|llc|inc|opportunit\w*|development|genpar)\b)",
    re.I,
)


def sponsor_display(name: str) -> str:
    """A big manager's fund shows as its real estate arm; the fund itself stays in the signal.
    'Fidelity Core Real Estate Fund' -> 'Fidelity Real Estate';
    'J.P. Morgan Real Estate Income Trust, Inc.' -> 'J.P. Morgan Real Estate'; 'KCB Real' -> 'KCB Real Estate'."""
    m = _RE_ARM.match(name.strip())
    if m and m.group("brand").strip(" ,-").lower() not in {
        "the",
        "u.s.",
        "us",
        "american",
        "national",
    }:
        return f"{m.group('brand').strip(' ,-')} Real Estate"
    if re.search(r"\sreal$", name.strip(), re.I):
        return name.strip() + " Estate"
    return name


def group(vehicles: list[Vehicle]) -> list[Candidate]:
    """Vehicles -> sponsors: by sponsor key, then merged when they share an issuer address.
    A vehicle with no usable name stays on its own (keyed by CIK) for the classifier to name."""
    by_key: dict[str, Candidate] = {}
    for v in vehicles:
        k = sponsor_key(v.name) or f"cik:{v.cik}"
        if k in DST_SPONSORS:  # a known sponsor's 1031 program: the sponsor is the candidate
            k = sponsor_key(DST_SPONSORS[k]) or k
        c = by_key.setdefault(
            k, Candidate(k, brand_title(k, v.name) if not k.startswith("cik:") else v.name)
        )
        c.vehicles.append(v)
    # same street address + ZIP: one sponsor (an unnamed vehicle joins the named one)
    by_addr: dict[str, Candidate] = {}
    for c in sorted(by_key.values(), key=lambda c: c.key.startswith("cik:")):
        addrs = {v.address for v in c.vehicles if v.address}
        home = next((by_addr[a] for a in addrs if a in by_addr), None)
        if home is not None and home is not c:
            home.vehicles += c.vehicles
            del by_key[c.key]
            c = home
        for a in addrs:
            by_addr.setdefault(a, c)
    for c in by_key.values():  # a company 8-K filer names itself; a GP entity names its funds
        filer = next((v for v in c.vehicles if v.source == "edgar_8k"), None)
        gp = next((e for v in c.vehicles for e in v.entities if sponsor_key(e) == c.key), None)
        if filer:
            c.name = filer.name
        elif gp:
            named = re.sub(r"\s*\b(?:GP|General Partner)\b.*$", "", gp, flags=re.I).strip(" ,")
            if named and not re.search(r"\bfund\b", named, re.I):  # "X Fund II GP" names a fund
                c.name = named
    return list(by_key.values())


@dataclass
class Known:
    ciks: set[str]
    domains: set[str]
    keys: set[str]
    names: set[str]
    tickers: set[str] = field(default_factory=set)

    def matches(self, c: Candidate) -> bool:
        return (
            any(v.cik in self.ciks for v in c.vehicles)  # a Form D the firm itself filed counts too
            or c.name.strip().upper()
            in self.tickers  # a headline naming the firm by its ticker ("MAA")
            or (c.domain or "") in self.domains
            or c.key in self.keys
            or normalize_name(c.name) in self.names
        )


def known_firms(cfg: Config) -> Known:
    """The universe plus every firm discovery already accepted, reviewed or rejected."""
    con = db.connect(DB_PATH, read_only=True)
    try:
        rows = con.execute(
            "select name, cik, lower(domain) from silver.stg_companies where config_name = ?",
            [cfg.name],
        ).fetchall()
        tickers = {t for (t,) in con.execute(
            "select upper(ticker) from silver.stg_companies where config_name = ? and ticker is not null",
            [cfg.name]).fetchall()}  # fmt: skip
        seen = con.execute(
            "select distinct candidate_key from bronze.raw_discovered where config_name = ? and status <> 'deferred'",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    keys = {sponsor_key(n) for n, _, _ in rows} - {None}
    return Known({c for _, c, _ in rows if c}, {d for _, _, d in rows if d}, keys | {k for (k,) in seen},
                 {normalize_name(n) for n, _, _ in rows}, tickers)  # fmt: skip


# -- fit -------------------------------------------------------------------------------------------


def is_excluded_candidate(c: Candidate, cfg: Config, http: HttpClient) -> bool:
    from tripwire.models import Company
    from tripwire.sources.edgar_universe import fetch_tickers, is_excluded

    if not cfg.universe.exclude:
        return False
    global _TICKERS
    if _TICKERS is None:
        try:
            _TICKERS = {cik: v["ticker"] for cik, v in fetch_tickers(http).items()}
        except Exception:
            _TICKERS = {}
    names = [(c.name, c.cik)] + [
        (v.name, v.cik if v.source == "edgar_8k" else None) for v in c.vehicles
    ]
    return any(is_excluded(Company(name=n, source="edgar", cik=cik, ticker=_TICKERS.get(cik or "")),
                           cfg.universe.exclude) for n, cik in names)  # fmt: skip


_TICKERS: dict[str, str] | None = None


# Strategies that aren't real estate. A Form D pooled fund counts as real estate only if its name
# says so (or its filing industry is a real estate one); the rest are "other" funds.
_LENDING_FUND = re.compile(
    r"\b(?:lending|lenders?|loans?|debt|credit|mortgage|bridge loan|finance)\b", re.I
)
_ACCESS = re.compile(r"\baccess fund\b|\bfeeder fund spc\b|\bofferings? platform\b", re.I)


def is_re_vehicle(v: Vehicle) -> bool:
    if v.source != "form_d":
        return True  # 8-K filers and wire firms are judged by the classifier
    return is_real_estate_form_d(v)


def strategy_problem(c: Candidate) -> tuple[str, str] | None:
    """(status, reason) when real estate isn't the candidate's main strategy, else None."""
    fd = [v for v in c.vehicles if v.source == "form_d"]
    if not fd or any(v.source != "form_d" for v in c.vehicles):
        return None
    if all(_ACCESS.search(v.name) for v in fd):
        return (
            "rejected",
            "access platform: feeds investors into other managers' funds, not a real estate investor",
        )
    if all(_LENDING_FUND.search(v.name) for v in fd):
        return (
            "rejected",
            "lender-only: every fund it filed lends (lending, debt, credit or mortgage funds)",
        )
    re_n = sum(is_re_vehicle(v) for v in fd)
    if 0 < re_n < len(fd) - re_n:
        return "review", f"real estate is one sleeve: {re_n} of {len(fd)} funds are real estate"
    return None


def rule_reject(c: Candidate, min_offering: float) -> str | None:
    if c.vehicles and all(v.source == "form_d" for v in c.vehicles):
        reasons = [single_asset_reason(v.name) for v in c.vehicles]
        if all(reasons):
            return f"single-asset vehicle: {reasons[0]}, not a firm"
    states = {v.state for v in c.vehicles if v.state}
    # the sponsor's HQ decides, read from its GP / managers' addresses on the filing; a vehicle
    # domiciled in Luxembourg or Cayman says nothing about where the firm is
    sponsor = [st for v in c.vehicles for st in v.sponsor_states]
    us_sponsor = bool(sponsor) and sum(st in US_CODES for st in sponsor) * 2 >= len(sponsor)
    if not us_sponsor and sponsor and not set(sponsor) & US_CODES:
        return f"non-US: sponsor based in {sorted(set(sponsor))[0]}"
    if not us_sponsor and not sponsor and states and not states & US_CODES:
        return f"non-US: based in {sorted(states)[0]}"
    fd = [v for v in c.vehicles if v.source == "form_d"]
    if fd and not any(v.source != "form_d" for v in c.vehicles):
        if not any(is_real_estate_form_d(v) for v in fd):
            kinds = sorted({v.industry or "unknown" for v in fd})
            return f"not real estate: Form D industry {', '.join(kinds)}"
        sizes = [x for v in fd for x in (v.offering, v.sold) if x]
        if sizes and max(sizes) < min_offering:
            return f"small: largest offering ${max(sizes) / 1e6:.1f}M, under ${min_offering / 1e6:.0f}M"
    return None


# -- names and checks that also run on firms already accepted ---------------------------------------

# where a fund's name stops naming its sponsor: "Grey Oaks Multifamily Capital | Fund I"
_NAME_STOP = re.compile(
    r"^(?:fund|funds|reits?|income|opportunit\w*|value|value-add|core|core-plus|coreplus|tax|evergreen|op|"
    r"dst|series|portfolio|lenders?|loans?|spv|master|feeder|parallel|offshore|onshore|aiv|co-investment|"
    r"coinvest|employee|u\.?s\.?|us|apartments?|\d+[a-z]?|[ivx]{1,5}|[a-z]|llc|l\.?l\.?c\.?|lp|l\.?p\.?|"
    r"inc|ltd|trust)$",
    re.I,
)
# words a sponsor's own name ends with: "Reverence Capital Partners", "Specialized Multifamily Partners"
_SPONSOR_END = {"partners", "capital", "advisors", "advisers", "management", "group", "investments",
                "investment", "properties", "realty", "residential", "holdings", "ventures", "company",
                "companies"}  # fmt: skip
_GENERIC_FIRST = {
    "american",
    "national",
    "us",
    "u.s.",
    "the",
    "united",
    "global",
    "diversified",
    "strategic",
}
_NOT_CRE_LAND = re.compile(r"\b(?:farmland|timberland|timber|agricultur\w*|vineyards?)\b", re.I)
# a name that is a vehicle, a manager entity or a cut-off key rather than a firm
_VEHICLE_NAME = re.compile(
    r"\bmanager\b|\bfund\b|\bdst\b|\bportfolio\b|\bevergreen\b|\s-\s|\\|\b(?:[ivx]{2,5})\b|\d", re.I
)


def _clean_issuer(name: str) -> str:
    name = re.sub(
        r"\s*[\\/][A-Z]{2}/?\s*$", "", name.strip()
    )  # EDGAR's state tag: "LLC\DE", "/DE/"
    name = re.sub(r"\(.*?\)", " ", name)
    return name.replace(",", " ")


def _case(word: str) -> str:
    return (
        word.capitalize() if word.isupper() and len(word) > 4 else word
    )  # "EVERVIEW" -> "Everview"


def sponsor_from_fund(fund: str) -> str | None:
    """The sponsor's name inside a fund's legal name: up to where the fund part starts, and past
    the sponsor's own closing word if it has one.
    'Cohen & Steers Income Opportunities REIT, Inc.' -> 'Cohen & Steers';
    'Reverence Capital Partners Real Estate Solutions Fund I' -> 'Reverence Capital Partners';
    'Town Lane Real Estate Opportunities Fund II-A LP' -> 'Town Lane'."""
    toks = _clean_issuer(fund).split()
    cut = next(
        (k for k, t in enumerate(toks) if k >= 1 and _NAME_STOP.match(t.strip(".,"))), len(toks)
    )
    pre = toks[:cut]
    end = next(
        (k for k, t in enumerate(pre) if k >= 1 and t.lower().strip(".,") in _SPONSOR_END), None
    )
    if end is not None:
        while end + 1 < len(pre) and pre[end + 1].lower().strip(".,") in _SPONSOR_END:
            end += 1
        pre = pre[: end + 1]
    elif len(pre) >= 4 and [t.lower() for t in pre[-2:]] == ["real", "estate"]:
        pre = pre[:-2]  # "Town Lane Real Estate" -> "Town Lane", but "Doliver Real Estate" stays
    name = " ".join(_case(t) for t in pre).strip(" -,&")
    return name or None


def name_from_funds(key: str, funds: list[str]) -> str | None:
    """The firm's name from its funds (single-property vehicles don't count): one that ends with a
    sponsor word if any, else the most common. None when no fund's name starts with the firm's key
    (the funds belong to someone else), or the name starts with a generic word."""
    first = key.split()[0]
    named = [n for f in funds if (n := sponsor_from_fund(f)) and n.lower().startswith(first)]
    # a single-property vehicle isn't the firm, but its name still votes for what the firm is called
    names = [
        n
        for f in funds
        if not single_asset_reason(f)
        and (n := sponsor_from_fund(f))
        and n.lower().startswith(first)
    ]
    if not names:
        return None
    best = max(
        names,
        key=lambda n: (n.split()[-1].lower() in _SPONSOR_END, named.count(n), -len(n.split())),
    )
    return None if best.split()[0].lower() in _GENERIC_FIRST else best


def recheck(
    key: str, name: str, funds: list[str], has_cik: bool, has_domain: bool
) -> tuple[str, str, str]:
    """(status, reason, name to show) for a discovered firm under today's rules. status is
    accepted | review | rejected; name may be improved from its funds' names."""
    if has_cik:  # a company that files its own 8-Ks is the firm; its funds and DST programs aren't
        if _NOT_CRE_LAND.search(name):
            return "rejected", "not commercial real estate: farmland or timber", name
        if find_place(name)[0] == NON_US:
            return "rejected", "non-US: the firm invests outside the US", name
        return "accepted", "", name
    # judge the funds that carry the firm's name; others grouped in by a shared address only lend
    # evidence ("TPG Japan Realty Value II" is the firm here, not a TPG fund filed from the same office)
    words = key.split()
    own = [
        f
        for f in funds
        if all(w in _clean_issuer(f).lower().replace("-", " ").split() for w in words)
    ] or funds
    real = [f for f in own if not single_asset_reason(f)]
    if own and not real:
        return "rejected", f"single-asset vehicles only: {single_asset_reason(own[0])}", name
    if real and sum(bool(_NOT_CRE_LAND.search(f)) for f in real) * 2 > len(real):
        return "rejected", "not commercial real estate: farmland or timber", name
    # a regional vehicle shown as a firm ("TPG Japan Realty Value II") is non-US; a US sponsor with a
    # Luxembourg or Europe feeder is still a US sponsor (the sponsor's HQ decides), so the firm's own
    # name has to be the foreign one too
    places = [find_place(f)[0] for f in real]
    if real and find_place(name)[0] == NON_US and all(pl == NON_US for pl in places):
        return "rejected", "non-US: a fund investing outside the US, not a US firm", name
    lending = sum(bool(_LENDING_FUND.search(f)) for f in real)
    if real and lending == len(real):
        return "rejected", "lender-only: every fund it filed lends", name
    if real and lending * 3 >= len(real):
        return "review", f"mixed: {lending} of {len(real)} funds lend", name
    shown = name
    if not has_cik and (len(name.split()) == 1 or _VEHICLE_NAME.search(name)):
        better = name_from_funds(key, funds)
        if not better:
            return "review", f"no clear firm name (filed as {name!r})", name
        shown = better
    if len(shown.split()) == 1 and not (has_cik or has_domain):
        return "review", f"only a one-word name ({shown!r}) and no website to confirm it", shown
    return "accepted", "", shown


def facts_for(c: Candidate, homepage: str = "") -> str:
    """What the classifier sees: company-level facts only (no people)."""
    parts = [f"Name: {c.name}"]
    vs = sorted(c.vehicles, key=lambda v: v.filed, reverse=True)[:5]
    if any(v.source == "form_d" for v in vs):
        parts.append("Funds / issuers that filed Form D: " + "; ".join(
            f"{v.name} (industry: {v.industry or '?'}, fund type: {v.fund_type or '-'}, "
            f"offering: {'$%.0fM' % (v.offering / 1e6) if v.offering else 'undisclosed'})"
            for v in vs if v.source == "form_d"))  # fmt: skip
    filer = next((v for v in vs if v.source == "edgar_8k"), None)
    if filer:
        parts.append(f"Files 8-Ks with the SEC under SIC code {filer.sic}")
    wire = [v for v in vs if v.source == "wire"]
    if wire:
        parts.append("Newswire headline: " + wire[0].query)
    if c.state:
        parts.append(f"State: {c.state}")
    if homepage:
        parts.append(f"Own website says: {homepage[:300]}")
    return "\n".join(parts)


def decide(c: Candidate, label: FirmLabel | None, cfg: Config) -> None:
    d = cfg.discovery
    if label is None:
        c.status, c.reason = "review", "the classifier returned nothing"
        return
    c.label = label
    if label.sponsor_name and c.key.startswith("cik:"):
        c.name = label.sponsor_name
    kind = label.firm_type.replace("_", " ")
    if label.us_hq is False and not (c.state and c.state in US_CODES):
        # the sponsor's HQ decides; a US filing address on any of its vehicles says US
        c.status, c.reason = "rejected", f"non-US: {label.reason}"
    elif label.firm_type in d.accept_types and label.confidence >= d.accept_confidence:
        c.status, c.reason = "accepted", f"{kind}: {label.reason}"
        status, why, shown = recheck(
            c.key, c.name, [v.name for v in c.vehicles], bool(c.cik), bool(c.domain)
        )
        if status != "accepted":
            c.status, c.reason = status, why
        c.name = shown
    elif label.firm_type in d.accept_types or label.firm_type == "unclear":
        c.status, c.reason = "review", f"{kind}, confidence {label.confidence:.2f}: {label.reason}"
    elif label.confidence < 0.5:
        c.status, c.reason = (
            "review",
            f"maybe {kind} (confidence {label.confidence:.2f}): {label.reason}",
        )
    else:
        c.status, c.reason = "rejected", f"{kind}: {label.reason}"


# -- domains (free: the firm's own filings, autocomplete, the site itself) ---------------------------

AUTOCOMPLETE = "https://autocomplete.clearbit.com/v1/companies/suggest"


_RE_STRONG = re.compile(
    r"\b(real estate|realty|reits?|multifamily|apartments|propert(?:y|ies)|investments?|investors?|"
    r"funds?|portfolios?|acquisitions?|asset management|commercial real estate)\b",
    re.I,
)


_RE_SPECIFIC = re.compile(
    r"\b(real estate|realty|reits?|multifamily|apartments|propert(?:y|ies)|commercial real estate)\b",
    re.I,
)
# a US firm's site: .com / .net / .org / .us, never a country domain ("principal.com.hk")
_US_TLD = re.compile(r"\.(com|net|org|us|co|io|group|partners|capital|properties|realty)$", re.I)


def names_brand(text: str, key: str) -> bool:
    """The brand as whole words ("ta realty" in "TA Realty Advisors"), never a substring."""
    return bool(
        re.search(r"\b" + r"[\s.\-]+".join(map(re.escape, key.split())) + r"\b", text, re.I)
    )


def domain_guessable(key: str) -> bool:
    """A short brand ("ta", "br", "zt") matches too many sites: no guessing, needs_domain."""
    return len(key.replace(" ", "")) >= 4 and not key.startswith("cik:")


def site_says(http: HttpClient, robots: Robots, domain: str, key: str) -> str | None:
    """The homepage's opening text if it names the firm (whole words) and talks about real estate
    investing (at least two distinct terms like real estate, properties, investment, fund)."""
    url = f"https://{domain}/"
    try:
        if not robots.allowed(url):
            return None
        r = http.get(url, source="pages", ttl_hours=24 * 30)
    except Exception:
        return None
    if not r.ok:
        return None
    text = " ".join(html_to_text(r.text, url)[0][:4000].split())
    terms = {m.lower() for m in _RE_STRONG.findall(text)}
    real_estate = _RE_SPECIFIC.search(text)  # "investors" and "portfolio" alone fit a biotech too
    if names_brand(text, key) and len(terms) >= 2 and real_estate:
        return text[:400]
    return None


def resolve_domain(http: HttpClient, robots: Robots, c: Candidate) -> str:
    """Sets c.domain (verified against the site) and returns what the homepage says."""
    if c.cik:  # an SEC filer: its own 8-Ks name its website (the universe uses the same rule)
        from tripwire.sources.domains import choose_domain, domains_from_8ks

        try:
            m = choose_domain(c.name, None, domains_from_8ks(http, c.cik), [])
        except Exception:
            m = None
        if m:
            c.domain, c.domain_via = m.domain, "edgar_8k"
            return ""
    if not domain_guessable(c.key):
        return ""
    guesses: list[str] = []
    try:
        if robots.allowed(f"{AUTOCOMPLETE}?query=x"):
            r = http.get(AUTOCOMPLETE, source="pages", ttl_hours=24 * 30, params={"query": c.name})
            if r.ok:
                guesses += [s["domain"] for s in r.json()[:3]
                            if s.get("domain") and names_brand(s.get("name", ""), c.key)]  # fmt: skip
    except Exception:
        pass
    flat = c.key.replace(" ", "")
    guesses += [f"{flat}.com", f"{flat}capital.com", f"{flat}partners.com"]
    for d in dict.fromkeys(guesses):
        if not _US_TLD.search(d):
            continue
        said = site_says(http, robots, d, c.key)
        if said:
            c.domain, c.domain_via = d, "site_check"
            return said
    return ""


# -- the run ---------------------------------------------------------------------------------------


@dataclass
class Funnel:
    candidates: int = 0
    by_source: Counter = field(default_factory=Counter)
    after_dedupe: int = 0
    known: int = 0
    rule_rejected: int = 0
    classified: int = 0
    accepted: int = 0
    review: int = 0
    rejected: int = 0
    deferred: int = 0
    scored: int = 0
    excluded: int = 0  # on the config's exclude list: dropped, never shown
    found: list[Candidate] = field(default_factory=list)
    timed_out: dict[str, str] = field(default_factory=dict)  # host -> URL skipped after 15s


def progress(msg: str) -> None:
    """A line on stderr per phase, so a slow phase is visible instead of looking hung."""
    print(f"[discover {datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


def discover(cfg: Config, http: HttpClient, llm: LLM | None, today: date, days: int,
             wire_vehicles: list[Vehicle] | None = None) -> Funnel:  # fmt: skip
    f = Funnel()
    robots = Robots(http)
    sics = {str(s) for s in cfg.discovery.sic_codes}
    t0 = time.monotonic()
    fd = form_d_vehicles(http, today, days)
    ek = eight_k_vehicles(http, today, days, sics)
    progress(
        f"search: {len(fd)} Form D issuers, {len(ek)} 8-K filers ({time.monotonic() - t0:.0f}s)"
    )
    wv = wire_vehicles or []
    vehicles = fd + ek + wv
    f.candidates = len(vehicles)
    f.by_source = Counter(v.source for v in vehicles)

    known = known_firms(cfg)
    # cheap first: drop vehicles whose sponsor is already known before reading any Form D
    fresh = [v for v in vehicles if not (sponsor_key(v.name) in known.keys or v.cik in known.ciks)]
    groups = group(fresh)
    f.known = len(group(vehicles)) - len(groups)
    progress(f"dedupe: {len(groups)} new sponsors to read ({time.monotonic() - t0:.0f}s)")
    for i, c in enumerate(
        groups, 1
    ):  # one Form D read per sponsor (its newest filing), more only if needed
        if i % 25 == 0:
            progress(f"  Form D read {i}/{len(groups)} ({time.monotonic() - t0:.0f}s)")
        fds = sorted(
            (v for v in c.vehicles if v.source == "form_d"), key=lambda v: v.filed, reverse=True
        )
        for v in fds[:3]:
            read_form_d(http, v)
            if (
                is_real_estate_form_d(v)
                and max(v.offering or 0, v.sold or 0) >= cfg.discovery.min_offering_usd
            ):
                break
    groups = [c for c in group([v for c in groups for v in c.vehicles]) if not known.matches(c)]
    # the config's exclude list (customers, do-not-contact) wins over everything: matched on the
    # firm's or a vehicle's name, or an SEC filer's ticker. Dropped here, never saved or scored.
    excluded = {c.key for c in groups if is_excluded_candidate(c, cfg, http)}
    f.excluded = len(excluded)
    groups = [c for c in groups if c.key not in excluded]
    f.after_dedupe = len(groups)

    todo = []
    for c in groups:
        why = rule_reject(c, cfg.discovery.min_offering_usd)
        strat = None if why else strategy_problem(c)
        if why and why.startswith("non-US"):
            # a filing that shows only offshore vehicles can't show where the sponsor sits: a US
            # manager's Luxembourg feeder lists Luxembourg directors. A person decides.
            c.status = "review"
            c.reason = f"sponsor HQ unknown: only offshore vehicles on file ({why[8:]}); may be a US manager's fund"
        elif why:
            c.status, c.reason = "rejected", why
            f.rule_rejected += 1
        elif strat:
            c.status, c.reason = strat
            f.rule_rejected += strat[0] == "rejected"
        else:
            todo.append(c)
    # biggest first, so the per-run cap keeps the most substantial firms
    todo.sort(key=lambda c: c.max_offering, reverse=True)
    progress(
        f"fit: {len(todo)} to classify, {f.rule_rejected} rejected by rule ({time.monotonic() - t0:.0f}s)"
    )
    for i in range(0, len(todo), CLASSIFY_BATCH):
        batch = todo[i : i + CLASSIFY_BATCH]
        try:
            labels = classify(llm, [facts_for(c) for c in batch]) if llm else [None] * len(batch)
        except SpendCapExceeded:
            for c in todo[i:]:
                c.status, c.reason = "deferred", "discovery Haiku cap reached this run"
            break
        except LLMError:
            for c in batch:
                c.status, c.reason = (
                    "deferred",
                    "the classifier failed on this batch; retried next run",
                )
            continue
        for c, lab in zip(batch, labels, strict=True):
            decide(c, lab, cfg)
            f.classified += 1
    accepted = [c for c in todo if c.status == "accepted"]
    for c in accepted[cfg.discovery.max_new_per_run :]:
        c.status, c.reason = (
            "deferred",
            f"over this run's cap of {cfg.discovery.max_new_per_run} new firms",
        )
    need = [c for c in todo if c.status == "accepted"]  # only scored firms need a domain now
    progress(f"domains: {len(need)} firms ({time.monotonic() - t0:.0f}s)")
    for i, c in enumerate(need, 1):
        if i % 25 == 0:
            progress(f"  domain {i}/{len(need)} ({time.monotonic() - t0:.0f}s)")
        resolve_domain(http, robots, c)
        if c.domain and known.matches(c):
            c.status, c.reason = "known", "already in the universe (same domain)"
    f.found = groups
    f.timed_out = dict(http.timed_out)
    for s in ("accepted", "review", "rejected", "deferred"):
        setattr(f, s, sum(c.status == s for c in groups))
    return f


def save(cfg: Config, run_id: str, f: Funnel) -> None:
    rows = []
    for c in f.found:
        if c.status not in ("accepted", "review", "rejected", "deferred"):
            continue
        lab = c.label
        rows.append((run_id, cfg.name, c.key, c.name, c.cik, c.domain, c.domain_via, c.state,
                     lab.firm_type if lab else None, lab.confidence if lab else None, c.status, c.reason,
                     c.sources, [v.url for v in sorted(c.vehicles, key=lambda v: v.filed, reverse=True)][:5],
                     [v.name for v in c.vehicles][:10], c.max_offering or None, c.first_seen,
                     c.status in ("accepted", "review") and not c.domain))  # fmt: skip
    # the name shown to people: a big manager's fund as its real estate arm (the legal name stays
    # the one used to search filings, so the fund's own Form Ds keep matching)
    from tripwire.models import Company

    brands = []
    for c in f.found:
        shown = sponsor_display(c.name)
        if c.status == "accepted" and shown != c.name:
            key = Company(name=c.name, source="discovery", cik=c.cik, domain=c.domain).key
            brands.append(
                (cfg.name, key, "brand_name", shown, "discovery", "the sponsor's real estate arm")
            )
    con = db.connect(DB_PATH)
    try:
        db.insert(
            con,
            "bronze.raw_overrides",
            ("config_name", "company_key", "field", "value", "via", "evidence"),
            brands,
        )
        db.insert(con, "bronze.raw_discovered",
                  ("run_id", "config_name", "candidate_key", "name", "cik", "domain", "domain_via",
                   "hq_state", "firm_type", "confidence", "status", "reason", "sources", "evidence_urls",
                   "vehicles", "max_offering", "first_seen", "needs_domain"), rows)  # fmt: skip
    finally:
        con.close()


def rejudge(cfg: Config) -> list[tuple[str, str, str, str]]:
    """Today's rules on firms already accepted: better names (a display override, so the firm's
    stored signals stay attached) and verdicts that changed (a new row: the latest verdict wins).
    Returns [(old name, new status, name shown, why)] for every firm that changed."""
    from tripwire.models import Company

    con = db.connect(DB_PATH, read_only=True)
    try:
        rows = con.execute(
            """select candidate_key, name, cik, domain, domain_via, hq_state, firm_type, confidence, sources,
                      evidence_urls, vehicles, max_offering, first_seen
               from bronze.raw_discovered where config_name = ?
               qualify row_number() over (partition by candidate_key order by seen_at desc) = 1
                   and status = 'accepted'""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    run_id = f"rejudge-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    verdicts, brands, changed = [], [], []
    for (
        key,
        name,
        cik,
        domain,
        via,
        state,
        ftype,
        conf,
        sources,
        urls,
        vehicles,
        offering,
        first,
    ) in rows:
        status, why, shown = recheck(key, name, list(vehicles or []), bool(cik), bool(domain))
        if status != "accepted":
            verdicts.append((run_id, cfg.name, key, name, cik, domain, via, state, ftype, conf, status,
                             f"rechecked: {why}", sources, urls, vehicles, offering, first, False))  # fmt: skip
            changed.append((name, status, shown, why))
        elif shown != name:
            company_key = Company(name=name, source="discovery", cik=cik, domain=domain).key
            brands.append(
                (
                    cfg.name,
                    company_key,
                    "brand_name",
                    shown,
                    "discovery",
                    "named from its funds' filings",
                )
            )
            changed.append((name, "renamed", shown, ""))
    con = db.connect(DB_PATH)
    try:
        db.insert(con, "bronze.raw_overrides", db.OVERRIDE_COLUMNS, brands)
        db.insert(con, "bronze.raw_discovered",
                  ("run_id", "config_name", "candidate_key", "name", "cik", "domain", "domain_via",
                   "hq_state", "firm_type", "confidence", "status", "reason", "sources", "evidence_urls",
                   "vehicles", "max_offering", "first_seen", "needs_domain"), verdicts)  # fmt: skip
    finally:
        con.close()
    return changed


def accepted_companies(cfg: Config):
    """Accepted discovered firms as universe companies (latest row per firm; earliest first_seen)."""
    from tripwire.models import Company

    con = db.connect(DB_PATH, read_only=True)
    try:
        rows = con.execute(
            """select name, cik, domain, domain_via, hq_state, firm_type, evidence_urls[1]
               from bronze.raw_discovered where config_name = ?
               qualify row_number() over (partition by candidate_key order by seen_at desc) = 1
                   and status = 'accepted'""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    return [
        Company(
            name=n,
            source="discovery",
            cik=cik,
            domain=d,
            domain_via=via,
            hq_state=st,
            company_type=t,
            source_url=url,
            domain_evidence="checked on the firm's own site" if d else None,
        )  # fmt: skip
        for n, cik, d, via, st, t, url in rows
    ]


# -- newswires -------------------------------------------------------------------------------------


class _Actor(BaseModel):
    index: int
    company: str | None = None  # the firm that bought, raised, sold, developed or hired


class _Actors(BaseModel):
    items: list[_Actor]


ACTOR_SYSTEM = """For each numbered real estate news headline, give the company that DID the thing
(bought, sold, raised a fund, developed, financed its own project, named an executive), exactly as
written in the headline. Use null if no company is named or the subject is a person, a city or an
agency. Never give a person's name."""


def wire_vehicles(
    http: HttpClient, llm: LLM | None, cfg: Config, today: date, days: int
) -> list[Vehicle]:
    """Headlines from real estate newswire feeds (robots.txt allowing) -> the firm behind each.
    Feeds carry only recent items, so a backfill finds only what the feed still lists."""
    import xml.etree.ElementTree as ET2
    from email.utils import parsedate_to_datetime

    robots = Robots(http)
    items = []
    for feed in cfg.discovery.wire_feeds:
        if not robots.allowed(feed):
            continue
        r = http.get(feed, source="news", ttl_hours=6)
        if not r.ok:
            continue
        for it in ET2.fromstring(r.text).findall("./channel/item"):
            title, link, pub = it.findtext("title"), it.findtext("link"), it.findtext("pubDate")
            try:
                d = parsedate_to_datetime(pub or "").date()
            except (TypeError, ValueError):
                continue
            if title and link and (today - d).days <= days:
                items.append((" ".join(title.split()), link.strip(), d.isoformat()))
    if not items or llm is None:
        return []
    items = list(dict.fromkeys(items))[:60]
    found: list[_Actor] = []
    for start in range(0, len(items), 20):  # batches of 20 headlines
        chunk = items[start : start + 20]
        numbered = "\n".join(f"{i}. {t}" for i, (t, _, _) in enumerate(chunk, start=start))
        try:
            out = llm.parse(bucket="discovery_haiku", system=ACTOR_SYSTEM, user=numbered,
                            output_model=_Actors, max_tokens=60 * len(chunk) + 200)  # fmt: skip
        except SpendCapExceeded:
            break
        except LLMError:
            continue  # this batch is skipped; the feed comes round again tomorrow
        found += out.items
    vs = []
    for a in found:
        if (
            a.company
            and 0 <= a.index < len(items)
            and a.company.lower() in items[a.index][0].lower()
        ):
            title, link, d = items[a.index]
            vs.append(Vehicle(a.company, f"wire:{link}", "wire", link, d, query=title))
    return vs


def reset(cfg: Config) -> dict[str, int]:
    """Forget every discovered firm for this config (to re-judge them under new rules), then the
    caller rebuilds dbt. Only discovery's own rows go: the universe and its signals stay. Without
    the rebuild, silver still lists the old firms and a rerun would treat them as already known."""
    where = {
        "raw_discovered": "run_id like 'discovery-%'",
        "raw_companies": "source = 'discovery'",
        "raw_hiring_checks": "run_id like 'discovery-%'",
        "raw_job_postings": "run_id like 'discovery-%'",
        "raw_events": "run_id like 'discovery-%'",
        "raw_runs": "mode = 'discovery'",
        "raw_overrides": "via = 'discovery' and field = 'brand_name'",
    }
    con = db.connect(DB_PATH)
    try:
        return {t: con.execute(f"delete from bronze.{t} where config_name = ? and {w}", [cfg.name]).fetchone()[0]
                for t, w in where.items()}  # fmt: skip
    finally:
        con.close()


def save_funnel(cfg: Config, run_id: str, f: Funnel, today: date, days: int) -> None:
    import json

    con = db.connect(DB_PATH)
    try:
        db.insert(con, "bronze.raw_discovery_runs",
                  ("run_id", "config_name", "run_on", "days", "candidates", "by_source", "known", "excluded",
                   "after_dedupe", "accepted", "review", "rejected", "deferred"),
                  [(run_id, cfg.name, today, days, f.candidates, json.dumps(dict(f.by_source)), f.known,
                    f.excluded, f.after_dedupe, f.accepted, f.review, f.rejected, f.deferred)])  # fmt: skip
    finally:
        con.close()
