"""Buyers at the top firms via Apollo. Names, titles and LinkedIn only: no emails, no phones.

1. People API Search (0 credits): people at the firm's domain with any title from the firm's
   buyer rules (see hooks.py). Apollo returns a first name, an obfuscated last name, a title,
   and the current company name. Each person is ranked by the first rule their title fits.
2. People Match by Apollo id (1 credit, reveal flags off): full name, LinkedIn, employment history.
3. Verify: the person's *current* employer must be this firm, and for a new-leader rule they
   must have started in the role around the announcement (not the predecessor). Mismatches are
   dropped and logged.

Every response is cached for 90 days. Match calls count against caps.apollo_people_calls.
Results (real people) live only in the local database and gitignored exports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from pydantic import SecretStr

from tripwire.config import normalize_name
from tripwire.geo import NON_US, find_place
from tripwire.hooks import Rule, rule_for_title
from tripwire.http import HttpClient
from tripwire.models import Company
from tripwire.spend import SpendGuard

API = "https://api.apollo.io/api/v1"
CACHE_HOURS = 24 * 90
MAX_BUYERS_PER_FIRM = 2


@dataclass
class Candidate:
    apollo_id: str
    first_name: str
    title: str
    org_name: str
    rule_index: int
    title_index: int
    rule: Rule


@dataclass
class Buyer:
    apollo_id: str
    name: str
    title: str
    linkedin_url: str | None
    current_company: str
    verified: bool
    note: str
    rule: str = ""
    role_start: str = ""  # start date of the person's current role at the firm, if Apollo has it


def firm_domains(firm: Company) -> list[str]:
    return [d.lower() for d in (firm.domain, *getattr(firm, "alt_domains", ())) if d]


def same_company(firm: Company, org_name: str | None, org_domain: str | None = None) -> bool:
    domains = firm_domains(firm)
    if org_domain and org_domain.lower().removeprefix("www.") in domains:
        return True
    if not org_name:
        return False
    a, b = normalize_name(firm.name), normalize_name(org_name)
    if a and b and (a == b or a.startswith(b + " ") or b.startswith(a + " ")):
        return True
    # A brand that is the firm's domain name: "AMH" at amh.com, "UDR" at udr.com.
    return b.replace(" ", "") in {d.split(".")[0] for d in domains}


_ROLE_WORDS = re.compile(
    r"\b(head|chief|officer|director|president|vp|partner|principal|md|evp|svp|treasurer|"
    r"founder|manager|cfo|coo|cio|cto|ceo)\b",
    re.I,
)
_NEUTRAL = re.compile(r"^(americas|us|u\.s\.|usa|north america|national|global|corporate)$", re.I)


def title_scope(title: str) -> str:
    """'non_us' (Head of UK Acquisitions), 'unit' (CIO, LaSalle Securities) or 'firm'."""
    if find_place(title)[0] == NON_US:
        return "non_us"
    for part in re.split(r"\s*[,\u2013]\s*|\s+-\s+", title):
        part = part.strip()
        if part and not _ROLE_WORDS.search(part) and not _NEUTRAL.match(part):
            return "unit"
    return "firm"


def _headers(key: SecretStr) -> dict:
    return {
        "x-api-key": key.get_secret_value(),
        "Cache-Control": "no-cache",
        "Content-Type": "application/json",
    }


def search(http: HttpClient, key: SecretStr, firm: Company, rules: list[Rule]) -> list[Candidate]:
    """Free search; keeps people whose current company is this firm and whose title fits a rule,
    best rule first."""
    titles = list(dict.fromkeys(t for r in rules for t in r.titles))
    body = {
        "q_organization_domains_list": firm_domains(firm),
        "person_titles": titles,
        "include_similar_titles": True,
        "per_page": 50,
        "page": 1,
    }
    r = http.post(
        f"{API}/mixed_people/api_search",
        source="apollo",
        json_body=body,
        headers=_headers(key),
        ttl_hours=CACHE_HOURS,
    )
    if not r.ok:
        raise RuntimeError(f"Apollo search failed: HTTP {r.status}")
    out = []
    for p in r.json().get("people", []):
        org = (p.get("organization") or {}).get("name")
        title = p.get("title") or ""
        hit = rule_for_title(title, rules)
        if hit is None or not same_company(firm, org) or title_scope(title) == "non_us":
            continue
        i, rule, j = hit
        if rule.name == "big_deal" and title_scope(title) == "unit":
            continue  # a big deal needs a firm-wide head, not "VP - Retail Asset Management"
        out.append(Candidate(p["id"], p.get("first_name") or "", title, org or "", i, j, rule))
    # A firm-wide title beats one scoped to a business unit ("CIO, LaSalle Securities").
    return sorted(out, key=lambda c: (c.rule_index, title_scope(c.title) == "unit", c.title_index))


def match(http: HttpClient, key: SecretStr, spend: SpendGuard, apollo_id: str) -> dict:
    """1 credit (0 if Apollo finds nothing). Emails and phones are never requested."""
    cache_key = http.cache_key(
        "POST",
        f"{API}/people/match",
        None,
        {"id": apollo_id, "reveal_personal_emails": False, "reveal_phone_number": False},
    )
    cached = http._cache_path("apollo", cache_key).exists()
    if not cached:
        spend.check_apollo_people()
    r = http.post(
        f"{API}/people/match",
        source="apollo",
        headers=_headers(key),
        ttl_hours=CACHE_HOURS,
        json_body={"id": apollo_id, "reveal_personal_emails": False, "reveal_phone_number": False},
    )
    if not cached:
        spend.record_apollo_people()
    if not r.ok:
        raise RuntimeError(f"Apollo match failed: HTTP {r.status}")
    return r.json().get("person") or {}


def _current_roles(person: dict) -> list[dict]:
    return [e for e in person.get("employment_history") or [] if e.get("current")]


def verify(firm: Company, person: dict) -> tuple[bool, str, str]:
    """(verified, current company, note). Current employer comes from employment_history."""
    current = _current_roles(person)
    org = person.get("organization") or {}
    org_domain = (org.get("website_url") or "").split("//")[-1].split("/")[0] or None
    names = [e.get("organization_name") for e in current] or [org.get("name")]
    for n in names:
        if same_company(firm, n, org_domain):
            return True, n or "", "current employer matches"
    return (
        False,
        ", ".join(x for x in names if x) or "unknown",
        "current employer does not match the firm",
    )


def role_start(firm: Company, person: dict) -> str:
    """Start date (YYYY-MM-DD) of the person's current role at this firm, '' if unknown."""
    for e in _current_roles(person):
        if same_company(firm, e.get("organization_name")) and e.get("start_date"):
            return str(e["start_date"])[:10]
    return ""


