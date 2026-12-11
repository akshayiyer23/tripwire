"""Stage 5: research, buyers and drafts for the top accounts, then the export. Sends nothing.

Steps (each paid step has a pilot mode and a checkpoint CSV, so a failed run resumes):
  1. research  Haiku pulls 1-6 quoted facts per firm from its own sources       (~$0.001 / firm)
  2. buyers    Apollo search (free) + match (1 credit each). Title depends on the signal
               (hooks.py); current employer verified; mismatches dropped and logged
  3. copy      per buyer: hook + pain, up to 3 opener versions, code checks, Haiku judge,
               rewrite or template if needed, day-5 follow-up                  (~$0.002 / buyer)
  4. export    top N accounts -> CSV + a Google Sheets-ready CSV (gitignored; contains people)

US first: every signal gets a geography. Drafts use a firm's best US signal; a firm whose only
signals are non-US stays in the list but goes below the firms with US signals, flagged.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from tripwire import db
from tripwire.config import Config, normalize_name
from tripwire.geo import NON_US, STATES, US, geography, send_window
from tripwire.hooks import (
    DEAL,
    HIRING,
    LEADER,
    PAINS,
    Sig,
    best_hire,
    buyer_rules,
    geography_flag,
    has_number,
    leader_role,
    order_signals,
    pick_hook,
    pick_pain,
    us_pool,
)
from tripwire.http import HttpClient
from tripwire.llm.client import LLM
from tripwire.llm.copy import (
    PLAIN_MIN,
    CopyContext,
    Lead,
    Ledger,
    _norm,
    check_followup,
    check_opener,
    display_name,
    fix_article,
    make_plain,
    plain_score,
    specific_tokens,
    strip_firm,
    write_followup,
    write_opener,
)
from tripwire.llm.research import research_firm
from tripwire.models import Company
from tripwire.robots import Robots
from tripwire.settings import DB_PATH, EXPORTS_DIR
from tripwire.sources import apollo_people
from tripwire.spend import SpendCapExceeded, SpendGuard
from tripwire.textfmt import nice_title, short_location, short_states

SIGNAL_LABEL = {HIRING: "Hiring", DEAL: "Deal / fund", LEADER: "New leader"}
SECOND_BUYER_TOP = 10  # firms in the top 10 get a 2nd buyer


@dataclass
class Account:
    company_id: str
    name: str
    domain: str | None
    ticker: str | None
    cik: str | None
    hq_state: str | None
    tier: str
    score: float
    rank: int
    fit_reason: str
    signals: list[Sig] = field(default_factory=list)
    firm_facts: list[dict] = field(default_factory=list)  # 10-K facts, not tied to a signal
    # Scored points per signal type (gold.account_timing: hiring has diminishing returns) and
    # the confidence of the strongest signal of that type.
    points: dict[str, float] = field(default_factory=dict)
    confidence: dict[str, str] = field(default_factory=dict)
    key: str = ""
    section: str = "top"  # "top" or "non_us_watchlist"
    brand: str = ""  # the name people use ("EastGroup Properties", "AMH"); see brand_name()
    alt_domains: tuple[str, ...] = ()
    is_discovered: bool = False  # added by `tripwire discover`: no Apollo unless config allows it
    company_type: str | None = None
    employees: int | None = None

    @property
    def has_ic(self) -> bool:
        """An investment committee to write memos for: a REIT, an investment manager, a listed
        firm or one with 50+ people. A small private sponsor has none."""
        return (self.company_type in ("reit", "re_investment_manager") or bool(self.ticker)
                or (self.employees or 0) >= 50)  # fmt: skip

    @property
    def display(self) -> str:
        return self.brand or display_name(self.name)

    def rebrand(self, text: str) -> str:
        """Our own sentences were written with the SEC-style name ("Eastgroup Properties")."""
        old = display_name(self.name)
        if not text or old == self.display:
            return text
        return re.sub(re.escape(old), self.display, text, flags=re.I)


def _acronym(name: str) -> str:
    return "".join(w[0] for w in normalize_name(name).split() if w[0].isalpha())


def brand_name(sec_name: str, *candidates: str | None, domains: tuple[str, ...] = ()) -> str:
    """The name people use, or '' to keep the SEC name.
    * a short all-caps brand that is the firm's acronym or domain name: "AMH" (amh.com), "UDR"
    * for an all-caps SEC name, a candidate with the same words, properly capitalized:
      "EASTGROUP PROPERTIES INC" -> "EastGroup Properties" (never extra words such as
      "Sun Communities & Sun Outdoors")"""
    words = set(normalize_name(sec_name).split())
    stems = {d.split(".")[0] for d in domains if d}
    for c in candidates:
        raw = re.split(r"\s+[-|:\u2013]\s+", (c or "").strip())[0]  # drop slogans after a dash
        flat = normalize_name(raw).replace(" ", "")
        if raw.isupper() and 0 < len(flat) <= 5 and (flat == _acronym(sec_name) or flat in stems):
            return raw
        cw = set(normalize_name(raw).split())
        if sec_name.isupper() and cw and cw <= words and not raw.isupper():
            return display_name(raw)
    return ""


def load_accounts(cfg: Config, top_n: int) -> list[Account]:
    """Top N by score (any tier) among firms with a live signal, each with all its signals."""
    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            """select s.company_id, s.name, c.domain, c.ticker, c.cik, c.hq_state, s.tier,
                      s.score, s.rank, s.fit_reason, c.is_discovered, c.company_type, c.employees,
                      coalesce('cik:' || c.cik, 'domain:' || lower(c.domain),
                               'name:' || lower(trim(c.name))) as company_key
               from gold.account_scores s join silver.stg_companies c using (company_id)
               where s.config_name = ? and s.score > 0
                 -- fit points alone give nothing to write about: at least one live signal
                 and exists (select 1 from gold.account_signal_points p
                             where p.config_name = s.config_name and p.company_id = s.company_id)
               order by s.rank limit ?""",
            [cfg.name, top_n],
        ).fetchall()
        accounts = [Account(*r[:10], key=r[13], is_discovered=bool(r[10]), company_type=r[11],
                            employees=r[12]) for r in rows]  # fmt: skip
        over = db.overrides(con, cfg.name)
        apollo_org = {
            r["company_id"]: r["current_company"]
            for r in Checkpoint(cfg, "buyers", BUYER_COLS).rows.values()
            if r.get("verified") == "True" and (r.get("buyer_source") or "apollo") == "apollo"
        }
        for a in accounts:
            clay = over.get((a.key, "brand_name"), ("",))[0]
            a.brand = brand_name(a.name, apollo_org.get(a.company_id), clay)
            alt = over.get((a.key, "alt_domain"), ("",))[0]
            a.alt_domains = (alt,) if alt and alt != a.domain else ()
            a.brand = brand_name(a.name, apollo_org.get(a.company_id), clay,
                                 domains=(a.domain or "", *a.alt_domains))  # fmt: skip
            found = over.get((a.key, "brand_name"))
            if found and found[1] == "discovery":  # a discovered fund shown as its sponsor's arm
                a.brand = found[0]
        for a in accounts:
            sig = con.execute(
                """select signal_id, signal_type, headline, effective_date, source_url, source,
                          points, location, detail, geography
                   from gold.account_signal_points
                   where config_name = ? and company_id = ? order by points desc""",
                [cfg.name, a.company_id],
            ).fetchall()
            a.signals = [
                Sig(
                    i,
                    t,
                    a.rebrand(h or ""),
                    str(d),
                    u,
                    src,
                    float(p),
                    loc,
                    a.rebrand(det or "") or None,
                    source_geo=g,
                )  # fmt: skip
                for i, t, h, d, u, src, p, loc, det, g in sig
            ]
            for s in a.signals:
                set_geo(s, a.hq_state)
            for t, p, conf in con.execute(
                """select signal_type, points, confidence from gold.account_timing
                   where config_name = ? and company_id = ?""",
                [cfg.name, a.company_id],
            ).fetchall():
                a.points[t], a.confidence[t] = float(p), conf
        return accounts
    finally:
        con.close()


def set_geo(s: Sig, hq_state: str | None) -> None:
    """Defaults when the text names no place: a Form D offering is filed in the US, and a new
    executive at a US-headquartered firm is a US event. Anything else stays unknown."""
    if s.source_geo in (US, NON_US):  # the source said where (Clay's country field)
        s.geo, s.place = s.source_geo, s.location or ""
        return
    us_hq = (hq_state or "").upper() in STATES.values()
    default = US if s.source == "form_d" or (s.type == LEADER and us_hq) else "unknown"
    # last resort: the link itself (Workday: ".../job/Las-Vegas-NV/..." when the board says "6 Locations")
    url_words = (
        re.sub(r"https?://[^/]+", "", s.url or "").replace("/", " ") if s.type == HIRING else None
    )
    s.geo, s.place = geography(s.location, s.text, s.detail, *s.facts, url_words, default=default)


def research_signals(a: Account, today: date, limit: int = 5) -> list[Sig]:
    """The few signals worth reading: the best of each type and hiring kind."""
    picked, seen = [], set()
    for s in order_signals(a.signals, today):
        if s.kind not in seen:
            seen.add(s.kind)
            picked.append(s)
    return picked[:limit]


# -- checkpoints ----------------------------------------------------------------------------


class Checkpoint:
    """A CSV per step under data/exports/checkpoints/<config>/. Rows already there are reused."""

    def __init__(self, cfg: Config, step: str, columns: list[str]) -> None:
        self.path = EXPORTS_DIR / "checkpoints" / cfg.name / f"{step}.csv"
        self.columns = columns
        self.rows: dict[str, dict] = {}
        if self.path.exists():
            with self.path.open(newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    self.rows[row["key"]] = row

    def has(self, key: str) -> bool:
        return key in self.rows

    def for_company(self, company_id: str) -> list[dict]:
        return [r for r in self.rows.values() if r.get("company_id") == company_id]

    def put(self, key: str, **values) -> None:
        self.rows[key] = {"key": key, **{c: values.get(c, "") for c in self.columns}}
        self.save()  # rewrite after every row: crash-safe

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["key", *self.columns], extrasaction="ignore")
            w.writeheader()
            w.writerows(self.rows.values())


RESEARCH_COLS = ["company_id", "signal_id", "kind", "fact", "quote", "url", "date"]
BUYER_COLS = [
    "company_id", "company", "apollo_id", "name", "title", "linkedin_url", "current_company",
    "verified", "note", "rule", "role_start", "buyer_source",
]  # fmt: skip
COPY_COLS = [
    "company_id", "buyer_key", "role", "rule", "placeholder", "hook", "hook_version",
    "hook_url", "hook_date", "pain", "research_facts", "opener_best", "best_version",
    "opener_runner_up", "runner_up_version", "judge_scores", "judge_quotes", "path",
    "problems", "all_versions", "follow_up", "follow_up_fact", "follow_up_path",
    "follow_up_problems",
]  # fmt: skip


@dataclass
class StepStats:
    done: int = 0
    reused: int = 0
    failed_checks: int = 0
    skipped: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)


def attach_research(cfg: Config, accounts: list[Account]) -> None:
    """Put verified facts on their signals, then recompute each signal's geography."""
    ck = Checkpoint(cfg, "research", RESEARCH_COLS)
    for a in accounts:
        by_sig = {s.id: s for s in a.signals}
        a.firm_facts = []
        page_geo = {}
        for r in ck.for_company(a.company_id):
            if not r["fact"]:
                continue
            if r["kind"] == "geo":
                page_geo[r["signal_id"]] = (r["fact"], r["quote"])
            elif r["signal_id"] in by_sig:
                by_sig[r["signal_id"]].facts.append(a.rebrand(r["fact"]))
            elif not r["signal_id"]:
                a.firm_facts.append({**r, "fact": a.rebrand(r["fact"])})
        for s in a.signals:
            set_geo(s, a.hq_state)
            if s.geo == "unknown" and s.id in page_geo:
                s.geo, s.place = page_geo[s.id]


