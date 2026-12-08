"""Research before writing: 1 to 6 short facts per firm from its own sources, each with a quote.

Sources (cached; nothing new is bought):
  * the deal / fund news page or 8-K exhibit behind each event signal (robots.txt respected)
  * the Form D headline (offering amounts were already parsed from the filing)
  * the job post: title and location from the board
  * the business section of the latest 10-K (public firms): what they own and where

Haiku picks the facts; code keeps a fact only if its quote is word for word on the page and
every number and name in the fact is on that page. Each event's place (US / non-US) is also read
from its page, since a headline often doesn't say. Leader filings are not sent at all (they name
people); a new leader becomes the template fact "announced a new <role> on <date>".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from tripwire.geo import UNKNOWN, find_place
from tripwire.hooks import DEAL, HIRING, LEADER, Sig, leader_role
from tripwire.html_text import html_to_text, norm
from tripwire.http import HttpClient, OfflineCacheMiss
from tripwire.llm.client import LLM
from tripwire.llm.copy import facts_supported
from tripwire.robots import Robots
from tripwire.sources.edgar_10k import PREFIX_BYTES, latest_10k_url

DOC_CHARS = 3500

SYSTEM = """You help a sales rep research one company before writing to it. From the documents,
pull up to 6 short facts about THIS company that a rep could mention: what it owns (asset types),
where in the US, deal or fund size, which team is hiring, when something happened.
Rules:
- Each fact is one plain sentence of at most 25 words that starts with the company's name.
- Use only what the document says. Copy the supporting words exactly into "quote" (at most 30
  words, verbatim, from that one document).
- Never include a person's name. Skip facts about other companies, earnings, dividends or stock.
- Prefer concrete details: numbers, cities, states, markets, asset types, dates."""


class Fact(BaseModel):
    doc: str = Field(description="id of the document the fact comes from, e.g. d1")
    kind: Literal["owns", "where", "size", "team", "timing", "other"]
    fact: str
    quote: str


class Facts(BaseModel):
    facts: list[Fact]


@dataclass
class Doc:
    id: str
    signal_id: str  # '' for the 10-K
    url: str
    date: str
    text: str


@dataclass
class VerifiedFact:
    signal_id: str
    kind: str
    fact: str
    quote: str
    url: str
    date: str


def _around(text: str, headline: str, n: int = DOC_CHARS) -> str:
    """The part of a page that starts at the headline (skips menus), else the start."""
    words = headline.split()[:6]
    m = re.search(r"\s+".join(map(re.escape, words)), text, re.I) if words else None
    return text[m.start() : m.start() + n] if m else text[:n]


def _page(http: HttpClient, url: str, headline: str, n: int = DOC_CHARS) -> str:
    try:
        r = http.get(url, source="edgar" if "sec.gov" in url else "pages", ttl_hours=None)
    except OfflineCacheMiss:
        return ""
    return _around(html_to_text(r.text, url)[0], headline, n) if r.ok else ""


def business_section(text: str) -> str:
    """'Item 1. Business' of a 10-K: the last heading match skips the table of contents."""
    hits = list(re.finditer(r"item\s*1\.?\s*business", text, re.I))
    if not hits:
        return ""
    start = hits[1].end() if len(hits) > 1 else hits[0].end()
    return " ".join(text[start : start + DOC_CHARS * 2].split())[:DOC_CHARS]


def collect_docs(
    http: HttpClient, robots: Robots, cik: str | None, signals: list[Sig]
) -> list[Doc]:
    docs: list[Doc] = []

    def add(sig_id: str, url: str, d: str, text: str) -> None:
        if text.strip():
            docs.append(Doc(f"d{len(docs) + 1}", sig_id, url, d, text.strip()))

    for s in signals:
        if s.type == LEADER:
            continue  # filings name people; the template fact covers it
        body = ""
        if s.type == HIRING:
            where = f" ({s.location})" if s.location else ""
            head = f"Job post at the company: {s.text}{where}."
            if not s.location and robots.allowed(s.url):
                # iCIMS shows the job (and "US-TX-Houston" style locations) only in its iframe view.
                url = s.url + ("?in_iframe=1" if "icims.com" in s.url and "?" not in s.url else "")
                body = _page(http, url, s.text, 1500)
            add(s.id, s.url, s.date, "\n".join(x for x in (head, body) if x))
            continue
        if s.source in ("newsroom", "edgar_8k", "prnewswire") and robots.allowed(s.url):
            body = _page(http, s.url, s.text)
        add(s.id, s.url, s.date, "\n".join(x for x in (s.text, s.detail or "", body) if x))
    if cik:
        url = latest_10k_url(http, cik)
        if url:
            try:
                r = http.get_prefix(url, source="edgar", max_bytes=PREFIX_BYTES)
                if r.ok:
                    add("", url, "", business_section(html_to_text(r.text, url)[0]))
            except OfflineCacheMiss:
                pass
    return docs


def verify_fact(f: Fact, doc: Doc, company: str) -> bool:
    if not f.quote.strip() or norm(f.quote) not in norm(doc.text):
        return False
    ok, _ = facts_supported(f.fact, doc.text, company)  # every number and name is on the page
    return ok


def leader_fact(company: str, s: Sig) -> VerifiedFact | None:
    role = leader_role(s.text)
    if not role:
        return None
    d = date.fromisoformat(s.date[:10])
    text = f"{company} announced a new {role} on {d:%B} {d.day}, {d.year}."
    return VerifiedFact(s.id, "timing", text, s.text, s.url, s.date)


def doc_places(docs: list[Doc]) -> list[VerifiedFact]:
    """Where each event happened, read from its page (the headline alone often doesn't say)."""
    out = []
    for d in docs:
        if not d.signal_id:
            continue
        geo, place = find_place(d.text[:2000])
        if geo != UNKNOWN:
            out.append(VerifiedFact(d.signal_id, "geo", geo, place, d.url, d.date))
    return out


def research_firm(
    llm: LLM, http: HttpClient, robots: Robots, company: str, cik: str | None, signals: list[Sig]
) -> tuple[list[VerifiedFact], int]:
    """(verified facts, number of facts the check dropped)."""
    out = [f for s in signals if s.type == LEADER and (f := leader_fact(company, s))]
    docs = collect_docs(http, robots, cik, [s for s in signals if s.type in (DEAL, HIRING)])
    out += doc_places(docs)
    if not docs:
        return out, 0
    listing = "\n\n".join(f'<doc id="{d.id}">\n{d.text}\n</doc>' for d in docs)
    res = llm.parse(
        bucket="research_haiku",
        system=SYSTEM,
        output_model=Facts,
        max_tokens=4000,
        user=f"Company: {company}\n\n{listing}",
    )
    by_id = {d.id: d for d in docs}
    dropped = 0
    for f in res.facts[:6]:
        doc = by_id.get(f.doc)
        if doc is None or not verify_fact(f, doc, company):
            dropped += 1
            continue
        out.append(
            VerifiedFact(doc.signal_id, f.kind, f.fact.strip(), f.quote.strip(), doc.url, doc.date)
        )
    return out, dropped
