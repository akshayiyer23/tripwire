"""From a firm's signals to: which buyer to look for, which hook to lead with, which pain to name.

Plain rules, no model, so every choice can be explained and tested:

  signal                         -> buyer rule        -> titles (config.buyer_rules)
  deal / fund close              -> deal_fund         -> CIO, Head of Acquisitions, Head of Investments
  analyst / associate hiring     -> analyst_hiring    -> Head of Acquisitions, Head of Asset Management
  new CFO / COO / CIO ...        -> new_leader        -> that role (the person must be new in it)
  ops / data / tech hiring       -> ops_data_hiring   -> COO, Head of Data, Head of Technology
  none of those titles at firm   -> fallback          -> CFO, COO

Hook priority per buyer: (a) a US deal / fund close with a number, (b) a new leader who started
in the last 90 days, (c) a hiring post for the buyer's own team, then the best remaining signal.
US signals always come first; non-US signals are used only when a firm has nothing else.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from tripwire.config import BuyerRules
from tripwire.geo import NON_US, UNKNOWN, US
from tripwire.money import first_amount

DEAL = "acquisition_or_fund_close"
LEADER = "new_leader"
HIRING = "hiring"

_OPS_DATA = re.compile(
    r"\b(data|engineer\w*|technolog\w*|tech|it|systems?|automation|analytics|ai|machine learning|"
    r"software|developer|operations|reporting|information|digital|product)\b",
    re.I,
)
_ANALYST = re.compile(
    r"\b(analyst|associate|acquisitions?|underwriting|underwriter|investments?|asset management|"
    r"portfolio|capital markets|originations?|credit)\b",
    re.I,
)
_SALE_WORDS = re.compile(
    r"\b(sold|sells|sale of|disposed|disposition|agreed to sell|acquisition from|refinanc"
    r"|to acquire the real estate)\b",
    re.I,
)
_YEAR = re.compile(r"\b(19|20)\d\d\b")
_NUMBER = re.compile(r"\$?\d[\d,.]*\s*(?:%|[kmb]n?\b|million|billion|acres?|sf|units|mw)?", re.I)


@dataclass
class Sig:
    id: str
    type: str  # hiring | acquisition_or_fund_close | new_leader
    text: str  # headline (leader headlines are "New <role>", never a name)
    date: str
    url: str
    source: str
    points: float
    location: str | None = None
    detail: str | None = None  # one-line summary from labeling time
    geo: str = UNKNOWN
    place: str = ""
    facts: list[str] = field(default_factory=list)  # verified research facts for this signal
    source_geo: str | None = None  # US / non-US when the source said so (Clay's country field)

    @property
    def kind(self) -> str:
        """The buyer rule this signal points to."""
        if self.type == DEAL:
            return "deal_fund"
        if self.type == LEADER:
            return "new_leader"
        return hiring_kind(self.text)

    @property
    def is_sale(self) -> bool:
        """A $100M+ sale or financing scored as capital to redeploy, not an acquisition."""
        return self.type == DEAL and bool(_SALE_WORDS.search(f"{self.text} {self.detail or ''}"))

    @property
    def all_text(self) -> str:
        return " ".join([self.text, self.detail or "", *self.facts])


def hiring_kind(title: str) -> str:
    """'Data Engineer' -> ops_data_hiring; 'Senior Analyst - Acquisitions' -> analyst_hiring."""
    if _OPS_DATA.search(title) and not re.search(r"\b(acquisitions?|underwriting)\b", title, re.I):
        return "ops_data_hiring"
    return "analyst_hiring"


def has_number(text: str) -> bool:
    """A deal size, count or area: '$1.1bn', '13-property', '1,077-acre'. Years don't count."""
    return any(m.strip() and not _YEAR.fullmatch(m.strip()) for m in _NUMBER.findall(text))


def days_since(d: str, today: date) -> int:
    return (today - date.fromisoformat(d[:10])).days


LEADER_ROLES = [
    ("Chief Executive Officer", r"chief executive officer|\bceo\b"),
    ("Chief Financial Officer", r"chief financial officer|\bcfo\b"),
    ("Chief Operating Officer", r"chief operating officer|\bcoo\b"),
    ("Chief Investment Officer", r"chief investment officer"),
    ("Chief Information Officer", r"chief information officer"),
    ("Chief Technology Officer", r"chief technology officer|\bcto\b"),
    ("Chief Data Officer", r"chief data officer"),
    ("Head of Data", r"head of data"),
    ("Head of Asset Management", r"head of asset management"),
    ("Head of Portfolio Management", r"head of portfolio management"),
    ("Head of Investor Relations", r"head of investor relations|head of fund reporting"),
]


def leader_role(headline: str) -> str | None:
    """'New Executive Vice President and Chief Financial Officer' -> 'Chief Financial Officer'."""
    for role, pat in LEADER_ROLES:
        if re.search(pat, headline, re.I):
            return role
    return None