def step_research(
    cfg: Config, llm: LLM, http: HttpClient, accounts: list[Account], today: date, pilot: bool
) -> StepStats:
    ck = Checkpoint(cfg, "research", RESEARCH_COLS)
    robots = Robots(http)
    st = StepStats()
    for a in accounts[: 1 if pilot else None]:
        if ck.for_company(a.company_id):
            st.reused += 1
            continue
        try:
            facts, dropped = research_firm(
                llm, http, robots, a.display, a.cik, research_signals(a, today)
            )
        except SpendCapExceeded:
            st.skipped.append(f"{a.name}: spend cap")
            break
        for i, f in enumerate(facts):
            ck.put(
                f"{a.company_id}|{i}",
                company_id=a.company_id,
                signal_id=f.signal_id,
                kind=f.kind,
                fact=f.fact,
                quote=f.quote,
                url=f.url,
                date=f.date,
            )
        if not facts:
            ck.put(f"{a.company_id}|none", company_id=a.company_id)
        st.done += 1
        st.failed_checks += dropped
    attach_research(cfg, accounts)
    return st


def step_buyers(
    cfg: Config,
    http: HttpClient,
    spend: SpendGuard,
    key,
    accounts: list[Account],
    today: date,
    pilot: bool,
    positions: dict[str, int] | None = None,
) -> StepStats:
    ck = Checkpoint(cfg, "buyers", BUYER_COLS)
    st = StepStats()
    robots = Robots(http)
    discovered_used = 0
    for i, a in enumerate(accounts[: 1 if pilot else None]):
        # slots follow the firm's place in the full ranking, not in a --firms subset
        pos = positions.get(a.company_id, i) if positions else i
        if ck.for_company(a.company_id):
            st.reused += 1
            continue
        if a.is_discovered:
            d = cfg.discovery
            if not (d.apollo_a_tier and a.tier == "A" and discovered_used < d.apollo_cap):
                st.skipped.append(
                    f"{a.name}: discovered firm, no Apollo (discovery.apollo_a_tier is off)"
                )
                continue
            discovered_used += 1
        if not a.domain:
            ck.put(f"{a.company_id}|none", company_id=a.company_id, company=a.name,
                   verified="False", note="no domain on file, Apollo not searched")  # fmt: skip
            st.skipped.append(f"{a.name}: no domain")
            continue
        firm = Company(a.name, "edgar", domain=a.domain, ticker=a.ticker, alt_domains=a.alt_domains)
        rules = buyer_rules(a.signals, cfg.buyer_rules, today)
        max_buyers = 2 if pos < SECOND_BUYER_TOP else 1
        # A new CFO / COO / CIO is named in the announcement itself: no Apollo credit needed.
        announced = announcement_buyers(cfg, http, robots, a, rules)[:max_buyers]
        for b in announced:
            ck.put(f"{a.company_id}|{b['apollo_id']}", company_id=a.company_id, company=a.name, **b)
            st.log.append(
                f"{a.name}: {b['title']} via rule {b['rule']} (announcement): {b['note']}"
            )
        try:
            kept, dropped = apollo_people.find_buyers(
                http, key, spend, firm, rules, max_buyers - len(announced),
                allow_fallback=not announced,
            )  # fmt: skip
        except SpendCapExceeded:
            st.skipped.append(f"{a.name}: Apollo cap reached")
            break
        except RuntimeError as exc:
            st.skipped.append(f"{a.name}: {exc}")
            continue
        for b in kept + dropped:  # mismatches stay in the checkpoint as the log, verified=False
            ck.put(
                f"{a.company_id}|{b.apollo_id}",
                company_id=a.company_id,
                company=a.name,
                apollo_id=b.apollo_id,
                name=b.name,
                title=b.title,
                linkedin_url=b.linkedin_url or "",
                current_company=b.current_company,
                verified=str(b.verified),
                note=b.note,
                rule=b.rule,
                role_start=b.role_start,
                buyer_source="apollo",
            )
            st.log.append(f"{a.name}: {b.title} via rule {b.rule}: {b.note}")
        if not kept and not announced:
            ck.put(f"{a.company_id}|none", company_id=a.company_id, company=a.name,
                   verified="False", note="no verified buyer found for any rule")  # fmt: skip
        st.done += 1
        st.failed_checks += len(dropped)
    return st


