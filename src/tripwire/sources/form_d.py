"""Private fund raises from SEC Form D (free; found through EDGAR full-text search).

A Form D is filed within 15 days of a fund's first sale and amended as it raises more.
  new Form D                          -> fund_raise ("has raised $X for a new fund so far")
  Form D/A with more sold than before -> fund_raise ("raised another $Z for its fund")
  Form D/A with no change             -> other (routine annual amendment, not a signal)
Only filings whose issuer name starts with the firm's name count, so a fund that merely
mentions the firm in its text does not.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, timedelta

from tripwire.config import normalize_name
from tripwire.http import HttpClient
from tripwire.models import Company, Event
from tripwire.sources.domains import GENERIC_WORDS
from tripwire.vehicles import single_asset_reason

EFTS = "https://efts.sec.gov/LATEST/search-index"
WINDOW_DAYS = 90
_LEGAL = (
    ", inc.",
    ", inc",
    " inc.",
    " inc",
    " corp.",
    " corp",
    " corporation",
    ", llc",
    " llc",
    ", l.p.",
    " l.p.",
    " lp",
    " co.",
    " trust",
    " /ma/",
    " /tx/",
    " /new/",
)


@dataclass
class FormD:
    entity: str
    cik: str
    accession: str
    form: str
    filed: str
    offering: int | None
    sold: int | None
    previous_accession: str | None
    industry: str | None
    fund_type: str | None


def search_name(name: str) -> str:
    """'KIMCO REALTY CORP' -> 'KIMCO REALTY' (what fund names usually start with)."""
    n = name.strip()
    low = n.lower()
    for suffix in _LEGAL:
        if low.endswith(suffix):
            n, low = n[: -len(suffix)].strip(" ,"), low[: -len(suffix)].strip(" ,")
    return n


_BRAND_DROP = {
    "capital",
    "partners",
    "management",
    "investments",
    "investment",
    "advisors",
    "properties",
    "realty",
    "real",
    "estate",
    "asset",
    "global",
    "us",
    "america",
}
REAL_ESTATE_INDUSTRIES = {
    "Pooled Investment Fund",
    "REITS and Finance",
    "Commercial",
    "Residential",
    "Other Real Estate",
    "Construction",
}


_LEGAL_FORMS = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|llc|lp|l p|ltd|plc)\b")


# Words in a fund's name that a real-estate manager's fund wouldn't carry (brand matches only).
_NOT_REAL_ESTATE = re.compile(
    r"\b(agribusiness|rbic|sbic|venture|biotech|crypto|digital assets|growth equity)\b", re.I
)


def _lite(name: str) -> str:
    """Lowercase, punctuation removed, only legal forms stripped ('Redwood Trust Inc' -> 'redwood trust')."""
    s = re.sub(r"[^a-z0-9 ]+", " ", name.lower())
    return " ".join(_LEGAL_FORMS.sub(" ", s).split())


def issuer_matches(firm: str, issuer: str) -> bool:
    f, i = normalize_name(firm), normalize_name(issuer)
    if not f or not (i == f or i.startswith(f + " ")):
        return False
    if len(f.split()) == 1:
        # One distinctive word ("redwood") is too ambiguous on its own: require the firm's name
        # as written, minus legal forms ("redwood trust"), so "Redwood Lakemore Road LLC" fails.
        fl, il = _lite(firm), _lite(issuer)
        return il == fl or il.startswith(fl + " ")
    return True


def brand(firm: str) -> str | None:
    """'Starwood Capital Group' -> 'starwood'. None if too generic to search safely."""
    words = normalize_name(firm).split()
    while words and words[-1] in _BRAND_DROP:
        words.pop()
    b = " ".join(words)
    if not words or b == normalize_name(firm):
        return None  # nothing to strip: the full-name search already covered it
    if len(words) == 1 and len(words[0]) < 7:
        return None  # e.g. "origin": would match unrelated funds
    if words[0] in GENERIC_WORDS:
        return None  # e.g. "healthcare" or "american strategic": matches strangers
    return b


def _num(text: str | None) -> int | None:
    try:
        return int(float(text)) if text not in (None, "") else None
    except ValueError:
        return None  # e.g. "Indefinite"


def parse_form_d(xml_text: str) -> dict:
    root = ET.fromstring(xml_text)
    vals: dict[str, str] = {}
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag not in vals and el.text and el.text.strip():
            vals[tag] = el.text.strip()
    return {
        "entity": vals.get("entityName", ""),
        "form": vals.get("submissionType", "D"),
        "offering": _num(vals.get("totalOfferingAmount")),
        "sold": _num(vals.get("totalAmountSold")),
        "previous_accession": vals.get("previousAccessionNumber"),
        "industry": vals.get("industryGroupType"),
        "fund_type": vals.get("investmentFundType"),
    }


def doc_url(cik: str, accession: str, rendered: bool = False) -> str:
    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    return f"{folder}/xslFormDX01/primary_doc.xml" if rendered else f"{folder}/primary_doc.xml"


def _search(http: HttpClient, phrase: str, today: date, days: int = WINDOW_DAYS) -> list[dict]:
    r = http.get(
        EFTS,
        source="edgar",
        ttl_hours=24,
        params={
            "q": f'"{phrase}"',
            "forms": "D",
            "dateRange": "custom",
            "startdt": (today - timedelta(days=days)).isoformat(),
            "enddt": today.isoformat(),
        },
    )
    return r.json().get("hits", {}).get("hits", []) if r.ok else []


def find_filings(
    http: HttpClient, firm: str, today: date, days: int = WINDOW_DAYS
) -> list[tuple[str, str, str, str, bool]]:
    """[(issuer cik, accession, form, file date, matched_by_brand)] whose issuer starts with the
    firm's name, or failing that its brand (then the caller also checks the industry)."""
    for phrase, by_brand in ((search_name(firm), False), (brand(firm), True)):
        if not phrase:
            continue
        out = []
        for hit in _search(http, phrase, today, days):
            src = hit["_source"]
            for display, cik in zip(
                src.get("display_names", []), src.get("ciks", []), strict=False
            ):
                issuer = display.split("  (CIK")[0]
                ok = issuer_matches(phrase if by_brand else firm, issuer)
                if ok:
                    out.append(
                        (
                            cik,
                            hit["_id"].split(":")[0],
                            src.get("form", "D"),
                            src.get("file_date", ""),
                            by_brand,
                        )
                    )
                    break
        if out:
            return out
    return []


