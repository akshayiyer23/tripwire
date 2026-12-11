"""Facts from each public company's latest 10-K: employee count and external management.

Only the first few MB of the filing are read (Item 1, which holds both facts, comes early).
The extracted facts are cached per filing (accession number), not the multi-MB document.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tripwire.html_text import html_to_text
from tripwire.http import HttpClient, OfflineCacheMiss

PREFIX_BYTES = 3_000_000

_NUM = r"(\d{1,3}(?:,\d{3})+|\d{1,6})"
_STAFF = r"(?:employees|people|persons|individuals|associates|team members|professionals)\b"
# Real phrasings seen in REIT 10-Ks:
#   "we employed approximately 3,600 persons"   "our workforce consisted of 54 full-time employees"
#   "employed 85 talented and dedicated associates"   "employed an aggregate of 3,614 full and
#   part time employees"   "a total of 710 persons were employed by the Company"
_EMP = re.compile(
    r"\b(?:had|employ(?:ed|s)?|has|have|consist(?:ed|s)? of|workforce of|team of)\s+"
    r"(?:approximately|about|around|a total of|an aggregate of|over|more than)?\s*"
    + _NUM
    + r"\s+(?:[a-z-]+\s+){0,4}?"
    + _STAFF,
    re.I,
)
_EMP_PASSIVE = re.compile(
    r"\b(?:a total of|approximately|about)?\s*"
    + _NUM
    + r"\s+"
    + _STAFF
    + r"\s+(?:were|are) employed",
    re.I,
)
_EMP_SECTION = re.compile(r"\b(human capital|employees)\b", re.I)
# "We do not have any employees" but NOT "...any employees in our direct employment represented
# by collective bargaining agreements" (that REIT has staff; none of them are unionized).
_NO_EMP = re.compile(
    r"\bwe (?:currently )?(?:do not|don't) have any employees\b"
    r"(?!\s+(?:in|represented|covered|who|that|subject|under|party))"
    r"|\bwe (?:currently )?have no employees\b"
    r"(?!\s+(?:in|represented|covered|who|that|subject|under|party))",
    re.I,
)
# The subject must be the REIT itself, not "our joint ventures are externally managed".
_EXT = re.compile(
    r"\b(?:we|the company)\s+(?:are|is|have been|became)\s+(?:currently\s+)?"
    r"(?:an?\s+|organized as [^.]{0,60}?)?externally[- ]managed\b",
    re.I,
)
_NAME = r"([A-Z][A-Za-z0-9&.,'’ -]{2,80}?)"
_MGR_PATTERNS = [
    # "Bimini Advisors, LLC (“Bimini Advisors,” or our “Manager”)"
    re.compile(
        _NAME
        + r"\s*\((?:[^)]{0,60}?)(?:our|the)\s*[“\"]?(?:external\s+)?(?:Manager|Advisor|Adviser)\b"
    ),
    # "externally managed by BXMT Advisors L.L.C. (...)" / "... by Pennymac Capital Management, LLC"
    re.compile(
        r"externally[- ]managed by (?!our\b|the\b|an?\b)"
        + _NAME
        + r"(?:\s*\(|,? pursuant|\.(?=\s)|;| and | an? )"
    ),
    # "we are advised by Inland Real Estate Income Advisor, LLC"
    re.compile(
        r"\b(?:is|are) (?:externally )?(?:managed|advised) by (?!our\b|the\b|an?\b)"
        + _NAME
        + r"(?:\s*\(|,? pursuant|\.(?=\s)|;| and | an? |, our)"
    ),
    # "our manager, The RMR Group LLC,"
    re.compile(r"\bour (?:external )?(?:manager|advisor|adviser), " + _NAME + r"(?:,|\s*\()"),
]


# Residential/agency mortgage language vs commercial-property language in Item 1.
# Measured on all 196 public firms: agency/residential mREITs score 150-400 residential hits
# with few commercial ones; commercial lenders invert it (see docs/build-log.md #33).
_RESI = re.compile(
    r"agency (?:rmbs|mbs|securities|mortgage[- ]backed securities)|residential mortgage[- ]backed"
    r"|residential mortgage|residential (?:whole )?loans|non-agency rmbs|\brmbs\b|mortgage servicing rights",
    re.I,
)
_COMM = re.compile(
    r"commercial real estate|commercial mortgage|\bcre\b|commercial (?:property|properties)|\bcmbs\b|multifamily",
    re.I,
)
RESI_MIN_HITS = 20
RESI_RATIO = 2.0

# REITs whose business isn't investing in commercial property: towers, data centers, billboards,
# timber, prisons, records storage, energy. Counted the same way, against property-type words.
SECTORS = {
    # Not bare "towers": office REITs own "office towers".
    "towers": r"(?:communications?|wireless|cell|telecom\w*) towers?|tower sites?|wireless infrastructure"
    r"|\bour towers\b|towers? (?:portfolio|leasing|business|operations|assets|count)"
    r"|(?:owned|leased|acquired|built) towers|site leasing|site development|ground leases? under"
    r"|communications sites?|small cells?|wireless carriers|route miles|fiber network",
    "data_centers": r"data cent(?:er|re)s?|colocation|interconnection|hyperscale",
    "outdoor_advertising": r"billboards?|outdoor advertising|advertising (?:structures|displays|faces)"
    r"|transit advertising|advertising space",
    "timber": r"timberlands?|\btimber\b|sawlogs?|wood products|pulpwood|harvest volumes?",
    "farmland": r"farmland|\bfarms?\b|tillable|row crops|permanent crops|\bcrops?\b|agricultur\w*"
    r"|orchards?|vineyards?|irrigat\w*|tenant farmers?|growers?",
    "prisons": r"correctional|detention|incarcerat\w*|\binmates?\b|reentry|offenders?",
    "document_storage": r"records management|information management|secure shredding|shredding"
    r"|records and information|physical storage|records storage|storage of (?:physical )?records"
    r"|cubic feet|asset (?:lifecycle|disposition)|digital solutions|boxes",
    "energy_infrastructure": r"solar|renewable energy|power generation|electric transmission"
    r"|pipelines?|railroad|greenhouses?|megawatts?|\bmw\b|power plants?|bitcoin|mining",
}
_SECTOR_RX = {k: re.compile(v, re.I) for k, v in SECTORS.items()}
# Property-type language of a commercial-property investor.
_CRE = re.compile(
    r"office (?:buildings?|properties|space|portfolio)|shopping cent(?:er|re)s?|retail (?:properties|centers?)"
    r"|industrial (?:properties|buildings|assets)|warehouses?|multifamily|apartments?|\bhotels?\b"
    r"|self[- ]storage|medical office|senior housing|net lease|grocery[- ]anchored|life science"
    r"|commercial real estate|commercial (?:property|properties)|logistics (?:facilities|real estate|properties)"
    r"|distribution (?:centers?|facilities)|industrial real estate",
    re.I,
)
SECTOR_MIN_HITS = 60
SECTOR_RATIO = 1.5


def classify_focus(resi: int, comm: int, sector_hits: dict[str, int], cre_hits: int) -> str | None:
    """'residential_mortgage', a non-CRE sector name, or None (a commercial-property investor)."""
    if resi >= RESI_MIN_HITS and resi > RESI_RATIO * comm:
        return "residential_mortgage"
    # Flag on all non-CRE language together (a tower REIT also talks data centers and fiber);
    # the label is the sector it talks about most.
    total = sum(sector_hits.values())
    if sector_hits and total >= SECTOR_MIN_HITS and total > SECTOR_RATIO * cre_hits:
        return max(sector_hits.items(), key=lambda kv: kv[1])[0]
    return None


# Commercial mortgage lenders. Step 1 (free, from the saved counts): commercial-mortgage language
# against property-type language. Owners sit under 0.8, so only firms at 0.8+ go to step 2.
# Step 2: their 10-K re-read for lending language (loan originations, borrowers, loans held for
# investment, ...) against owning language (tenants, occupancy, square feet, ...). Measured on the
# 35 firms at 0.8+ (build log #88): every lender scored 1.7 or more, every owner 0.66 or less.
SCREEN_RATIO = 0.8
LENDING_MIN = 40
LENDING_RATIO = 1.5
_LENDING = re.compile(
    r"\b(?:first|senior|mezzanine|bridge|whole|subordinate[d]?|commercial mortgage) (?:mortgage )?loans?\b"
    r"|\bloan originations?\b|\boriginat\w+ (?:of )?(?:commercial )?(?:real estate )?(?:mortgage )?loans\b"
    r"|\bloan portfolio\b|\bloans held for investment\b|\bborrowers?\b",
    re.I,
)
_OWNING = re.compile(
    r"\btenants?\b|\boccupan(?:cy|t)\b|\bsquare feet\b|\brentable\b|\bleased (?:to|by)\b"
    r"|\bour properties\b|\bacres\b",
    re.I,
)


def lending_counts(http: HttpClient, url: str, cache_dir: Path) -> tuple[int, int]:
    """(lending, owning) mentions in a 10-K's first PREFIX_BYTES; cached per filing."""
    path = cache_dir / "tenk_lending_v1" / (url.rsplit("/", 2)[-2] + ".json")
    if path.exists():
        return tuple(json.loads(path.read_text()))
    r = http.get_prefix(url, source="edgar", max_bytes=PREFIX_BYTES)
    t = html_to_text(r.text, url)[0] if r.ok else ""
    out = (len(_LENDING.findall(t)), len(_OWNING.findall(t)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out))
    return out