_PERSON = r"([A-Z][a-z]+(?:\s+[A-Z]\.)?\s+[A-Z][a-zA-Z'\u2019-]+(?:\s+(?:Jr\.|Sr\.|II|III))?)"
_ANNOUNCED = [
    re.compile(
        rf"\b(?:named|appointed|promoted|hired|elected|tapped)\s+(?:President\s+)?{_PERSON}"
    ),
    re.compile(rf"\bthat\s+{_PERSON}\s+(?:will|has|had|would|is)\b"),
    re.compile(rf"{_PERSON},?\s+(?:has been|was|will be|is)\s+(?:named|appointed|promoted)"),
]
_NOT_A_NAME = re.compile(
    r"\b(Executive|Vice|President|Chief|Officer|Head|Senior|Managing|Director|Board|Interim)\b"
)


def leader_name(text: str | None) -> str | None:
    """'UDR named Pat Doe Executive Vice President ...' -> 'Pat Doe'. Role words never count."""
    for rx in _ANNOUNCED:
        for m in rx.finditer(text or ""):
            if not _NOT_A_NAME.search(m.group(1)):
                return m.group(1)
    return None


def announcement_buyers(
    cfg: Config, http: HttpClient, robots: Robots, a: Account, rules
) -> list[dict]:
    """Buyers for new-leader rules, named in the announcement we already have. The name is also
    looked for on the source page (robots.txt allowing); either way the announcement is the
    proof of the role, so these count as verified. Names stay in the gitignored checkpoint."""
    out = []
    con = db.connect(DB_PATH)
    try:
        for rule in rules:
            if not rule.name.startswith("new_leader:") or rule.signal is None:
                continue
            row = con.execute(
                "select summary from silver.stg_events where event_id = ?", [rule.signal.id]
            ).fetchone()
            name = leader_name(row[0] if row else None)
            if not name:
                continue
            note = "named in the announcement"
            if not robots.allowed(rule.signal.url):
                note += " (source page disallowed by robots.txt, not checked)"
            else:
                try:
                    r = http.get(rule.signal.url, source="pages", ttl_hours=None)
                    if not r.ok:
                        note += f" (source page not readable: HTTP {r.status}; check the link)"
                    elif name in r.text:
                        note += " (name confirmed on the source page)"
                    else:
                        note += " (name not found on the source page: check it)"
                except Exception as exc:
                    note += f" (source page not readable: {type(exc).__name__})"
            out.append(
                dict(apollo_id=f"announcement:{rule.signal.id[:12]}", name=name,
                     title=rule.name.split(":", 1)[1], linkedin_url="", current_company=a.display,
                     verified="True", note=note, rule=rule.name, role_start=rule.signal.date,
                     buyer_source="announcement")
            )  # fmt: skip
    finally:
        con.close()
    return out