# An appointment is announced up to a few months before or after the start date.
LEADER_START_SLACK = timedelta(days=120)


def is_new_in_role(start: str, announced: str) -> tuple[bool, str]:
    """For a new-leader rule: did this person start around the announcement? Unknown start -> keep."""
    if not start:
        return True, "start date not on file; title matches the announced role"
    s, a = date.fromisoformat(start[:10]), date.fromisoformat(announced[:10])
    if s < a - LEADER_START_SLACK:
        return (
            False,
            f"in the role since {start}, long before the {announced} announcement (likely not the new leader)",
        )
    return True, f"started {start}, announced {announced}"


def find_buyers(
    http: HttpClient,
    key: SecretStr,
    spend: SpendGuard,
    firm: Company,
    rules: list[Rule],
    max_buyers: int,
    allow_fallback: bool = True,
) -> tuple[list[Buyer], list[Buyer]]:
    """(verified buyers, dropped mismatches), at most `max_buyers` verified.

    Fallback titles (CFO / COO) are used only if no person fits any signal-driven rule
    (`allow_fallback=False` when one was already found, e.g. from an announcement)."""
    if max_buyers <= 0:
        return [], []
    alts = tuple(getattr(firm, "alt_domains", ()))
    firm.alt_domains = ()
    cands = search(http, key, firm, rules)
    if not cands and alts:
        # Nobody at the main domain: try the firm's other domains (AMH lives at amh.com).
        firm.alt_domains = alts
        cands = search(http, key, firm, rules)
    if not allow_fallback or any(c.rule.name != "fallback" for c in cands):
        cands = [c for c in cands if c.rule.name != "fallback"]
    kept, dropped = [], []
    for cand in cands:
        if len(kept) >= max_buyers:
            break
        person = match(http, key, spend, cand.apollo_id)
        if not person:
            continue
        ok, current, note = verify(firm, person)
        start = role_start(firm, person)
        if ok and cand.rule.name.startswith("new_leader:") and cand.rule.signal:
            ok, note = is_new_in_role(start, cand.rule.signal.date)
        b = Buyer(
            cand.apollo_id,
            person.get("name") or cand.first_name,
            person.get("title") or cand.title,
            person.get("linkedin_url"),
            current,
            ok,
            note,
            cand.rule.name,
            start,
        )
        (kept if ok else dropped).append(b)
    return kept, dropped