def is_commercial_lender(commercial_hits: int, cre_hits: int, counts=None) -> bool:
    """`counts`: a callable returning (lending, owning), only called for firms past the screen."""
    if commercial_hits / (cre_hits + 1) < SCREEN_RATIO or counts is None:
        return False
    lending, owning = counts()
    return lending >= LENDING_MIN and lending / (owning + 1) >= LENDING_RATIO


@dataclass
class TenKFacts:
    filing_url: str | None = None
    employees: int | None = None
    employees_quote: str | None = None
    externally_managed: bool = False
    no_employees: bool = False
    manager_name: str | None = None
    manager_quote: str | None = None
    residential_hits: int = 0
    commercial_hits: int = 0
    business_focus: str | None = None  # 'residential_mortgage', a non-CRE sector, or None
    sector_hits: dict[str, int] = field(default_factory=dict)
    cre_hits: int = 0

    @property
    def skip_hiring(self) -> bool:
        """Externally managed with no staff of its own: hiring happens at the manager."""
        return self.externally_managed and (self.no_employees or not self.employees)


def _quote(t: str, m: re.Match, before: int = 60, after: int = 120) -> str:
    return t[max(0, m.start() - before) : m.end() + after].strip()


def parse_10k_text(text: str) -> TenKFacts:
    t = " ".join(text.split())
    f = TenKFacts()
    f.residential_hits, f.commercial_hits = len(_RESI.findall(t)), len(_COMM.findall(t))
    f.sector_hits = {k: len(rx.findall(t)) for k, rx in _SECTOR_RX.items()}
    f.cre_hits = len(_CRE.findall(t))
    f.business_focus = classify_focus(
        f.residential_hits, f.commercial_hits, f.sector_hits, f.cre_hits
    )

    m = _NO_EMP.search(t)
    if m:
        f.no_employees, f.employees, f.employees_quote = True, 0, _quote(t, m)
    else:
        # Prefer a count inside a "Human Capital"/"Employees" section; fall back to anywhere.
        hit = None
        for sec in _EMP_SECTION.finditer(t):
            hit = _EMP.search(t, sec.start(), sec.start() + 1500)
            if hit:
                break
        hit = hit or _EMP.search(t) or _EMP_PASSIVE.search(t)
        if hit:
            # The verb + number + noun shape already skips tax boilerplate like
            # "held by 100 or more persons" (no verb we accept, and "or more" breaks the match).
            f.employees, f.employees_quote = int(hit.group(1).replace(",", "")), _quote(t, hit)

    ext = _EXT.search(t)
    if ext and not re.search(r"\b(?:not|no longer)\s+externally", t[ext.start() : ext.end()], re.I):
        f.externally_managed = True
        # An externally managed REIT's 10-K often quotes the MANAGER's headcount
        # ("Ares had approximately 4,250 employees"). Only keep a count the REIT states about itself.
        if f.employees_quote and not re.search(
            r"\b(?:we|the company)\s+(?:had|employ|have|has|consist)", f.employees_quote, re.I
        ):
            f.employees, f.employees_quote = None, None
    if f.externally_managed or f.no_employees:
        for rx in _MGR_PATTERNS:
            for mm in rx.finditer(t):
                name = clean_manager_name(mm.group(1))
                if name:
                    f.manager_name, f.manager_quote = name, _quote(t, mm, 20, 80)
                    break
            if f.manager_name:
                break
    if f.no_employees and not f.externally_managed:
        # "No employees" REITs are run by an outside manager/advisor even if the 10-K
        # never uses the exact words "externally managed".
        f.externally_managed = True
    return f