# -- copy -----------------------------------------------------------------------------------


def _day(d: str) -> str:
    x = date.fromisoformat(d[:10])
    return f"{x:%B} {x.day}, {x.year}"


def _month(d: str) -> str:
    return date.fromisoformat(d[:10]).strftime("%B %Y")


def _sig_fact(display: str, s: Sig) -> str:
    """The sentence a version leads with. A hiring signal with a location is built from the title
    and a short location ("City, ST"); otherwise a verified fact, else the signal itself."""
    if s.type == HIRING and (s.location or not s.facts):
        title = re.sub(
            r"\s+[\u2013-]\s+", ", ", nice_title(s.text)
        )  # "Engineer - ML" reads as a dash
        raw = (s.location or "").strip()
        many = re.fullmatch(r"(\d+) locations?", raw, re.I)
        if many:
            where = f" across {many.group(1)} locations"
        elif raw.lower().startswith("remote"):
            place = short_location(re.sub(r"^remote\s*[-,]*\s*", "", raw, flags=re.I))
            where = " to work remotely" + (f" in the {place}" if place else "")
        else:
            loc = short_location(raw)
            # skip a city the title already names ("Director, REO Asset Management Miami, FL")
            where = f" in {loc}" if loc and loc.split(",")[0].lower() not in title.lower() else ""
        article = "an" if title[:1].lower() in "aeiou" else "a"
        return f"{display} is hiring {article} {title}{where}."
    if s.facts and not (s.type == LEADER and re.search(r"\binterim\b", s.text, re.I)):
        return fix_article(sorted(s.facts, key=lambda f: (not has_number(f), len(f)))[0])
    if s.type == LEADER:
        interim = "interim " if re.search(r"\binterim\b", s.text, re.I) else ""
        return f"{display} announced a new {interim}{leader_role(s.text) or 'leader'} on {_day(s.date)}."
    return s.detail or s.text


