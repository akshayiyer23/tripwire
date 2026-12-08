"""Claude Haiku labels filings and headlines: acquisition / fund close / new leader / other.

Guardrails (the model can't add facts the source doesn't contain):
  * a new-leader role title must appear word-for-word in the source text
  * every number in a generated one-line summary must appear in the source text
  * headlines are copied from the source, never generated
  * people's names are never requested or stored, only the role
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from tripwire.html_text import norm
from tripwire.leaders import is_reappointment
from tripwire.llm.client import LLM

Label = Literal["acquisition", "disposition", "fund_close", "fund_raise", "new_leader", "other"]

FILING_SYSTEM = """You label one SEC 8-K filing (or the press release attached to it) by a real
estate company. Answer for THE COMPANY NAMED, from the text only.

doc_type: "item_text" (the 8-K item itself), "press_release" (an announcement), "earnings_release"
(quarterly/annual results), "financial_statements" (pro forma, audited or unaudited statements),
"presentation" (slides, fact sheet), "transcript", or "other".

label (judge the main subject of the document):
- "acquisition": THE COMPANY is the buyer: it completed or agreed to buy property, a portfolio, a
  loan book, or a company. If the company is being acquired or merging into another, use "other".
- "disposition": the company sold assets (not a buying signal)
- "fund_close": the company closed or raised capital for an investment fund or vehicle it manages
  for outside investors. The company's own debt or stock offerings, note pricings, credit
  facilities and loans it arranges for clients are NOT fund closes: use "other".
- "new_leader": the company appointed or promoted someone into an executive role
- "other": anything else (earnings, dividends, debt, votes, departures without a successor, ...)

leader_title: for "new_leader", the role exactly as written in the text (e.g. "Chief Investment
Officer"); otherwise null. Never include the person's name anywhere in your answer.
summary: one plain sentence of at most 20 words describing the event, using only facts in the text,
without any person's name."""

HEADLINE_SYSTEM = """You label news headlines about a real estate investment company.
For each numbered headline decide:
- about_company: true only if the headline is about THIS company (not a different company with a
  similar name, and not just a passing mention)
- label: "acquisition" (the company buys property/portfolio/company), "fund_close" (closes or raises
  a fund), "new_leader" (hires/promotes an executive), "disposition" (sells assets), or "other"
- leader_title: for new_leader, the role as written in the headline, else null. Never return names."""


DocType = Literal[
    "item_text",
    "press_release",
    "earnings_release",
    "financial_statements",
    "presentation",
    "transcript",
    "other",
]


class FilingLabel(BaseModel):
    doc_type: DocType = "other"
    label: Label
    leader_title: str | None = None
    summary: str = Field(default="", max_length=240)


class HeadlineLabel(BaseModel):
    index: int
    about_company: bool
    label: Label
    leader_title: str | None = None


class HeadlineLabels(BaseModel):
    items: list[HeadlineLabel]


_NUM = re.compile(r"\d[\d,.]*")


def numbers_supported(summary: str, source: str) -> bool:
    src = source.replace(",", "")
    return all(n.replace(",", "").rstrip(".") in src for n in _NUM.findall(summary))


def title_supported(title: str | None, source: str) -> bool:
    return bool(title) and norm(title) in norm(source)


def classify_filing(llm: LLM, company: str, kind: str, text: str) -> FilingLabel:
    out = llm.parse(
        bucket="events_haiku",
        system=FILING_SYSTEM,
        user=f"Company: {company}\nFiling section: {kind}\n\n<text>\n{text[:6000]}\n</text>",
        output_model=FilingLabel,
        max_tokens=1500,
    )
    if out.doc_type not in ("item_text", "press_release"):
        out.label = "other"  # results, statements and slides summarize; they don't announce
    if out.label == "new_leader" and not title_supported(out.leader_title, text):
        out = FilingLabel(label="other", summary=out.summary)  # title not in source: don't trust it
    if out.label == "new_leader" and is_reappointment(
        f"{out.summary or ''} {text}", out.leader_title
    ):
        out = FilingLabel(label="other", summary=out.summary)  # the same person back: not new
    if out.summary and not numbers_supported(out.summary, text):
        out.summary = ""  # a number the filing doesn't contain: drop the summary, keep the label
    return out


def classify_headlines(llm: LLM, company: str, headlines: list[str]) -> list[HeadlineLabel]:
    if not headlines:
        return []
    numbered = "\n".join(f"{i}. {h}" for i, h in enumerate(headlines))
    out = llm.parse(
        bucket="events_haiku",
        system=HEADLINE_SYSTEM,
        user=f"Company: {company}\n\nHeadlines:\n{numbered}",
        output_model=HeadlineLabels,
        max_tokens=2500,
    )
    kept = []
    for item in out.items:
        if not 0 <= item.index < len(headlines):
            continue
        if item.label == "new_leader" and not title_supported(
            item.leader_title, headlines[item.index]
        ):
            item.label, item.leader_title = "other", None
        if item.label == "new_leader" and is_reappointment(headlines[item.index]):
            item.label, item.leader_title = "other", None
        kept.append(item)
    return kept