_STREET_WORDS = {"n", "s", "e", "w", "north", "south", "east", "west", "ne", "nw", "se", "sw", "street",
                 "st", "avenue", "ave", "road", "rd", "drive", "dr", "boulevard", "blvd", "lane", "ln",
                 "way", "place", "pl", "court", "ct", "suite", "ste", "floor", "fl", "parkway", "pkwy",
                 "circle", "cir", "plaza", "square", "sq", "highway", "hwy", "terrace"}  # fmt: skip


def street_parts(street: str) -> tuple[str, str]:
    """'111 East Sego Lily Drive' -> ('111', 'sego lily'): the building number and the street's
    own name, so '111 E. Sego Lily Dr.' matches too."""
    words = re.findall(r"[a-z0-9]+", (street or "").lower())
    number = words[0] if words and words[0].isdigit() else ""
    core = [w for w in words[1 if number else 0 :] if w not in _STREET_WORDS and not w.isdigit()]
    return number, " ".join(core)


def _street_zip(xml_text: str) -> tuple[str, str]:
    root = ET.fromstring(xml_text)

    def first(tag: str) -> str:
        el = next((e for e in root.iter() if e.tag.split("}")[-1] == tag), None)
        return (el.text or "").strip() if el is not None else ""

    return first("street1"), first("zipCode")[:5], first("street2")


def _suite(text: str) -> str:
    """'SUITE 400' / 'Ste. 400' / '#400' -> '400'; '' when none is given."""
    m = re.search(r"(?:suite|ste\.?|#|unit|floor|fl\.?)\s*([a-z0-9-]+)", text or "", re.I)
    return m.group(1).lower() if m else ""


def filings_at_address(
    http: HttpClient, street_zip: tuple[str, str], today: date, days: int = WINDOW_DAYS
) -> list[tuple[str, str, str, str, bool]]:
    """Form Ds filed from the firm's own office (its funds), confirmed on each filing: the same
    building number and street name, the same 5-digit ZIP, and the same suite when both give one
    (another tenant of the building is another firm). Same shape as find_filings."""
    street, zipc, suite = (*street_zip, "")[:3]
    number, core = street_parts(street)
    if not number or not core or not zipc:
        return []
    out = []
    hits = sorted(
        _search(http, core, today, days),
        key=lambda h: h["_source"].get("file_date", ""),
        reverse=True,
    )
    # each candidate costs a document fetch to confirm the address: newest first, and a lookup stops
    # at its cap (a busy street gets hundreds of hits)
    for hit in hits[: form_d_max_filings()]:
        src = hit["_source"]
        cik = (src.get("ciks") or [""])[0]
        accession = hit["_id"].split(":")[0]
        r = http.get(doc_url(cik, accession), source="edgar", ttl_hours=None)
        if not r.ok:
            continue
        try:
            s, z, s2 = _street_zip(r.text)
        except ET.ParseError:
            continue
        same_suite = not (_suite(suite) and _suite(s2)) or _suite(suite) == _suite(s2)
        if street_parts(s) == (number, core) and z == zipc[:5] and same_suite:
            out.append((cik, accession, src.get("form", "D"), src.get("file_date", ""), False))
    return out