_LOWER_OK = {"of", "and", "the", "de", "la", "&"}
_ORG_SUFFIX = re.compile(
    r"(?:L\.?L\.?C|L\.?P|Inc|Corporation|Corp|Company|Co|Group|Management|Advisors?|Adviser|"
    r"Partners|Capital|Ltd|Manager)\.?$"
)
_GENERIC = {"manager", "advisor", "adviser", "the manager", "the advisor"}


def clean_manager_name(raw: str) -> str | None:
    """Keep only things that look like an organization name; otherwise None (never guess)."""
    name = re.split(
        r",? an? (?:Delaware|Maryland|New York|[A-Z][a-z]+) (?:limited|corporation|statutory)", raw
    )[0]
    name = re.split(r"\bour (?:external )?(?:advisor|adviser|manager), ", name)[-1]
    name = name.strip(" ,.;:“”\"'")
    words = name.split()
    if not (1 <= len(words) <= 8) or name.lower() in _GENERIC:
        return None
    if any(w[0].islower() and w.lower() not in _LOWER_OK for w in words):
        return None  # sentence fragments like "Manager are not fair"
    if words[0].lower() in {"following", "in", "because", "company", "the sreit", "we", "our"}:
        return None
    if words[-1] in {"We", "Our"}:
        return None
    # An organization suffix, or a short brand ("KKR", "The RMR Group" passes via suffix).
    if not _ORG_SUFFIX.search(name) and len(words) > 2:
        return None
    return name