def build_leads(
    a: Account, rule: str, role: str, role_start: str, today: date
) -> tuple[list[Lead], Sig | None, str]:
    """(versions A/B/C that exist for this buyer, the priority hook, extra context line)."""
    display = a.display
    is_leader = rule.startswith("new_leader:")
    hook = pick_hook(a.signals, rule, today, is_new_leader=is_leader)
    pool = us_pool(a.signals, today)
    leads: list[Lead] = []
    extra = ""

    # a real acquisition first; a sale (capital to redeploy) only when there is no purchase
    deal = (
        next((s for s in pool if s.type == DEAL and has_number(s.all_text) and not s.is_sale), None)
        or next((s for s in pool if s.type == DEAL and not s.is_sale), None)
        or next((s for s in pool if s.type == DEAL), None)
    )
    if deal:
        key, pain = pick_pain(deal, rule, a.has_ic)
        leads.append(
            Lead("A", short_states(_sig_fact(display, deal)), deal.url, deal.date, key, pain)
        )

    own = next(
        (s for s in pool if s.type == LEADER and leader_role(s.text) == rule.split(":", 1)[-1]),
        None,
    )
    if is_leader and own:
        fact = _sig_fact(display, own)
        if role_start:
            extra = f"The reader started in this role in {_month(role_start)}."
        leads.append(Lead("B", fact, own.url, own.date, "new_leader", PAINS["new_leader"]))
    elif role_start and (today - date.fromisoformat(role_start[:10])).days <= 180:
        fact = f"The reader started as {role} at {display} in {_month(role_start)}."
        leads.append(Lead("B", fact, "", role_start, "new_leader", PAINS["new_leader"]))

    hire = best_hire(pool, rule)  # most senior relevant role, never an intern
    if hire:
        key, pain = pick_pain(hire, rule, a.has_ic)
        leads.append(
            Lead("C", short_states(_sig_fact(display, hire)), hire.url, hire.date, key, pain)
        )

    if not leads and hook:  # e.g. only an older leader change: lead with it anyway
        key, pain = pick_pain(hook, rule, a.has_ic)
        leads.append(
            Lead("B", short_states(_sig_fact(display, hook)), hook.url, hook.date, key, pain)
        )
    # The priority hook's version goes first: it is the one the template falls back to.
    if hook:
        hook_url = hook.url
        leads.sort(key=lambda ld: ld.signal_url != hook_url)
    return leads, hook, extra


def _source_text(a: Account, leads: list[Lead], extra: str) -> str:
    """Everything a draft may say: the lead facts, their signals, the pains the writer was
    given, and the firm's 10-K facts."""
    parts = [ld.fact for ld in leads] + [ld.pain for ld in leads] + [extra]
    for s in a.signals:
        if any(ld.signal_url == s.url for ld in leads):
            parts += [s.text, s.detail or "", s.location or "", *s.facts]
    parts += [f["fact"] for f in a.firm_facts]
    text = "\n".join(p for p in parts if p)
    return text + "\n" + short_states(text)  # "Cypress, TX" is in the source as well


# 10-K lines that are true but no reason to write: when the firm was formed, deposit insurance,
# legal status. A follow-up needs a fact about the business (size, deals, properties).
_TRIVIA = re.compile(
    r"\b(?:formed|incorporated|organized|commenced operations|FDIC|insured|deposits?|"
    r"qualif\w+ as a REIT|taxed as|Maryland|Delaware|headquartered|employees)\b",
    re.I,
)


def pick_followup_fact(
    a: Account, opener: str, today: date, hook_url: str = "", rule: str = "", pain_key: str = ""
) -> str | None:
    facts = followup_facts(a, opener, today, hook_url, rule, pain_key)
    return facts[0] if facts else None


def followup_facts(
    a: Account, opener: str, today: date, hook_url: str = "", rule: str = "", pain_key: str = ""
) -> list[str]:
    """A fact the opener didn't use, on the opener's pain: a second signal with the same pain
    first, then the 10-K, then more detail on the hook's own signal; another signal only as a last
    resort (a software hire is no fact for a CFO's reporting question). 'Didn't use' = none of its
    specific details (numbers, places, names other than the firm's own) appear in the opener."""
    display = a.display
    usable = [s for s in order_signals(a.signals, today) if s.geo != NON_US]
    others = [s for s in usable if s.url != hook_url]
    same = [s for s in usable if s.url == hook_url]

    def fits(s: Sig) -> bool:
        return not pain_key or pick_pain(s, rule, a.has_ic)[0] == pain_key

    def facts(s: Sig) -> list[str]:
        return (
            [_sig_fact(display, s)]
            if s.type in (HIRING, LEADER)
            else (s.facts or [_sig_fact(display, s)])
        )

    candidates = [f for s in others if fits(s) for f in facts(s)]
    candidates += [f["fact"] for f in a.firm_facts if not _TRIVIA.search(f["fact"])]
    candidates += [f for s in same for f in s.facts]
    candidates += [f for s in others if not fits(s) for f in facts(s)]
    words = _norm(opener).split()

    def in_opener(detail: str) -> bool:
        # every word of the detail starts a word of the opener: "92.7" matches "$92.7M", and
        # "Opportunistic Credit II" matches "Opportunistic Credit Fund II" (whole words only)
        return all(any(w.startswith(d) for w in words) for d in _norm(detail).split())

    out = []
    for c in dict.fromkeys(candidates):
        own = strip_firm(strip_firm(c, a.name), display)  # the firm's own names are no detail
        details = [t for t in specific_tokens(own, c) if len(_norm(t)) > 2]
        if details and not any(in_opener(t) for t in details):
            out.append(c)
    return out


