"""Plain data objects passed between pipeline steps."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Company:
    name: str
    source: str  # 'edgar' | 'seed'
    company_type: str | None = None
    domain: str | None = None
    domain_via: str | None = None  # 'seed' | 'edgar_8k' | 'wikidata' | 'clay'
    domain_evidence: str | None = None  # URL that shows where the domain came from
    employees: int | None = None
    employees_source: str | None = None  # 'seed' | 10-K filing URL | 'clay'
    hq_state: str | None = None
    ticker: str | None = None
    cik: str | None = None  # 10-digit, zero-padded
    sic: str | None = None
    source_url: str | None = None
    careers_url: str | None = None
    ats_board: str | None = None  # "platform|board id", e.g. a Workday board URL Clay found
    alt_domains: tuple[str, ...] = ()  # other domains the firm uses (AMH: amh.com)
    externally_managed: bool = False
    manager_name: str | None = None
    manager_evidence: str | None = None  # 10-K URL
    business_focus: str | None = None  # e.g. 'residential_mortgage' (from the 10-K)
    fit_override: str | None = None  # 'poor' | 'good', from config fit.overrides
    is_pilot: bool = False
    # (street, ZIP) of the firm's office, from SEC. A sponsor's funds file Form Ds from that address
    # even when their names don't start with the firm's ("Bridge Debt Strategies Fund V").
    street_zip: tuple[str, ...] | None = None  # (street, ZIP, suite)

    @property
    def key(self) -> str:
        """Stable identity; matches dbt's dedup key in stg_companies."""
        if self.cik:
            return f"cik:{self.cik}"
        if self.domain:
            return f"domain:{self.domain.lower()}"
        return f"name:{self.name.strip().lower()}"


@dataclass
class Posting:
    title: str
    url: str | None  # link to the posting itself, if any
    source_url: str  # where we read it (board API URL, careers page, ...); never empty
    posted_at: str | None = None  # ISO date if the source gives one
    location: str | None = None
    department: str | None = None  # team / category, when the feed gives one


@dataclass
class HiringResult:
    """Outcome of the hiring waterfall for one company."""

    status: str  # 'checked' | 'externally_managed' | 'unchecked'
    layer: str | None = (
        None  # '1_job_board_api' | '2_enterprise_ats' | '3_jsonld' | '4_haiku' | ...
    )
    source: str | None = None  # e.g. 'greenhouse', 'workday', 'careers_page'
    board_url: str | None = None
    careers_url: str | None = None
    ats_board: str | None = None  # "platform|board id", e.g. a Workday board URL Clay found
    alt_domains: tuple[str, ...] = ()  # other domains the firm uses (AMH: amh.com)
    reason: str | None = None  # why unchecked, e.g. 'no_domain', 'no_careers_page'
    postings: list[Posting] = field(default_factory=list)
    detected: list[str] = field(default_factory=list)  # every ATS seen on the site
    note: str | None = None


@dataclass
class Event:
    """Something that happened at a company, with where we read it and when."""

    company_key: str
    source: str  # 'edgar_8k' | 'form_d' | 'newsroom' | 'prnewswire'
    item_kind: str  # '8k_2.01' | '8k_5.02' | '8k_press' | 'form_d' | 'form_d_amendment' | 'news'
    headline: str  # copied from the source (or a checked one-line summary for 8-K items)
    source_url: str
    event_date: str | None  # ISO date; no date -> dropped in silver
    label: str  # acquisition | disposition | fund_close | fund_raise | new_leader | other
    leader_title: str | None = None
    about_company: bool = True
    classifier: str = "haiku"  # 'haiku' | 'rule'
    summary: str | None = None
    detail: str | None = None  # JSON with source-specific facts (e.g. Form D amounts)