def latest_10k_url(http: HttpClient, cik: str) -> str | None:
    r = http.get(f"https://data.sec.gov/submissions/CIK{cik}.json", source="edgar", ttl_hours=24)
    if not r.ok:
        return None
    recent = r.json()["filings"]["recent"]
    for i, form in enumerate(recent["form"]):
        if form == "10-K":
            acc = recent["accessionNumber"][i].replace("-", "")
            return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{recent['primaryDocument'][i]}"
    return None


def fetch_10k_facts(http: HttpClient, cik: str, cache_dir: Path) -> TenKFacts:
    url = latest_10k_url(http, cik)
    if not url:
        return TenKFacts()
    # v4: adds the farmland sector. Bump the folder name whenever parse_10k_text learns a new fact
    # (and snapshot.CACHE_PARTS with it, so the daily run gets the new counts).
    path = cache_dir / "tenk_facts_v4" / (url.rsplit("/", 2)[-2] + ".json")  # accession number
    if path.exists():
        f = TenKFacts(**json.loads(path.read_text()))
        # The rule is re-applied to the saved counts, so tuning it needs no download.
        f.business_focus = classify_focus(
            f.residential_hits, f.commercial_hits, f.sector_hits, f.cre_hits
        )
        return f
    try:
        r = http.get_prefix(url, source="edgar", max_bytes=PREFIX_BYTES)
    except OfflineCacheMiss:
        return TenKFacts(filing_url=url)
    if not r.ok:
        return TenKFacts(filing_url=url)
    facts = parse_10k_text(html_to_text(r.text, url)[0])
    facts.filing_url = url
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(facts)))
    return facts