def step_copy(
    cfg: Config,
    llm: LLM,
    accounts: list[Account],
    today: date,
    pilot: bool,
    placeholder: bool = False,
    checkpoint: str = "copy",
) -> StepStats:
    """`checkpoint`: the label session drafts into its own file, so firms outside the top 25
    never reach the exports."""
    buyers = Checkpoint(cfg, "buyers", BUYER_COLS)
    ck = Checkpoint(cfg, checkpoint, COPY_COLS)
    st = StepStats()
    # Sentence 2s already used in this export (in list order), so no two openers repeat.
    ledger = Ledger()
    order = {a.company_id: i for i, a in enumerate(accounts)}
    for r in sorted(ck.rows.values(), key=lambda r: order.get(r["company_id"], 999)):
        ledger.add(r["opener_best"])
        ledger.add_questions(r["follow_up"])
    todo = []  # (account, buyer key, role, rule, role_start, is placeholder)
    for a in accounts:
        verified = [r for r in buyers.for_company(a.company_id) if r["verified"] == "True"]
        for r in verified:
            todo.append((a, r["apollo_id"], r["title"], r["rule"], r["role_start"], False))
        if not verified and placeholder:
            rule = buyer_rules(a.signals, cfg.buyer_rules, today)[0]
            todo.append((a, "placeholder", rule.titles[0], rule.name, "", True))
    for a, bkey, role, rule, role_start, is_ph in todo[: 1 if pilot else None]:
        key = f"{a.company_id}|{bkey}"
        if ck.has(key):
            st.reused += 1
            continue
        leads, hook, extra = build_leads(a, rule, role, role_start, today)
        if not leads:
            st.skipped.append(f"{a.name}: no signal to lead with")
            continue
        # the brand is what drafts say; the SEC name stays in the source so either form checks
        ctx = CopyContext(
            a.display, _source_text(a, leads, extra) + "\n" + a.name, ledger, a.has_ic
        )
        try:
            res = write_opener(llm, ctx, role, leads, extra)
            new_fact = pick_followup_fact(
                a, res.best.text, today, res.lead.signal_url, rule, res.lead.pain_key
            )
            fu, fu_path, fu_problems = ("", "none: no second fact on file", [])
            if new_fact:
                fu, fu_path, fu_problems = write_followup(
                    llm, ctx, res.best.text, new_fact, role, res.lead.pain_key
                )
        except SpendCapExceeded:
            st.skipped.append(f"{a.name}: spend cap")
            break
        ledger.add(res.best.text)
        ledger.add_questions(fu)
        hook_sig = next((s for s in a.signals if s.url == res.lead.signal_url), None)
        facts = (hook_sig.facts if hook_sig else [])[:2] + [f["fact"] for f in a.firm_facts][:1]
        ck.put(
            key,
            company_id=a.company_id,
            buyer_key=bkey,
            role=role,
            rule=rule,
            placeholder=str(is_ph),
            hook=res.lead.fact,
            hook_version=res.lead.version,
            hook_url=res.lead.signal_url,
            hook_date=res.lead.signal_date,
            pain=res.lead.pain,
            research_facts=" | ".join(facts[:3]),
            opener_best=res.best.text,
            best_version=res.best.version,
            opener_runner_up=res.runner_up.text if res.runner_up else "",
            runner_up_version=res.runner_up.version if res.runner_up else "",
            judge_scores=" | ".join(d.score_text() for d in res.drafts if d.scores),
            judge_quotes=json.dumps({d.version: d.quotes for d in res.drafts if d.quotes}),
            path=res.path,
            problems="; ".join(res.best.problems),
            all_versions=json.dumps(
                [{"v": d.version, "text": d.text, "problems": d.problems} for d in res.drafts]
            ),
            follow_up=fu,
            follow_up_fact=new_fact or "",
            follow_up_path=fu_path,
            follow_up_problems="; ".join(fu_problems),
        )
        st.done += 1
        st.failed_checks += bool(res.best.problems)
        st.log.append(f"{a.name} / {role}: {res.path}")
    return st


