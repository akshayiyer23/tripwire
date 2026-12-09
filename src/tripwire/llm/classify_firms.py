"""Claude Haiku says what kind of firm a discovered candidate (or a looked-up company) is.

Used by `tripwire discover` and `tripwire lookup`. Only company-level facts go in (fund and issuer
names, filing industry, SIC code, state, offering size, the firm's own homepage title); people's
names never do, and the answer may not contain any.
Guardrails:
  * a sponsor name the model suggests is kept only if its distinctive words appear in the input
  * the confidence is the model's own; the caller decides what is accepted, reviewed or rejected
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from tripwire.llm.client import LLM

FirmType = Literal[
    "reit",
    "re_private_equity",
    "re_investment_manager",
    "cre_lender",
    "cre_broker",
    "title_or_insurance",
    "non_cre",
    "unclear",
]

SYSTEM = """You classify companies for a list of US commercial real estate INVESTORS: firms that
own, operate or invest in property, or manage real estate funds for investors.

For each numbered company, from the facts given only:
firm_type:
- "reit": a real estate investment trust (listed or non-traded) that owns property
- "re_private_equity": a private firm or fund sponsor that buys, develops or operates property
  with its own or investors' capital (syndicators, developers that own, opportunity funds)
- "re_investment_manager": an asset or fund manager running real estate funds or REITs for clients
- "cre_lender": ONLY makes or arranges real estate loans and never owns property (mortgage
  lenders, mortgage REITs that only hold loans, loan servicers)
- "cre_broker": brokers, leasing agents, appraisers, property-sale advisors working for others
- "title_or_insurance": title companies, insurers, escrow
- "non_cre": not real estate at all (software, consumer, health care operators, banks, ...)
- "unclear": the facts don't say enough
us_hq: true if the SPONSOR firm is headquartered in the United States, false if it is clearly
headquartered abroad, null if unknown. Judge the firm, not the fund vehicle: a US manager's
Luxembourg or Cayman feeder, or a fund investing in Europe, is still a US firm.
A firm is a real estate investor only if real estate is its MAIN strategy. A multi-strategy
manager whose real estate is one sleeve among credit, infrastructure or private equity, a venture
firm, and a platform that feeds investors into other managers' funds are "unclear" at best.
confidence: 0 to 1, how sure you are of firm_type from these facts alone. Use under 0.7 when the
only clue is a fund name.
reason: at most 15 plain words saying why, with no person's name.
sponsor_name: for a fund or vehicle, the firm that runs it, only if its name is in the facts
(e.g. "Acme Value-Add Fund III, LP" -> "Acme"); else null. Never a person's name."""


class FirmLabel(BaseModel):
    index: int
    firm_type: FirmType
    us_hq: bool | None = None
    confidence: float = Field(ge=0, le=1)
    reason: str
    sponsor_name: str | None = None


class FirmLabels(BaseModel):
    items: list[FirmLabel]


_WORD = re.compile(r"[a-z0-9]+")


def supported(name: str | None, facts: str) -> bool:
    """Every distinctive word of the suggested name appears in the facts."""
    if not name:
        return False
    have = set(_WORD.findall(facts.lower()))
    words = [w for w in _WORD.findall(name.lower()) if len(w) > 2]
    return bool(words) and all(w in have for w in words)


def classify(llm: LLM, facts: list[str], bucket: str = "discovery_haiku") -> list[FirmLabel | None]:
    """One label per facts block (None if the model skipped it). Batched, cached by prompt."""
    if not facts:
        return []
    numbered = "\n\n".join(f"{i}. {f}" for i, f in enumerate(facts))
    out = llm.parse(
        bucket=bucket,
        system=SYSTEM,
        user=numbered,
        output_model=FirmLabels,
        max_tokens=160 * len(facts) + 200,
    )
    by_index: dict[int, FirmLabel] = {}
    for item in out.items:
        if 0 <= item.index < len(facts):
            if not supported(item.sponsor_name, facts[item.index]):
                item.sponsor_name = None
            by_index[item.index] = item
    return [by_index.get(i) for i in range(len(facts))]