_RE_NAME = re.compile(
    r"\b(real estate|realty|reit|propert(?:y|ies)|apartments?|multifamily|residential|industrial|"
    r"logistics|storage|housing|land|office|retail|hospitality|homes?|communities|net lease|"
    r"senior living|student|medical office|life science|opportunity zone)\b",
    re.I,
)


def _money(n: int | None) -> str:
    if n is None:
        return "undisclosed"
    return f"${n / 1e9:.2f}B" if n >= 1e9 else f"${n / 1e6:.1f}M" if n >= 1e6 else f"${n:,}"


def _target(offering: int | None) -> str:
    """Plain words a reader can't misread: '$3.00B target' or 'target undisclosed'."""
    return "target undisclosed" if offering is None else f"{_money(offering)} target"


def form_d_max_filings() -> int:
    """All filings in the window by default; the lookup worker sets a cap."""
    try:
        return max(1, int(os.environ.get("TRIPWIRE_FORM_D_MAX_FILINGS", "100000")))
    except ValueError:
        return 100000


def company_events(
    http: HttpClient, c: Company, today: date, days: int = WINDOW_DAYS
) -> list[Event]:
    events = []
    filings = find_filings(http, c.name, today, days)
    by_address: set[str] = set()
    if c.street_zip:
        have = {f[1] for f in filings}
        extra = [f for f in filings_at_address(http, c.street_zip, today, days) if f[1] not in have]
        by_address = {f[1] for f in extra}
        filings += extra
    # newest first; a lookup reads only the newest few (TRIPWIRE_FORM_D_MAX_FILINGS), since at one
    # SEC request a second a big sponsor's dozens of fund filings would outlast the lookup
    filings = sorted(filings, key=lambda f: f[3] or "", reverse=True)[: form_d_max_filings()]
    for cik, accession, form, filed, by_brand in filings:
        r = http.get(doc_url(cik, accession), source="edgar", ttl_hours=None)
        if not r.ok:
            continue
        d = parse_form_d(r.text)
        single_word = len(normalize_name(c.name).split()) == 1
        if (by_brand or single_word or accession in by_address) and d[
            "industry"
        ] not in REAL_ESTATE_INDUSTRIES:
            continue  # loose matches must at least be a fund / real-estate issuer
        if d["industry"] == "Pooled Investment Fund" and not _RE_NAME.search(d["entity"]):
            continue  # a pooled fund counts only if its name says real estate (not a credit sleeve)
        if by_brand and d["fund_type"] in ("Venture Capital Fund", "Hedge Fund"):
            continue  # real-estate managers don't raise these; a brand collision ("Granite Creek")
        if by_brand and _NOT_REAL_ESTATE.search(d["entity"]):
            continue  # "Granite Creek RBIC Agribusiness" is not Granite REIT's fund
        if re.search(r"\ba series of\b", d["entity"], re.I):
            continue  # series-LLC SPVs on crowdfunding platforms, not the firm's own funds
        amendment = form.upper().endswith("/A")
        label, headline = "fund_raise", ""
        single = single_asset_reason(d["entity"])
        if single:  # one property: a deal, never "a new fund" (counts half; see event_weight)
            if d["sold"]:
                headline = (
                    f"{d['entity']} has raised {_money(d['sold'])} for a single-property offering"
                )
            else:
                headline = (
                    f"{d['entity']} opened a single-property offering ({_target(d['offering'])})"
                )
        elif not amendment and not d["sold"]:
            headline = f"{d['entity']} launched a new fund ({_target(d['offering'])})"
        elif not amendment:
            headline = (
                f"{d['entity']} has raised {_money(d['sold'])} for a new fund so far "
                f"({_target(d['offering'])})"
            )
        else:
            prev_sold = None
            if d["previous_accession"]:
                p = http.get(doc_url(cik, d["previous_accession"]), source="edgar", ttl_hours=None)
                prev_sold = parse_form_d(p.text)["sold"] if p.ok else None
            if d["sold"] is not None and prev_sold is not None and d["sold"] > prev_sold:
                headline = (
                    f"{d['entity']} raised another {_money(d['sold'] - prev_sold)} for its fund "
                    f"({_money(d['sold'])} raised so far; {_target(d['offering'])})"
                )
            else:
                label = "other"
                headline = f"{d['entity']} updated its fund filing (no new capital reported)"
        events.append(
            Event(
                company_key=c.key,
                source="form_d",
                item_kind="form_d_single_asset"
                if single
                else "form_d_amendment"
                if amendment
                else "form_d",
                headline=headline,
                source_url=doc_url(cik, accession, rendered=True),
                event_date=filed,
                label=label,
                classifier="rule",
                detail=json.dumps(
                    {k: d[k] for k in ("entity", "offering", "sold", "industry", "fund_type")}
                ),
            )
        )
    return events