def step_polish(cfg: Config, llm: LLM, accounts: list[Account], today: date) -> StepStats:
    """One pass over the room's cards in rank order: a follow-up is re-drafted when its fact is off
    the opener's pain, or it breaks a rule (a repeated or recruiting question, an open seat that
    someone holds, a role or number not in the firm's signals). Good cards are kept as they are."""
    from tripwire import room_check
    from tripwire.publish import room_card

    copy = Checkpoint(cfg, "copy", COPY_COLS)
    st = StepStats()
    ledger = Ledger()
    for a in accounts:
        key, r = next(
            ((k, r) for k, r in copy.rows.items() if r["company_id"] == a.company_id), (None, None)
        )
        if not r:
            continue
        opener = r["opener_best"]
        pain_key = next((k for k, v in PAINS.items() if v == r["pain"]), "")
        leads, _, extra = build_leads(a, r["rule"], r["role"], "", today)
        ctx = CopyContext(
            a.display, _source_text(a, leads, extra) + "\n" + a.name, ledger, a.has_ic
        )
        options = followup_facts(a, opener, today, r["hook_url"], r["rule"], pain_key)
        fact = options[0] if options else None
        old = r["follow_up"]
        why = []
        if fact and fact != r["follow_up_fact"]:
            why.append("a fact on the opener's pain")
        if r["follow_up_path"].startswith("template"):
            why.append("a template: try other facts for a model draft")
        if old:
            why += check_followup(old, opener, r["follow_up_fact"], ctx)
            why += room_check.card_problems(room_card(a, {"follow_up": old}))
        elif fact:
            why.append("no follow-up yet")
        if why and fact:
            try:
                tries = [write_followup(llm, ctx, opener, f, r["role"], pain_key) + (f,)
                         for f in options[:1]]  # fmt: skip
                for f in options[1:3]:  # a fact a model draft can say plainly beats a template
                    if tries[-1][1] == "model":
                        break
                    tries.append(write_followup(llm, ctx, opener, f, r["role"], pain_key) + (f,))
                fu, path, problems, fact = next((t for t in tries if t[1] == "model"), tries[0])
            except SpendCapExceeded:
                st.skipped.append("spend cap")
                break
            fields = {k: v for k, v in r.items() if k != "key"}
            copy.put(key, **{**fields, "follow_up": fu, "follow_up_fact": fact, "follow_up_path": path,
                             "follow_up_problems": "; ".join(problems)})  # fmt: skip
            st.done += 1
            st.log.append(f"{a.display}: follow-up re-drafted ({why[0]}) via {path.split(' (')[0]}")
            old = fu
        else:
            st.reused += 1
        ledger.add(opener)
        ledger.add_questions(old)
    return st


PLAIN_COLS = ["company_id", "role", "opener_before", "opener_plain", "opener_quote",
              "follow_up_before", "follow_up_plain", "follow_up_quote", "action"]  # fmt: skip


def step_plain(cfg: Config, llm: LLM, accounts: list[Account], today: date) -> StepStats:
    """Score every opener and follow-up for "sounds like a real person talking"; re-draft only
    the ones under PLAIN_MIN. The before text is kept in plain.csv for review."""
    copy = Checkpoint(cfg, "copy", COPY_COLS)
    log = Checkpoint(cfg, "plain", PLAIN_COLS)
    by_id = {a.company_id: a for a in accounts}
    st = StepStats()
    for key, r in list(copy.rows.items()):
        if log.has(key):
            st.reused += 1
            continue
        texts = [r["opener_best"]] + ([r["follow_up"]] if r["follow_up"] else [])
        try:
            scores = plain_score(llm, texts)
        except SpendCapExceeded:
            st.skipped.append("spend cap")
            break
        o_score, o_quote = scores[0]
        f_score, f_quote = scores[1] if len(scores) > 1 else (5, "")
        action = "kept"
        a = by_id.get(r["company_id"])
        if a and (o_score < PLAIN_MIN or f_score < PLAIN_MIN):
            leads, _, extra = build_leads(a, r["rule"], r["role"], "", today)
            others = Ledger()
            for k2, r2 in copy.rows.items():
                if k2 != key:
                    others.add(r2["opener_best"])
                    others.add_questions(r2["follow_up"])
            ctx = CopyContext(
                a.display, _source_text(a, leads, extra) + "\n" + a.name, others, a.has_ic
            )
            fields = {k: v for k, v in r.items() if k != "key"}
            done = []
            try:
                if o_score < PLAIN_MIN:
                    new, sc, probs = make_plain(
                        llm, r["opener_best"], o_quote, lambda t, ctx=ctx: check_opener(t, ctx)
                    )
                    if not probs and sc >= PLAIN_MIN:
                        fields["opener_best"] = new
                        done.append(f"opener {o_score}->{sc}")
                    else:
                        done.append(
                            f"opener {o_score}, rewrite rejected ({sc}; {'; '.join(probs)[:80]})"
                        )
                if f_score < PLAIN_MIN and r["follow_up"]:
                    new, sc, probs = make_plain(
                        llm, r["follow_up"], f_quote,
                        lambda t, o=fields["opener_best"], f=r["follow_up_fact"], ctx=ctx: check_followup(t, o, f, ctx),
                    )  # fmt: skip
                    if not probs and sc >= PLAIN_MIN:
                        fields["follow_up"] = new
                        done.append(f"follow-up {f_score}->{sc}")
                    else:
                        done.append(
                            f"follow-up {f_score}, rewrite rejected ({sc}; {'; '.join(probs)[:80]})"
                        )
            except SpendCapExceeded:
                st.skipped.append("spend cap")
                break
            copy.put(key, **fields)
            action = "; ".join(done)
        log.put(key, company_id=r["company_id"], role=r["role"], opener_before=r["opener_best"],
                opener_plain=o_score, opener_quote=o_quote, follow_up_before=r["follow_up"],
                follow_up_plain=f_score, follow_up_quote=f_quote, action=action)  # fmt: skip
        st.done += 1
        st.failed_checks += "rejected" in action
        if action != "kept":
            st.log.append(f"{r['role'][:40]}: {action} (opener {o_score}, follow-up {f_score})")
    return st


