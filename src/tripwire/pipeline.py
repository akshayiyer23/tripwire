"""The ordered pipeline: universe -> enrich -> hiring -> dbt. Each build stage adds a step."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from rich.console import Console
from rich.table import Table

from tripwire import clay_signals, db
from tripwire.config import Config, normalize_name
from tripwire.dbt_runner import run_dbt
from tripwire.events import EventCollector, leader_matches
from tripwire.fit import resolve_override
from tripwire.hiring import HiringWaterfall, ImportedHiring, match_keywords
from tripwire.http import HttpClient
from tripwire.llm.client import LLM
from tripwire.models import Company, HiringResult, Posting
from tripwire.money import REDEPLOY_MIN_USD, largest_amount
from tripwire.robots import Robots
from tripwire.settings import CACHE_DIR, DB_PATH, get_settings
from tripwire.sources.careers import CareersFinder
from tripwire.sources.domains import resolve_domains
from tripwire.sources.edgar_10k import fetch_10k_facts, is_commercial_lender, lending_counts
from tripwire.sources.edgar_universe import UniverseResult, build_universe
from tripwire.sources.job_boards import BoardReader
from tripwire.spend import SpendGuard

console = Console()
IMPORT_FRESH_DAYS = 8  # Clay runs weekly; a result is reused for up to 8 days


@dataclass
class RunContext:
    config: Config
    pilot: bool
    dry_run: bool
    offline: bool
    rate_limits: dict[str, float] | None = None  # {} = 1 request / second everywhere
    run_id: str = field(default_factory=lambda: datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    started: float = field(default_factory=time.monotonic)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        settings = get_settings()
        self.http = HttpClient(CACHE_DIR, settings.sec_user_agent(), offline=self.offline,
                               rate_limits=self.rate_limits)  # fmt: skip
        self.spend = SpendGuard(self.config.caps)
        key = settings.anthropic_api_key
        self.llm = (
            LLM(self.spend, CACHE_DIR, key, offline=self.offline) if key or self.offline else None
        )
        self.hiring_results: list[HiringResult] = []
        self.event_errors: dict[str, int] = {}
        self.newsroom_status: dict[
            str, str
        ] = {}  # company key -> read | not_found | no_domain | error


def company_rows(ctx: RunContext, companies: list[Company]) -> list[tuple]:
    return [
        (
            ctx.run_id,
            ctx.config.name,
            c.source,
            c.source_url,
            c.name,
            c.domain,
            c.company_type,
            c.employees,
            c.hq_state,
            c.ticker,
            c.cik,
            c.sic,
            c.is_pilot,
            c.domain_via,
            c.domain_evidence,
            c.employees_source,
            c.externally_managed,
            c.manager_name,
            c.manager_evidence,
            c.business_focus,
            c.fit_override,
        )  # fmt: skip
        for c in companies
    ]


# -- steps ------------------------------------------------------------------


def step_universe(ctx: RunContext) -> UniverseResult:
    u = build_universe(ctx.config, ctx.http, pilot=ctx.pilot)
    if not ctx.pilot:  # firms `tripwire discover` accepted stay in the universe from then on
        from tripwire.discovery import accepted_companies
        from tripwire.sources.edgar_universe import is_excluded

        have = {c.cik for c in u.companies if c.cik} | {
            (c.domain or "").lower() for c in u.companies
        }
        names = {normalize_name(c.name) for c in u.companies}
        from tripwire.sources.edgar_universe import fetch_tickers

        tickers = {cik: v["ticker"] for cik, v in fetch_tickers(ctx.http).items()}
        found = accepted_companies(ctx.config)
        for c in found:  # a ticker lets the exclude list match a listed firm
            c.ticker = c.ticker or tickers.get(c.cik or "")
        new = [c for c in found
               if not ((c.cik and c.cik in have) or (c.domain and c.domain.lower() in have)
                       or normalize_name(c.name) in names)
               and not is_excluded(c, ctx.config.universe.exclude)]  # fmt: skip
        u.companies += new
        u.stats["discovered"] = len(new)
    return u


def step_enrich(ctx: RunContext, companies: list[Company]) -> dict[str, int]:
    """Domains (overrides -> 8-K/Wikidata) and 10-K facts (employees, external management)."""
    con = db.connect(DB_PATH)
    try:
        over = db.overrides(con, ctx.config.name)
    finally:
        con.close()
    for c in companies:
        if c.domain and not c.domain_via:
            c.domain_via = "seed"
        if c.employees is not None and not c.employees_source:
            c.employees_source = "seed"
        if not c.domain and (c.key, "domain") in over:
            c.domain, c.domain_via, c.domain_evidence = over[(c.key, "domain")]
        if (c.key, "ats_board") in over:
            c.ats_board = over[(c.key, "ats_board")][0]
        if c.employees is None and (c.key, "employees") in over:
            value, via, evidence = over[(c.key, "employees")]
            c.employees, c.employees_source = int(value), evidence or via

    found = resolve_domains(ctx.http, companies)

    public = [c for c in companies if c.cik]
    with ThreadPoolExecutor(6) as pool:
        facts = list(pool.map(lambda c: fetch_10k_facts(ctx.http, c.cik, CACHE_DIR), public))
    for c, f in zip(public, facts, strict=True):
        if f.externally_managed:
            c.externally_managed = True
            c.manager_name, c.manager_evidence = f.manager_name, f.filing_url
        if c.employees is None and f.employees is not None:
            c.employees, c.employees_source = f.employees, f.filing_url
        lender = bool(f.filing_url) and is_commercial_lender(
            f.commercial_hits,
            f.cre_hits,
            lambda u=f.filing_url: lending_counts(ctx.http, u, CACHE_DIR),
        )
        c.business_focus = f.business_focus or ("commercial_mortgage" if lender else None)
    for c in companies:
        c.fit_override = resolve_override(c, ctx.config.fit.overrides)
    return {
        "domains_found": found,
        "with_domain": sum(1 for c in companies if c.domain),
        "externally_managed": sum(1 for c in companies if c.externally_managed and not c.employees),
        "with_employees": sum(1 for c in companies if c.employees is not None),
        "residential_mortgage": sum(
            1 for c in companies if c.business_focus == "residential_mortgage"
        ),
    }


def load_imported(ctx: RunContext) -> dict[str, ImportedHiring]:
    """Latest fresh Clay/Apollo result per company."""
    con = db.connect(DB_PATH)
    try:
        heads = con.execute(
            f"""select company_key, source, import_id, checked, imported_at from (
                    select *, row_number() over (partition by company_key order by imported_at desc) rn
                    from bronze.raw_imported_hiring
                    where config_name = ? and imported_at > now() - interval {IMPORT_FRESH_DAYS} day)
                where rn = 1""",
            [ctx.config.name],
        ).fetchall()
        out: dict[str, ImportedHiring] = {}
        for key, source, import_id, checked, imported_at in heads:
            rows = con.execute(
                "select title, url, posted_at, via_label, location from bronze.raw_imported_postings "
                "where import_id = ? and company_key = ?",
                [import_id, key],
            ).fetchall()
            postings = [
                Posting(t, u, u, p.isoformat() if p else None, loc) for t, u, p, _, loc in rows
            ]
            out[key] = ImportedHiring(source, postings, bool(checked), str(imported_at))
        return out
    finally:
        con.close()


def step_hiring(ctx: RunContext, companies: list[Company]) -> list[HiringResult]:
    robots = Robots(ctx.http)
    waterfall = HiringWaterfall(
        CareersFinder(ctx.http, robots), BoardReader(ctx.http, robots), ctx.llm, load_imported(ctx)
    )
    results = waterfall.run(companies)
    keywords = ctx.config.signals.hiring.keywords
    exclude = ctx.config.signals.hiring.exclude_phrases
    hiring_rows, posting_rows = [], []
    for c, r in zip(companies, results, strict=True):
        matching = 0
        for p in r.postings:
            matched = match_keywords(p.title, keywords, exclude)
            matching += bool(matched)
            via = (
                "via Google Jobs"
                if r.source == "clay"
                and p.url
                and any(h in p.url for h in ("linkedin.com", "indeed.com"))
                else None
            )
            posting_rows.append((
                ctx.run_id, ctx.config.name, c.key, p.title, p.url, p.source_url, r.source or "", r.layer,
                p.posted_at, p.location, ",".join(matched) or None, via, p.department,
            ))  # fmt: skip
        hiring_rows.append((
            ctx.run_id, ctx.config.name, c.key, c.name, r.status, r.layer, r.source, r.board_url,
            r.careers_url, r.reason, ",".join(r.detected) or None, len(r.postings), matching, r.note,
        ))  # fmt: skip
    # A board found by scanning the firm's site is saved, so the next run reads it directly (and a
    # homepage that blocks cloud IPs no longer hides a board we already know works).
    boards = [
        (ctx.config.name, c.key, "ats_board", r.ats_board, "scan", r.board_url)
        for c, r in zip(companies, results, strict=True)
        if r.status == "checked" and r.ats_board and r.ats_board != c.ats_board
    ]
    con = db.connect(DB_PATH)
    try:
        db.insert(con, "bronze.raw_hiring_checks", db.HIRING_COLUMNS, hiring_rows)
        db.insert(con, "bronze.raw_job_postings", db.POSTING_COLUMNS, posting_rows)
        db.insert(con, "bronze.raw_overrides", db.OVERRIDE_COLUMNS, boards)
    finally:
        con.close()
    ctx.hiring_results = results
    return results


def event_weight(e, today: date) -> tuple[str, float]:
    """(label, weight factor) under the same rules as the Clay import:
    a sale of $100M+ is capital to redeploy at half weight; a leader change that takes effect
    more than 30 days out counts half."""
    if e.item_kind == "form_d_single_asset":
        return e.label, 0.5  # one property's raise: a deal, not a fund
    if e.label == "disposition":
        if largest_amount(e.summary, e.headline) >= REDEPLOY_MIN_USD:
            return "capital_redeploy", 0.5
        return e.label, 1.0
    if e.label == "new_leader" and e.event_date:
        eff = clay_signals.effective_date(e.summary or "", date.fromisoformat(e.event_date[:10]))
        if eff and (eff - today).days > clay_signals.FUTURE_EFFECTIVE_DAYS:
            return e.label, 0.5
    return e.label, 1.0


def step_events(ctx: RunContext, companies: list[Company]) -> dict:
    collector = EventCollector(ctx.config, ctx.http, ctx.llm)
    events = collector.run(companies)
    titles = ctx.config.signals.new_leader.titles
    rows = []
    for e in events:
        label, weight = event_weight(e, datetime.now(UTC).date())
        rows.append(
            (
                ctx.run_id, ctx.config.name, e.company_key, e.source, e.item_kind, e.headline,
                e.source_url, e.event_date, label, e.leader_title,
                leader_matches(e.leader_title, titles), e.about_company, e.classifier, e.summary,
                e.detail, weight,
            )
        )  # fmt: skip
    con = db.connect(DB_PATH)
    try:
        db.insert(con, "bronze.raw_events", db.EVENT_COLUMNS + ("weight_factor",), rows)
    finally:
        con.close()
    ctx.event_errors = {k: n for k, n in collector.errors.items() if n}
    ctx.newsroom_status = dict(collector.newsroom)
    counts = {**collector.errors, **collector.dropped}
    return {"events": len(events), **{f"events_{k}": v for k, v in counts.items()}}


def write_companies(ctx: RunContext, companies: list[Company]) -> None:
    con = db.connect(DB_PATH)
    try:
        db.replace_companies(con, ctx.config.name, company_rows(ctx, companies))
        db.upsert_config(con, ctx.config)
    finally:
        con.close()


def run(
    ctx: RunContext, *, with_hiring: bool = True, with_events: bool = True, with_dbt: bool = True
) -> UniverseResult:
    status, notes = "success", ""
    universe = UniverseResult(companies=[])
    con = db.connect(DB_PATH)
    try:
        db.record_run(
            con,
            {
                "run_id": ctx.run_id,
                "config_name": ctx.config.name,
                "mode": "pilot" if ctx.pilot else "full",
                "dry_run": ctx.dry_run,
                "started_at": ctx.started_at.replace(tzinfo=None),
                "status": "running",
            },
        )
    finally:
        con.close()
    try:
        universe = step_universe(ctx)
        universe.stats.update(step_enrich(ctx, universe.companies))
        write_companies(ctx, universe.companies)
        if with_hiring:
            step_hiring(ctx, universe.companies)
        if with_events:
            universe.stats.update(step_events(ctx, universe.companies))
        if with_dbt:
            run_dbt("build", ctx.config.name)
    except Exception as exc:
        status, notes = "failed", f"{type(exc).__name__}: {exc}"
        raise
    finally:
        finish(ctx, universe, status, notes)
    return universe


def finish(ctx: RunContext, universe: UniverseResult, status: str, notes: str) -> None:
    runtime = time.monotonic() - ctx.started
    calls = sum(ctx.http.network_calls.values())
    hits = sum(ctx.http.cache_hits.values())
    con = db.connect(DB_PATH)
    try:
        db.record_run(
            con,
            {
                "run_id": ctx.run_id,
                "config_name": ctx.config.name,
                "mode": "pilot" if ctx.pilot else "full",
                "dry_run": ctx.dry_run,
                "started_at": ctx.started_at.replace(tzinfo=None),
                "finished_at": datetime.now(UTC).replace(tzinfo=None),
                "runtime_s": round(runtime, 2),
                "n_companies": len(universe.companies),
                "n_excluded": len(universe.excluded),
                "http_calls": calls,
                "cache_hits": hits,
                "claude_usd": round(ctx.spend.claude_usd, 4),
                "apollo_calls": ctx.spend.apollo_people_calls + ctx.spend.apollo_jobs_calls,
                "status": status,
                "notes": notes[:500],
            },
        )
    finally:
        con.close()
    ctx.http.close()
    print_run_summary(ctx, runtime, status)


def print_run_summary(ctx: RunContext, runtime: float, status: str) -> None:
    t = Table(title=f"Run {ctx.run_id} · {ctx.config.name} · {status}", show_lines=False)
    t.add_column("Item")
    t.add_column("Used", justify="right")
    t.add_column("Cap", justify="right")
    t.add_column("Cost", justify="right")
    sources = sorted(set(ctx.http.network_calls) | set(ctx.http.cache_hits))
    for s in sources:
        t.add_row(
            f"HTTP · {s}",
            f"{ctx.http.network_calls[s]} calls / {ctx.http.cache_hits[s]} cached",
            "-",
            "$0.00",
        )
    caps, sp = ctx.config.caps, ctx.spend
    llm_hits = ctx.llm.cache_hits if ctx.llm else 0
    for label, bucket, cap in (
        ("Claude Haiku · careers pages", "careers_haiku", caps.careers_haiku_usd),
        ("Claude Haiku · events", "events_haiku", caps.events_haiku_usd),
    ):
        spent = sp.claude_by_bucket[bucket]
        t.add_row(label, f"${spent:.4f}", f"${cap:.2f}", f"${spent:.4f}")
    t.add_row(
        "Claude (all)",
        f"{sp.claude_calls} calls, {llm_hits} cached · "
        f"{sp.claude_input_tokens:,} in / {sp.claude_output_tokens:,} out tokens",
        f"${caps.claude_usd:.2f}",
        f"${sp.claude_usd:.4f}",
    )
    t.add_row(
        "Apollo people",
        str(sp.apollo_people_calls),
        str(caps.apollo_people_calls),
        "$0.00 (no email reveals)",
    )
    t.add_row("Apollo jobs", str(sp.apollo_jobs_calls), str(caps.apollo_jobs_calls), "-")
    t.add_row("Runtime", f"{runtime:.1f}s", "-", "-")
    t.add_row("[bold]Total cost[/bold]", "", "", f"[bold]${sp.claude_usd:.4f}[/bold]")
    console.print(t)
