"""ICP config files (config/*.yaml) loaded into typed, validated objects."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from tripwire.settings import CONFIG_DIR, ROOT

COMPANY_TYPES = ("reit", "re_private_equity", "cre_lender", "re_investment_manager")


class Seller(BaseModel):
    pitch: str


class Exclusion(BaseModel):
    name: str | None = None
    ticker: str | None = None


class Universe(BaseModel):
    edgar_sic_codes: list[int] = Field(default_factory=lambda: [6798])
    edgar_require_ticker: bool = True
    seed_csvs: list[str] = Field(default_factory=list)
    exclude: list[Exclusion] = Field(default_factory=list)


class EmployeeRange(BaseModel):
    min: int = 100
    max: int = 5000


class Fit(BaseModel):
    company_types: list[str] = Field(default_factory=lambda: list(COMPANY_TYPES))
    employees: EmployeeRange = Field(default_factory=EmployeeRange)
    min_fit: float = 0.5
    # Business focus read from the 10-K that makes a company a poor fit, e.g. residential_mortgage.
    exclude_business_focus: list[str] = Field(default_factory=list)
    # Per-company manual calls: {"DX": "poor", "Redwood Trust": "good"} (ticker or name).
    overrides: dict[str, Literal["poor", "good"]] = Field(default_factory=dict)


class HiringSignal(BaseModel):
    lookback_days: int = 60
    keywords: list[str] = Field(default_factory=list)
    # A title containing any of these never counts, e.g. "Data Center Construction" is not a data role.
    exclude_phrases: list[str] = Field(
        default_factory=lambda: ["data center", "data entry", "talent pool", "talent community"]
    )


class EventsSignal(BaseModel):
    lookback_days: int = 90


class LeaderSignal(BaseModel):
    lookback_days: int = 180
    titles: list[str] = Field(default_factory=list)


class Signals(BaseModel):
    hiring: HiringSignal = Field(default_factory=HiringSignal)
    events: EventsSignal = Field(default_factory=EventsSignal)
    new_leader: LeaderSignal = Field(default_factory=LeaderSignal)


class Output(BaseModel):
    attention_budget: int = 5
    export_top_n: int = 25
    pilot_size: int = 5


class Sources(BaseModel):
    form_d: bool = True
    newsroom_private: bool = True  # read private firms' news pages (Haiku, ~$0.0005/page)
    newsroom_public: bool = False  # public firms' press releases already come from 8-Ks
    wire_rss: bool = True  # PR Newswire real-estate feeds
    apollo_jobs_fallback: bool = False


class BuyerRules(BaseModel):
    """Which titles to look for, depending on the signal behind the account. Each rule is tried
    in the order of the firm's signals (strongest hook first); `fallback` only when no title from
    any matching rule exists at the firm. The new_leader rule looks for the announced role itself."""

    deal_fund: list[str] = Field(
        default_factory=lambda: [
            "Chief Investment Officer",
            "Head of Acquisitions",
            "Head of Investments",
        ]
    )
    analyst_hiring: list[str] = Field(
        default_factory=lambda: [
            "Head of Acquisitions",
            "Head of Asset Management",
            "Executive Vice President Asset Management",
        ]
    )
    ops_data_hiring: list[str] = Field(
        default_factory=lambda: [
            "Chief Data Officer",
            "Chief Technology Officer",
            "Head of Data",
            "Head of Technology",
            "Chief Operating Officer",
        ]
    )
    fallback: list[str] = Field(
        default_factory=lambda: ["Chief Financial Officer", "Chief Operating Officer"]
    )
    # A deal of $1B+ or a joint venture is a firm-level decision: the buyer is a firm-wide
    # investment or finance head, never a VP of one business line. Tried before any other rule.
    big_deal: list[str] = Field(
        default_factory=lambda: [
            "Chief Investment Officer",
            "Chief Financial Officer",
            "Head of Investments",
        ]
    )


class Caps(BaseModel):
    claude_usd: float = 0.50
    careers_haiku_usd: float = 0.25  # sub-cap inside claude_usd for reading careers pages
    events_haiku_usd: float = 0.20  # sub-cap for labeling filings, news pages and headlines
    research_haiku_usd: float = 0.05  # sub-cap for pulling facts from the firm's own sources
    copy_haiku_usd: float = (
        0.15  # sub-cap for openers (3 versions + judge + rewrite) and follow-ups
    )
    apollo_people_calls: int = 25
    apollo_jobs_calls: int = 20
    discovery_haiku_usd: float = 0.10  # sub-cap for classifying discovered firms (per run)


class Discovery(BaseModel):
    """`tripwire discover`: CRE firms that aren't in the universe yet (Form D, 8-K, newswires)."""

    min_offering_usd: float = 10_000_000
    max_new_per_run: int = 50
    # firm types that join the scored list; anything else is rejected (brokers, lenders-only,
    # title / insurance, not real estate)
    accept_types: list[str] = Field(
        default_factory=lambda: ["reit", "re_private_equity", "re_investment_manager"]
    )
    accept_confidence: float = 0.7  # below this (but plausible) -> review queue, not scored
    sic_codes: list[int] = Field(
        default_factory=lambda: [6798, *range(6500, 6600)]
    )  # 8-K filers in these SIC codes
    wire_feeds: list[str] = Field(
        default_factory=lambda: [
            "https://www.prnewswire.com/rss/financial-services-latest-news/real-estate-list.rss",
            "https://www.prnewswire.com/rss/general-business-latest-news/commercial-real-estate-list.rss",
        ]
    )
    # Apollo is never used for discovered firms unless this is on (private config, A tier only)
    apollo_a_tier: bool = False
    apollo_cap: int = 3


class Config(BaseModel):
    name: str
    description: str = ""
    seller: Seller
    universe: Universe = Field(default_factory=Universe)
    fit: Fit = Field(default_factory=Fit)
    buyer_rules: BuyerRules = Field(default_factory=BuyerRules)
    signals: Signals = Field(default_factory=Signals)
    output: Output = Field(default_factory=Output)
    sources: Sources = Field(default_factory=Sources)
    caps: Caps = Field(default_factory=Caps)
    discovery: Discovery = Field(default_factory=Discovery)

    def seed_paths(self) -> list[Path]:
        return [ROOT / p for p in self.universe.seed_csvs]


def load_config(name_or_path: str) -> Config:
    """Accepts `example`, `example.yaml`, or a path to a YAML file."""
    path = Path(name_or_path)
    if not path.suffix:
        path = CONFIG_DIR / f"{name_or_path}.yaml"
    elif not path.exists():
        path = CONFIG_DIR / path.name
    if not path.exists():
        raise FileNotFoundError(f"Config not found: {path}")
    with path.open() as f:
        return Config.model_validate(yaml.safe_load(f))


_SUFFIXES = re.compile(
    r"\b(inc|incorporated|corp|corporation|co|company|llc|lp|l p|ltd|plc|trust|reit|"
    r"the|group|holdings)\b"
)


def normalize_name(name: str) -> str:
    """'ACME REALTY CORP' -> 'acme realty'. Used for matching, never for display."""
    s = re.sub(r"[^a-z0-9 ]+", " ", name.lower())
    s = _SUFFIXES.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()