# -- ordering ---------------------------------------------------------------------------

_GEO_RANK = {US: 0, UNKNOWN: 1, NON_US: 2}


def hook_class(s: Sig, today: date) -> int:
    """Lower is better. Mirrors the hook priority, before knowing the buyer."""
    if s.type == DEAL and has_number(s.all_text) and not s.is_sale:
        return 0
    if s.type == LEADER and days_since(s.date, today) <= 90:
        return 1
    if s.type == HIRING:
        return 2
    if s.type == DEAL:
        return 3
    return 4


def order_signals(signals: list[Sig], today: date) -> list[Sig]:
    """US first, then unknown, then non-US; inside each, by hook priority, then points."""
    return sorted(signals, key=lambda s: (_GEO_RANK[s.geo], hook_class(s, today), -s.points))


def us_pool(signals: list[Sig], today: date) -> list[Sig]:
    """The signals a draft may lead with: US ones; if none, unknown; non-US only as a last resort."""
    ordered = order_signals(signals, today)
    for geo in (US, UNKNOWN, NON_US):
        pool = [s for s in ordered if s.geo == geo]
        if pool:
            return pool
    return []


def geography_flag(signals: list[Sig]) -> str:
    geos = {s.geo for s in signals}
    if US in geos:
        return "US (has non-US signals too)" if NON_US in geos else "US"
    if geos == {NON_US}:
        return "non-US only (ranked lower)"
    if NON_US in geos:
        return "location unknown (has non-US signals too)"
    return "location unknown"


def us_first(accounts: list, signals_of) -> list:
    """Keep every account, but firms whose only signals are non-US go below the rest."""
    return sorted(
        accounts,
        key=lambda a: (geography_flag(signals_of(a)).startswith("non-US only"), a.rank),
    )


# -- buyer rules ----------------------------------------------------------------------------


@dataclass
class Rule:
    name: str
    titles: list[str]
    signal: Sig | None  # the signal that triggered this rule (None for fallback)


BIG_DEAL_USD = 1e9
_JV = re.compile(r"\bjoint venture\b|\bJV\b")


def is_big_deal(s: Sig) -> bool:
    """A US-or-unknown deal of $1B+ or a joint venture (a sale doesn't count)."""
    if s.type != DEAL or s.geo == NON_US or s.is_sale:
        return False
    # the amount that happened, not a running total ("another $4.0M ($1.22B raised so far)")
    return first_amount(s.text, s.detail, *s.facts) >= BIG_DEAL_USD or bool(_JV.search(s.all_text))


def buyer_rules(signals: list[Sig], cfg: BuyerRules, today: date) -> list[Rule]:
    """The rules to try, in order of the firm's signals; a big deal (BIG_DEAL_USD+ or a joint
    venture) first. Fallback is always last."""
    rules: list[Rule] = []
    seen: set[str] = set()
    # the firm's strongest deal decides: a big lead deal, not any small JV further down
    lead_deal = next(
        (s for s in order_signals(signals, today) if s.type == DEAL and s.geo != NON_US), None
    )
    big = lead_deal if lead_deal is not None and is_big_deal(lead_deal) else None
    if big is not None:
        rules.append(Rule("big_deal", cfg.big_deal, big))
        seen.add("big_deal")
    for s in order_signals(signals, today):
        if s.kind == "new_leader":
            role = leader_role(s.text)
            if not role or role == "Chief Executive Officer":
                continue  # a new CEO counts as a signal, but the buyer rule is CFO / COO / CIO
            name, titles = f"new_leader:{role}", [role]
        else:
            name, titles = s.kind, getattr(cfg, s.kind)
        if name not in seen:
            seen.add(name)
            rules.append(Rule(name, titles, s))
    rules.append(Rule("fallback", cfg.fallback, None))
    return rules


_SENIOR = re.compile(
    r"\b(head|chief|managing director|md|president|partner|principal|"
    r"(senior |executive )?vice president|svp|evp)\b",
    re.I,
)
_JUNIOR = re.compile(r"\b(assistant|associate|analyst|intern|coordinator|former|advisor)\b", re.I)
_ABBREV = {
    "chief financial officer": r"\bcfo\b",
    "chief operating officer": r"\bcoo\b",
    "chief investment officer": r"\bcio\b",
    "chief technology officer": r"\bcto\b",
}


def title_matches(title: str, wanted: str) -> bool:
    """Does an Apollo title fill the wanted role? 'Head of X' also accepts a senior title in X
    ('Managing Director, Acquisitions'); a C-level role accepts its abbreviation."""
    t, w = (title or "").lower(), wanted.lower()
    if not t or _JUNIOR.search(t) and "chief" not in t:
        return False
    if w in t or (w in _ABBREV and re.search(_ABBREV[w], t)):
        return True
    if w.startswith("head of "):
        dept = w.removeprefix("head of ").rstrip("s")
        return dept in t and bool(_SENIOR.search(t))
    return False