# -- export -----------------------------------------------------------------------------------

EXPORT_COLUMNS = [
    "section", "company", "tier", "score", "geography_flag", "signals", "hook", "hook_source_link",
    "hook_date", "pain", "buyer_name", "buyer_title", "buyer_rule_used", "verified_employer",
    "opener_best", "opener_runner_up", "judge_scores", "follow_up_day5", "send_window",
    "hiring_confidence", "buyer_source",
]  # fmt: skip
# Columns that can hold a person's name or words written to a person: gitignored exports only.
PEOPLE_COLUMNS = {
    "buyer_name", "buyer_title", "buyer_rule_used", "verified_employer", "opener_best",
    "opener_runner_up", "judge_scores", "follow_up_day5", "buyer_source",
}  # fmt: skip


def export(
    cfg: Config, accounts: list[Account], out_dir: Path = EXPORTS_DIR
) -> tuple[Path, Path, int]:
    buyers = Checkpoint(cfg, "buyers", BUYER_COLS)
    copy = Checkpoint(cfg, "copy", COPY_COLS)
    rows = []
    for a in accounts:
        base = {
            "section": a.section,
            "company": a.display,
            "tier": a.tier,
            "score": f"{a.score:.1f}",
            "geography_flag": geography_flag(a.signals),
            "signals": "; ".join(
                f"{SIGNAL_LABEL.get(t, t)} +{p:.0f}"
                for t, p in sorted(a.points.items(), key=lambda kv: -kv[1])
            ),
            "send_window": send_window(a.hq_state),
            # low = the strongest job has no posted date and is scored at an assumed age
            "hiring_confidence": a.confidence.get(HIRING, ""),
        }
        people = [r for r in buyers.for_company(a.company_id) if r["verified"] == "True"]
        entries = [(p, copy.rows.get(f"{a.company_id}|{p['apollo_id']}", {})) for p in people]
        if not people:
            entries = [(None, copy.rows.get(f"{a.company_id}|placeholder", {}))]
        for p, c in entries:
            rows.append(
                {
                    **base,
                    "hook": a.rebrand(c.get("hook", "")),
                    "hook_source_link": c.get("hook_url", ""),
                    "hook_date": c.get("hook_date", ""),
                    "pain": c.get("pain", ""),
                    "buyer_name": p["name"] if p else "",
                    "buyer_title": p["title"] if p else (f"{c['role']} (placeholder)" if c else ""),
                    "buyer_rule_used": (p or c or {}).get("rule", ""),
                    "verified_employer": "Y" if p else "N",
                    "opener_best": a.rebrand(c.get("opener_best", "")),
                    "opener_runner_up": a.rebrand(c.get("opener_runner_up", "")),
                    "judge_scores": (
                        f"{c['judge_scores']} | path: {c['path']}" if c.get("path") else ""
                    ),
                    "follow_up_day5": a.rebrand(c.get("follow_up", "")),
                    "buyer_source": (p.get("buyer_source") or "apollo") if p else "",
                }
            )
    out_dir.mkdir(parents=True, exist_ok=True)
    plain = out_dir / f"accounts_{cfg.name}.csv"
    with plain.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=EXPORT_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    # Google Sheets-ready: links become clickable HYPERLINK formulas when imported.
    sheet = out_dir / f"accounts_{cfg.name}_sheet.csv"
    with sheet.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=EXPORT_COLUMNS)
        w.writeheader()
        for r in rows:
            r = dict(r)
            if r["hook_source_link"]:
                r["hook_source_link"] = f'=HYPERLINK("{r["hook_source_link"]}","source")'
            w.writerow(r)
    return plain, sheet, len(rows)


WATCHLIST_LOOKAHEAD = 20  # read this many extra firms so the top N is all US


def prepare(cfg: Config, with_watchlist: bool = False):
    """The top N firms with a US signal, research attached. Firms whose only signals are
    non-US go to a separate watchlist, and the next US firm takes their slot.
    Returns (top N, today) or, with `with_watchlist`, (top N, watchlist, today)."""
    today = date.today()
    n = cfg.output.export_top_n
    accounts = load_accounts(cfg, n + WATCHLIST_LOOKAHEAD)
    attach_research(cfg, accounts)
    non_us = [a for a in accounts if geography_flag(a.signals).startswith("non-US only")]
    top = [a for a in accounts if a not in non_us][:n]
    for a in non_us:
        a.section = "non_us_watchlist"
    watch = [a for a in non_us if a.rank <= max((t.rank for t in top), default=0)]
    if with_watchlist:
        return top, watch, today
    return top, today