def rule_for_title(title: str, rules: list[Rule]) -> tuple[int, Rule, int] | None:
    """(rule index, rule, title index) of the first rule whose titles match, else None."""
    for i, r in enumerate(rules):
        for j, w in enumerate(r.titles):
            if title_matches(title, w):
                return i, r, j
    return None


# -- hook and pain per buyer -----------------------------------------------------------------

PAINS = {
    "deal_fund": "more deals to screen and underwrite, with the same team",
    # a small private sponsor has no investment committee: its pain is a lean team, not IC memos
    "deal_fund_sponsor": "more properties to underwrite and more investor updates to write, with a "
    "small team (no investment committee: never mention IC memos or a committee)",
    "new_leader": "the first 90 days in the seat, reviewing the reporting and tools they inherited",
    "leader_change": "a new leader above or beside the reader setting priorities, and what that "
    "changes in the reports and numbers the reader's own team is asked for (the reader is NOT "
    "the new leader: never say 'your new role' or 'the role you took over')",
    "analyst_hiring": "deal work piling up faster than they can hire for it",
    "ops_data_hiring": "manual reporting across assets and systems",
    # A CFO or COO picked by the fallback rule: what a deal or a hire means for their desk.
    "fallback_deal": "more investor and lender reporting as new capital goes to work",
    # A big sale: the money has to be put back to work, so a fresh pipeline to screen.
    "capital_redeploy": "money from the sale that has to be put back to work, so a fresh pipeline to screen",
}


_INTERN = re.compile(r"\bintern(ship)?s?\b|summer (analyst|associate|program)", re.I)
_SENIORITY = [  # same words as silver.stg_job_postings.seniority
    ("executive", r"\bchief\b|\bhead of\b|\bpresident\b|\bevp\b|\bsvp\b|\bvp\b|vice president"
     r"|managing director|\bprincipal\b|\bpartner\b"),
    ("senior", r"\bdirector\b|\blead\b|\bmanager\b|\bsenior\b|\bsr\.?\b|\bstaff\b"),
    ("entry", r"\bintern|\bsummer\b|\bentry\b|\bjunior\b|\bassistant\b|\bcoordinator\b|\btrainee\b"),
]  # fmt: skip
_SENIORITY_RANK = {"executive": 0, "senior": 1, "mid": 2, "entry": 3}


def is_intern(title: str) -> bool:
    return bool(_INTERN.search(title))


def seniority(title: str) -> str:
    for level, pat in _SENIORITY:
        if re.search(pat, title, re.I):
            return level
    return "mid"


def best_hire(signals: list[Sig], rule: str | None = None) -> Sig | None:
    """The hiring signal an opener leads with: never an intern; the buyer's own team first, then
    the most senior role, then the strongest."""
    hires = [s for s in signals if s.type == HIRING and not is_intern(s.text)]
    return min(
        hires,
        key=lambda s: (s.kind != rule, _SENIORITY_RANK[seniority(s.text)], -s.points),
        default=None,
    )


def pick_hook(
    signals: list[Sig], rule: str, today: date, is_new_leader: bool = False
) -> Sig | None:
    """The one signal this buyer's opener leads with."""
    pool = us_pool(signals, today)
    if is_new_leader:
        own = [s for s in pool if s.type == LEADER and rule.endswith(leader_role(s.text) or "?")]
        if own:
            return own[0]
    for test in (
        lambda s: s.type == DEAL and has_number(s.all_text) and not s.is_sale,
        lambda s: s.type == LEADER and days_since(s.date, today) <= 90,
    ):
        hit = next((s for s in pool if test(s)), None)
        if hit:
            return hit
    hire = best_hire(pool, rule)
    if hire is not None and hire.kind == rule:
        return hire
    rest = [s for s in pool if not (s.type == HIRING and is_intern(s.text))]  # interns never lead
    return hire or (rest[0] if rest else None)


def pick_pain(hook: Sig, rule: str, has_ic: bool = True) -> tuple[str, str]:
    """(pain key, pain text) for this hook and this buyer's job. A leader change read by
    someone else (a CFO reading about a new CEO) is about their own team, not the new seat."""
    if hook.kind == "new_leader":
        if rule.startswith("new_leader:") and rule.split(":", 1)[1] == leader_role(hook.text):
            return "new_leader", PAINS["new_leader"]
        return "leader_change", PAINS["leader_change"]
    if hook.is_sale:
        return "capital_redeploy", PAINS["capital_redeploy"]
    if hook.kind == "deal_fund":
        if rule in (
            "deal_fund",
            "big_deal",
            "analyst_hiring",
            "new_leader:Chief Investment Officer",
        ):
            key = "deal_fund" if has_ic else "deal_fund_sponsor"
        elif rule == "ops_data_hiring":
            key = "ops_data_hiring"
        else:  # a CFO / COO: the deal shows up as reporting work
            key = "fallback_deal"
        return key, PAINS[key]
    return hook.kind, PAINS[hook.kind]
