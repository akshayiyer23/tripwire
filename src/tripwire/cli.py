"""Command line: `uv run tripwire --help`."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from tripwire.config import load_config
from tripwire.pipeline import RunContext, run

app = typer.Typer(
    add_completion=False, help="tripwire: which accounts to call this morning, and why."
)
console = Console()

ConfigOpt = typer.Option("example", "--config", "-c", help="Config name in config/ (e.g. example)")
PilotOpt = typer.Option(False, "--pilot", help="Only the first N companies (output.pilot_size)")
DryOpt = typer.Option(True, "--dry-run/--live", help="Dry run never posts to Slack or a CRM")
OfflineOpt = typer.Option(False, "--offline", help="Use only cached responses; no network")


@app.command()
def universe(
    config: str = ConfigOpt,
    pilot: bool = PilotOpt,
    offline: bool = OfflineOpt,
    show: int = typer.Option(25, help="How many companies to print"),
) -> None:
    """Build the company universe (EDGAR + seed CSV + domains + 10-K facts) into DuckDB."""
    cfg = load_config(config)
    ctx = RunContext(cfg, pilot=pilot, dry_run=True, offline=offline)
    result = run(ctx, with_hiring=False, with_dbt=False)
    _print_companies(result.companies, show)
    _print_stats(result.stats, [c.name for c in result.excluded])


@app.command(name="run")
def run_cmd(
    config: str = ConfigOpt,
    pilot: bool = PilotOpt,
    dry_run: bool = DryOpt,
    offline: bool = OfflineOpt,
    claude_cap: float = typer.Option(None, help="Claude $ cap for this run (CI uses 0.10)"),
) -> None:
    """Full pipeline: sources -> bronze -> dbt (silver/gold) -> outputs."""
    cfg = load_config(config)
    if claude_cap is not None:  # every sub-cap shrinks with it; Apollo is never used by a run
        cfg.caps.claude_usd = claude_cap
        for f in ("careers_haiku_usd", "events_haiku_usd", "research_haiku_usd", "copy_haiku_usd",
                  "discovery_haiku_usd"):  # fmt: skip
            setattr(cfg.caps, f, min(getattr(cfg.caps, f), claude_cap))
    ctx = RunContext(cfg, pilot=pilot, dry_run=dry_run, offline=offline)
    result = run(ctx)
    _print_stats(result.stats, [c.name for c in result.excluded])
    _print_coverage(cfg)


@app.command()
def coverage(
    config: str = ConfigOpt,
    top: int = typer.Option(80, help="Also report coverage for the top N firms by fit"),
    save: bool = typer.Option(True, help="Write data/exports/coverage_<config>.md (gitignored)"),
) -> None:
    """Hiring coverage per waterfall layer, plus every unchecked firm and why."""
    from tripwire.coverage import load_rows, report_markdown
    from tripwire.settings import EXPORTS_DIR

    cfg = load_config(config)
    md = report_markdown(cfg, load_rows(cfg), top_n=top)
    console.print(Markdown(md))
    if save:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPORTS_DIR / f"coverage_{cfg.name}.md"
        path.write_text(md, encoding="utf-8")
        console.print(f"[dim]saved {path}[/dim]")


@app.command()
def signals(
    config: str = ConfigOpt,
    save: bool = typer.Option(True, help="Write data/exports/signals_<config>.md (gitignored)"),
) -> None:
    """Stage 3 events and the buying signals they produced, with sources."""
    from tripwire import db
    from tripwire.settings import DB_PATH, EXPORTS_DIR

    cfg = load_config(config)
    con = db.connect(DB_PATH)
    try:
        by = con.execute(
            "select source, label, count(*) from silver.stg_events where config_name = ? "
            "group by all order by 1, 3 desc",
            [cfg.name],
        ).fetchall()
        rows = con.execute(
            """select c.name, s.signal_type, s.signal_subtype, s.signal_date, s.source, s.headline,
                      s.leader_title, s.source_url
               from silver.stg_event_signals s
               join silver.stg_companies c using (company_id)
               where s.config_name = ? order by s.signal_date desc""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    lines = [
        f"# Event signals · {cfg.name}",
        "",
        "## Events by source and label",
        "",
        "| Source | Label | Events |",
        "|---|---|---|",
    ]
    lines += [f"| {a} | {b} | {n} |" for a, b, n in by]
    firms = len({r[0] for r in rows})
    lines += [
        "",
        f"## Signals ({len(rows)} across {firms} firms)",
        "",
        "| Date | Firm | Type | Source | What happened |",
        "|---|---|---|---|---|",
    ]
    for name, stype, sub, d, src, headline, title, url in rows:
        what = (f"New {title}" if stype == "new_leader" else headline or sub).replace("|", "/")[
            :140
        ]
        lines.append(f"| {d} | {name} | {sub} | [{src}]({url}) | {what} |")
    md = "\n".join(lines) + "\n"
    console.print(Markdown(md))
    if save:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        (EXPORTS_DIR / f"signals_{cfg.name}.md").write_text(md, encoding="utf-8")


@app.command()
def prospects(
    config: str = ConfigOpt,
    pilot: bool = typer.Option(False, "--pilot", help="Paid steps run on 1 firm / 1 buyer only"),
    steps: str = typer.Option("research,buyers,copy,export", help="Comma-separated steps to run"),
    firms: str = typer.Option(None, help="Only these firms (comma-separated, part of the name)"),
    placeholder: bool = typer.Option(
        False,
        "--placeholder",
        help="Draft for the title the buyer rule picks when no verified buyer exists (labeled)",
    ),
    apollo_cap: int = typer.Option(None, help="Apollo credits for this run only (pilot: max 2)"),
) -> None:
    """Stage 5: research, buyers (Apollo), opener + follow-up drafts, export. Sends nothing."""
    from tripwire import prospects as pr
    from tripwire.http import HttpClient
    from tripwire.llm.client import LLM
    from tripwire.settings import CACHE_DIR, get_settings
    from tripwire.spend import SpendGuard

    cfg = load_config(config)
    if apollo_cap is not None:
        cfg.caps.apollo_people_calls = apollo_cap
    if pilot:
        cfg.caps.apollo_people_calls = min(cfg.caps.apollo_people_calls, 2)
    settings = get_settings()
    spend = SpendGuard(cfg.caps)
    llm = LLM(spend, CACHE_DIR, settings.anthropic_api_key)
    http = HttpClient(CACHE_DIR, settings.sec_user_agent())
    accounts, watchlist, today = pr.prepare(cfg, with_watchlist=True)
    work = accounts
    if firms:
        names = [f.strip().lower() for f in firms.split(",") if f.strip()]
        work = [a for a in accounts if any(n in a.name.lower() for n in names)]
    wanted = [x.strip() for x in steps.split(",")]

    def show(name: str, st) -> None:
        console.print(
            f"{name}: {st.done} done, {st.reused} reused from checkpoint, "
            f"{st.failed_checks} dropped by checks {st.skipped or ''}"
        )
        for line in st.log:
            console.print(f"  {line}")

    if "research" in wanted:
        show("research", pr.step_research(cfg, llm, http, work, today, pilot))
        accounts = pr.us_first(accounts, lambda a: a.signals)
    if "buyers" in wanted:
        if not settings.apollo_api_key:
            console.print("[yellow]buyers: skipped, APOLLO_API_KEY is not set in .env[/yellow]")
        else:
            positions = {a.company_id: i for i, a in enumerate(accounts)}
            st = pr.step_buyers(
                cfg, http, spend, settings.apollo_api_key, work, today, pilot, positions
            )
            show("buyers", st)
    if "polish" in wanted:
        show("polish", pr.step_polish(cfg, llm, work, today))
    if "plain" in wanted:
        show("plain words", pr.step_plain(cfg, llm, work, today))
    if "copy" in wanted:
        show("copy", pr.step_copy(cfg, llm, work, today, pilot, placeholder))
    if "export" in wanted:
        plain, sheet, n = pr.export(cfg, accounts + watchlist)
        console.print(f"export: {n} rows -> {plain} and {sheet} (gitignored; contains people)")
    by_bucket = ", ".join(f"{k} ${v:.4f}" for k, v in spend.claude_by_bucket.items())
    console.print(
        f"Cost: Claude ${spend.claude_usd:.4f} ({spend.claude_calls} calls; {by_bucket or 'all cached'}), "
        f"Apollo {spend.apollo_people_calls} credits used, "
        f"{cfg.caps.apollo_people_calls - spend.apollo_people_calls} left in this run's cap"
    )


@app.command(name="clay:export-hiring")
def clay_export(
    config: str = ConfigOpt,
    top: int = typer.Option(80, help="Top N unchecked firms by fit"),
    all_firms: bool = typer.Option(False, "--all", help="Export every unchecked firm"),
) -> None:
    """Write still-unchecked firms to a CSV for a Clay table (see docs/clay-hiring.md)."""
    from tripwire.clay import export_hiring

    cfg = load_config(config)
    path, n, need_domain = export_hiring(cfg, top_n=None if all_firms else top)
    console.print(f"Wrote [bold]{n}[/bold] firms ({need_domain} need a domain) to {path}")
    low, high = n * 1 + need_domain, n * 4 + need_domain * 2
    console.print(
        f"Estimated Clay credits for this file: [bold]{low}–{high}[/bold] "
        "(see docs/clay-hiring.md → 'Estimate credits before you run')."
    )


@app.command(name="clay:import-hiring")
def clay_import(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, help="CSV exported from Clay"),
    config: str = ConfigOpt,
) -> None:
    """Load hiring results (and any domains / employee counts) exported from Clay."""
    from tripwire.clay import import_hiring

    cfg = load_config(config)
    s = import_hiring(cfg, file)
    console.print(
        f"Imported {s.companies} firms: {s.checked} checked, {s.jobs} jobs "
        f"({s.jobs_dropped_no_link} dropped for having no link), {s.domains} domains, "
        f"{s.employee_counts} employee counts. Unknown rows skipped: {s.unknown_keys}."
    )
    console.print("Run `tripwire run` to fold these into the waterfall (layer 5).")


@app.command(name="clay:import")
def clay_import_signals(
    file: Path = typer.Argument(
        Path("data/imports/clay_signals.csv"), exists=True, dir_okay=False, help="Clay export"
    ),
    config: str = ConfigOpt,
) -> None:
    """Import Clay's jobs, news and job-board URLs as signals (source=clay). Every drop is logged."""
    from collections import Counter

    from tripwire.clay_signals import import_signals

    cfg = load_config(config)
    s = import_signals(cfg, file)
    console.print(
        f"{s.rows} rows, {s.firms_matched} matched firms. Hiring: {s.jobs_kept} corporate-role "
        f"jobs added ({s.jobs_low_confidence} with no posted date, low confidence)."
    )
    console.print(
        f"News: {dict(s.events_kept)} kept ({s.events_half_weight} at half weight, "
        f"{s.events_merged_away} merged into deal-activity signals)."
    )
    console.print(f"Job boards saved: {len(s.boards_saved)}; domains saved: {s.domains_saved}.")
    notes = sum(kind == "job notes" for _, kind, _, _ in s.dropped)
    reasons = Counter(
        (kind, why.split(":")[0].split(" (")[0])
        for _, kind, _, why in s.dropped
        if kind != "job notes"
    )
    for (kind, why), n in reasons.most_common():
        console.print(f"  {kind}: {n} x {why}")
    console.print(f"  logged: {notes} Claygent notes for firms where it listed no jobs")
    console.print(f"Every dropped row with its reason: {s.log_path} (gitignored)")
    console.print("Run `tripwire run` to read the saved boards and re-score.")


@app.command()
def feedback(
    company: str = typer.Argument(..., help="Firm name (or part of it) or ticker"),
    verdict: str = typer.Argument(..., help="accept or dismiss"),
    reason: str = typer.Argument("", help="Why (optional)"),
    config: str = ConfigOpt,
) -> None:
    """Record your verdict on an account (the latest verdict per firm counts)."""
    from tripwire.feedback import FeedbackError, record

    try:
        name = record(load_config(config), company, verdict, reason)
    except FeedbackError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"Recorded: {verdict} {name}" + (f" ({reason})" if reason else ""))


@app.command(name="feedback:template")
def feedback_template(config: str = ConfigOpt) -> None:
    """Write the current top 25 as a CSV to label (data/labels/, gitignored)."""
    from tripwire import prospects as pr
    from tripwire.feedback import template

    cfg = load_config(config)
    top, _ = pr.prepare(cfg)
    console.print(f"Fill in verdict (accept / dismiss) and reason: {template(cfg, top)}")
    console.print("Then: tripwire feedback:import <file> --config " + cfg.name)


@app.command(name="feedback:import")
def feedback_import(
    file: Path = typer.Argument(..., exists=True, dir_okay=False), config: str = ConfigOpt
) -> None:
    """Import verdicts from a CSV with columns company, verdict, reason."""
    from tripwire.dbt_runner import run_dbt
    from tripwire.feedback import import_csv

    cfg = load_config(config)
    ok, errors = import_csv(cfg, file)
    for e in errors:
        console.print(f"[yellow]{e}[/yellow]")
    run_dbt("run", cfg.name, select="feedback_stats")
    console.print(f"Imported {ok} verdicts ({len(errors)} skipped).")


@app.command(name="events:recheck-leaders")
def recheck_leaders() -> None:
    """Relabel stored leader events that were reappointments (reads cached sources). Then rebuild."""
    from tripwire.http import HttpClient
    from tripwire.leaders import recheck_stored
    from tripwire.settings import CACHE_DIR, get_settings

    changed = recheck_stored(HttpClient(CACHE_DIR, get_settings().sec_user_agent()))
    for key, title, url in changed:
        console.print(f"  reappointment: {key} {title} {url}")
    console.print(f"{len(changed)} leader events relabeled as reappointments.")


@app.command(name="db:clean-text")
def db_clean_text() -> None:
    """One-time: plain spaces for non-breaking ones in stored text (new rows are cleaned on insert)."""
    from tripwire import db
    from tripwire.settings import DB_PATH

    con = db.connect(DB_PATH)
    try:
        console.print(f"{db.clean_stored_text(con)} stored values cleaned.")
    finally:
        con.close()


@app.command()
def discover(
    config: str = ConfigOpt,
    days: int = typer.Option(7, help="Look back this many days (90 for a backfill)"),
    signals: bool = typer.Option(True, help="Run the signal stack on newly accepted firms"),
) -> None:
    """Find US CRE firms not in the universe (Form D, 8-K, newswires); score the ones that fit."""
    from datetime import UTC, datetime

    from tripwire import db
    from tripwire import discovery as dv
    from tripwire.dbt_runner import run_dbt
    from tripwire.pipeline import RunContext, step_enrich, step_events, step_hiring
    from tripwire.settings import DB_PATH

    cfg = load_config(config)
    ctx = RunContext(cfg, pilot=False, dry_run=False, offline=False, rate_limits={},
                     run_id=f"discovery-{datetime.now(UTC):%Y%m%dT%H%M%SZ}")  # fmt: skip
    today = datetime.now(UTC).date()
    wires = dv.wire_vehicles(ctx.http, ctx.llm, cfg, today, days)
    f = dv.discover(cfg, ctx.http, ctx.llm, today, days, wires)
    dv.save(cfg, ctx.run_id, f)
    dv.save_funnel(cfg, ctx.run_id, f, today, days)
    console.print(f"Candidates: {f.candidates} ({dict(f.by_source)})")
    console.print(f"After dedupe: {f.after_dedupe} new firms ({f.known} sponsors already known, "
                  f"{f.excluded} on the exclude list)")  # fmt: skip
    console.print(f"Fit: {f.accepted} accepted, {f.review} to review, {f.rejected} rejected "
                  f"({f.rule_rejected} by rule), {f.deferred} deferred")  # fmt: skip
    for host, url in f.timed_out.items():
        console.print(f"[yellow]  skipped (timed out or unreachable): {host} {url}[/yellow]")
    new = [
        c
        for c in dv.accepted_companies(cfg)
        if c.name in {x.name for x in f.found if x.status == "accepted"}
    ]
    if signals and new:
        con = db.connect(DB_PATH)
        try:
            db.record_run(con, {"run_id": ctx.run_id, "config_name": cfg.name, "mode": "discovery",
                                "dry_run": False, "started_at": ctx.started_at.replace(tzinfo=None),
                                "status": "running"})  # fmt: skip
        finally:
            con.close()
        step_enrich(ctx, new)
        from tripwire.pipeline import company_rows

        con = db.connect(DB_PATH)
        try:
            db.insert(con, "bronze.raw_companies", db.COMPANY_COLUMNS, company_rows(ctx, new))
        finally:
            con.close()
        step_hiring(ctx, new)
        step_events(ctx, new)
        con = db.connect(DB_PATH)
        try:
            db.record_run(con, {"run_id": ctx.run_id, "config_name": cfg.name, "mode": "discovery",
                                "status": "success", "n_companies": len(new),
                                "started_at": ctx.started_at.replace(tzinfo=None),
                                "claude_usd": round(ctx.spend.claude_usd, 4)})  # fmt: skip
        finally:
            con.close()
        run_dbt("build", cfg.name)
    console.print(f"Cost: Claude ${ctx.spend.claude_usd:.4f} ({ctx.spend.claude_calls} calls), "
                  f"Apollo 0, HTTP {sum(ctx.http.network_calls.values())} calls "
                  f"({sum(ctx.http.cache_hits.values())} cached)")  # fmt: skip


@app.command()
def lookup(
    company: str = typer.Argument(..., help="Company name or ticker"),
    domain: str = typer.Option(None, help="The company's website domain, if you know it"),
    config: str = ConfigOpt,
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output"),
    fresh: bool = typer.Option(False, help="Ignore a cached result (cached for 7 days)"),
    public: bool = typer.Option(
        False, help="The website's lookup: don't apply the exclude list or mention it"
    ),
    progress: bool = typer.Option(False, help="Print each step as a JSON line on stderr"),
) -> None:
    """Any company in, a verdict out: PURSUE NOW / WATCH / NOT A FIT. Never uses Apollo."""
    from tripwire import lookup as lk

    lk.PROGRESS = progress
    r = lk.lookup(load_config(config), company, domain, fresh, public)
    if as_json:
        print(r.to_json())
    else:
        console.print(lk.render(r), highlight=False)


@app.command(name="lookups:run-daily")
def lookups_run_daily(limit: int = typer.Option(10, help="At most this many per run")) -> None:
    """Run the website's lookups queued for the daily job (public mode, never Apollo)."""
    from tripwire.lookup_jobs import run_daily_queue

    done, failed = run_daily_queue(limit)
    console.print(f"Queued lookups: {done} done, {failed} failed.")


@app.command(name="discover:rejudge")
def discover_rejudge(config: str = ConfigOpt) -> None:
    """Today's discovery rules on firms already accepted: rename from their funds' filings, and move
    vehicles, single-property, lender, farmland and non-US entries out. Then rebuild the universe."""
    from tripwire.discovery import rejudge

    for old, status, shown, why in rejudge(load_config(config)):
        console.print(
            f"{old!r}: {status}" + (f" -> {shown!r}" if status == "renamed" else f" ({why})")
        )


@app.command(name="discover:reset")
def discover_reset(config: str = ConfigOpt) -> None:
    """Forget all discovered firms (to re-judge them under new rules) and rebuild dbt."""
    from tripwire import discovery as dv
    from tripwire.dbt_runner import run_dbt

    cfg = load_config(config)
    gone = dv.reset(cfg)
    run_dbt("build", cfg.name)
    console.print(
        "Removed: "
        + ", ".join(f"{t} {n}" for t, n in gone.items())
        + ". Now run tripwire discover."
    )


@app.command()
def publish(
    config: str = ConfigOpt,
    private: bool = typer.Option(
        False, "--private", help="The room's tables (titles, drafts, review queue)"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Write the payload to data/exports/publish_preview/"
    ),
) -> None:
    """Publish the scored output to Supabase for the site (public: companies and signals only)."""
    from tripwire import publish as pb

    cfg = load_config(config)
    p = pb.build_private(cfg) if private else pb.build_public(cfg)
    if not private:
        # the config's name and the draft openers must never reach a public table (buyer titles
        # are generic, "Chief Financial Officer", so they're checked as columns, not as strings)
        drafts = pb.build_private(cfg).tables["room_accounts"]
        pb.check_public(p.tables, [cfg.name] + [d["opener"] for d in drafts if d["opener"]])
    counts = ", ".join(f"{t} {n}" for t, n in p.counts().items())
    if dry_run:
        console.print(
            f"Dry run ({'private' if private else 'public'}): {counts} -> {pb.preview(p, private)}"
        )
        return
    pb.push(p, private)
    console.print(f"Published ({'private' if private else 'public'}): {counts}")


@app.command(name="publish:verify")
def publish_verify() -> None:
    """Check what the browser's publishable key can do (read public; nothing private; no writes)."""
    from tripwire import publish as pb
    from tripwire.settings import get_settings

    s = get_settings()
    if not s.supabase_url or not s.supabase_publishable_key:
        raise typer.BadParameter("set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY in .env")
    results = pb.verify_access(s.supabase_url, s.supabase_publishable_key)
    for check, outcome in results.items():
        console.print(f"  {check}: {outcome}")
    bad = [c for c, o in results.items() if o.startswith(("LEAKED", "ALLOWED", "FAILED"))]
    if bad:
        raise typer.Exit(1)


@app.command(name="snapshot:push")
def snapshot_push() -> None:
    """Upload the database + small caches to the private Supabase bucket (CI and the worker start from it)."""
    from tripwire import snapshot

    console.print(f"Snapshot uploaded ({snapshot.push() / 1e6:.1f} MB).")


@app.command(name="snapshot:pull")
def snapshot_pull() -> None:
    """Download and unpack the latest snapshot (replaces data/tripwire.duckdb)."""
    from tripwire import snapshot

    console.print(f"Snapshot restored ({snapshot.pull() / 1e6:.1f} MB).")


@app.command()
def changes(config: str = ConfigOpt) -> None:
    """Today's snapshot and the changes since yesterday (no delivery). The daily CI run uses it."""
    from datetime import date

    from tripwire.delivery import payload

    cfg = load_config(config)
    today = date.today()
    payload.take_snapshot(cfg, today)
    n = payload.store_changes(payload.build(cfg, today))
    console.print(f"{n} changes since yesterday stored.")


@app.command(name="eval")
def eval_cmd(config: str = ConfigOpt) -> None:
    """Precision@5 / @25 of your labels: model vs hiring-only, holdout and all (Stage 9)."""
    from rich.table import Table

    from tripwire import eval as ev
    from tripwire.backtest import wilson

    cfg = load_config(config)
    labels = ev.load_labels(cfg)
    if not labels:
        console.print("No labels yet: tripwire labels:session, fill it in, then labels:import.")
        raise typer.Exit(1)
    rows = ev.precision_rows(ev.rankings(cfg), labels) + ev.as_labeled(labels)
    t = Table(
        "ranking", "labels", "k", "labeled in top k", "accepted", "precision", "95% CI", "great"
    )
    for r in rows:
        lo, hi = r.ci
        t.add_row(r.ranking, r.subset, str(r.k), f"{r.labeled}/{r.k}", str(r.accepted),
                  f"{r.precision:.0%}" if r.labeled else "-", f"{lo:.0%}-{hi:.0%}" if r.labeled else "-",
                  str(r.great))  # fmt: skip
    console.print(t)
    t2 = Table("ranking", "labels", "graded pairs", "better firm ranked first", "rate", "95% CI")
    for r in ev.pair_order(ev.rankings(cfg), labels):
        lo, hi = wilson(r.right, r.pairs)
        t2.add_row(
            r.ranking, r.subset, str(r.pairs), str(r.right), f"{r.rate:.0%}", f"{lo:.0%}-{hi:.0%}"
        )
    console.print(t2)
    for subset, (acc, n) in ev.base_rates(labels).items():
        console.print(f"Base rate ({subset}): {acc}/{n} labeled firms accepted ({acc / n:.0%}).")


@app.command()
def health(config: str = ConfigOpt) -> None:
    """Fail (exit 1) if a source dropped since the last full run. Run after the pipeline."""
    from tripwire.health import check

    h = check(config)
    console.print(f"Run health for {config} (run {h.run_id or '-'}):")
    for line in h.lines:
        console.print(f"  {line}")
    for w in h.warnings:
        console.print(f"[yellow]  warning: {w}[/yellow]")
    for f in h.failures:
        console.print(f"[red]  FAIL: {f}[/red]")
    if not h.ok:
        raise typer.Exit(1)
    console.print("[green]  healthy[/green]")


@app.command(name="labels:session")
def labels_session(config: str = ConfigOpt) -> None:
    """Write one blind labeling sheet: the top 20 + 10 from ranks 26-150, shuffled, no ranks."""
    from tripwire import labels
    from tripwire.llm.client import LLM
    from tripwire.settings import CACHE_DIR, get_settings
    from tripwire.spend import SpendGuard

    cfg = load_config(config)
    spend = SpendGuard(cfg.caps)
    llm = LLM(spend, CACHE_DIR, get_settings().anthropic_api_key)
    path, top, sample = labels.build_session(cfg, llm)
    console.print(
        f"{len(top) + len(sample)} firms ({len(top)} top, {len(sample)} sampled) -> {path}"
    )
    console.print(
        "Fill in label (great/okay/poor), verdict (accept/dismiss), opener_ok (y/n), reason."
    )
    console.print(f"Then: tripwire labels:import --config {cfg.name}")
    console.print(
        f"Cost: Claude ${spend.claude_usd:.4f} ({spend.claude_calls} calls), Apollo 0 credits"
    )


@app.command(name="labels:export")
def labels_export(
    sample: str = typer.Option("random", help="How to pick firms (random)"),
    ranks: str = typer.Option("40-150", help="Model rank range to sample from, e.g. 40-150"),
    n: int = typer.Option(10, help="How many firms"),
    config: str = ConfigOpt,
) -> None:
    """A blind sheet of n firms you haven't labeled, from lower ranks (same format and import)."""
    from tripwire import labels
    from tripwire.llm.client import LLM
    from tripwire.settings import CACHE_DIR, get_settings
    from tripwire.spend import SpendGuard

    if sample != "random":
        raise typer.BadParameter("only --sample random is supported")
    lo, hi = (int(x) for x in ranks.split("-"))
    cfg = load_config(config)
    spend = SpendGuard(cfg.caps)
    path, chosen = labels.export_sample(
        cfg, LLM(spend, CACHE_DIR, get_settings().anthropic_api_key), lo, hi, n
    )
    console.print(f"{len(chosen)} firms from ranks {lo}-{hi} -> {path}")
    console.print(f"Then: tripwire labels:import --file {path} --config {cfg.name}")
    console.print(f"Cost: Claude ${spend.claude_usd:.4f}, Apollo 0")


@app.command(name="labels:import")
def labels_import(
    file: Path = typer.Option(None, help="Defaults to data/labels/label_session_<config>.csv"),
    config: str = ConfigOpt,
) -> None:
    """Import the filled sheet as Stage 8 feedback and Stage 9 eval labels (tune / holdout)."""
    from tripwire import labels
    from tripwire.dbt_runner import run_dbt

    cfg = load_config(config)
    sheets = sorted(
        p
        for p in labels.LABELS_DIR.glob(f"label_session_{cfg.name}*.csv")
        if not p.name.endswith(".key.csv")
    )
    if file is None and len(sheets) > 1:
        names = "\n  ".join(str(p) for p in sheets)
        raise typer.BadParameter(
            f"{len(sheets)} label sheets exist; say which with --file:\n  {names}"
        )
    path = file or labels.sheet_path(cfg)
    done = labels.already_imported(cfg, path)
    if done:
        console.print(
            f"[yellow]{path.name} was already imported ({done} labels); the latest label per firm counts.[/yellow]"
        )
    r = labels.import_session(cfg, path)
    for e in r.errors or []:
        console.print(f"[yellow]{e}[/yellow]")
    run_dbt("run", cfg.name, select="feedback_stats")
    console.print(f"Imported {r.labeled} labels ({r.tune} tune, {r.holdout} holdout) and "
                  f"{r.feedback} verdicts as feedback (holdout verdicts never feed tuning).")  # fmt: skip


@app.command()
def tune(
    config: str = ConfigOpt,
    apply_changes: bool = typer.Option(False, "--apply", help="Write the recommended weights"),
    revert_changes: bool = typer.Option(False, "--revert", help="Restore the last backup"),
    backtest: bool = typer.Option(True, help="Include the backtest in the before / after eval"),
) -> None:
    """Recommend weight changes from your verdicts. Applies only with --apply."""
    from rich.table import Table

    from tripwire import tune as t
    from tripwire.dbt_runner import run_dbt

    cfg = load_config(config)
    if revert_changes:
        b = t.revert()
        if b:
            run_dbt("build", cfg.name)
        console.print(f"Restored {b}" if b else "No backup to restore.")
        return
    run_dbt("run", cfg.name, select="feedback_stats")
    recs, why = t.recommend(t.current_stats(cfg))
    if why:
        console.print(
            f"No recommendations yet: {why}. Label with `tripwire feedback` or feedback:template."
        )
        return
    table = Table("seed", "key", "now", "recommended", "verdicts", "accept rate", "why")
    for r in recs:
        table.add_row(r.seed, r.key, f"{r.current:g}", "-" if r.recommended is None else f"{r.recommended:g}",
                      str(r.n), f"{r.rate:.0%}", r.note)  # fmt: skip
    console.print(table)
    if not apply_changes:
        console.print(
            "Nothing changed. Run with --apply to write these and see the eval before / after."
        )
        return
    if not any(r.recommended is not None for r in recs):
        console.print("Nothing to apply.")
        return
    before = t.evaluate(cfg, backtest)
    backup = t.apply(recs)
    run_dbt("build", cfg.name)
    after = t.evaluate(cfg, backtest)
    cmp = Table("metric", "before", "after")
    for k in before:
        cmp.add_row(k, str(before[k]), str(after.get(k)))
    console.print(cmp)
    console.print(f"Seeds updated (backup: {backup}). Undo with `tripwire tune --revert`.")


@app.command()
def daily(
    config: str = ConfigOpt,
    send_slack: bool = typer.Option(False, "--send-slack", help="Post to SLACK_WEBHOOK_URL"),
    hubspot_live: bool = typer.Option(False, "--hubspot-live", help="Write to HubSpot (token)"),
    email: bool = typer.Option(False, "--email", help="Email the digest to your own address"),
    cards: int = typer.Option(10, help="Show / send at most this many firm cards"),
    card_for: str = typer.Option(None, help="Always make cards for these firms (comma-separated)"),
) -> None:
    """Morning delivery after `tripwire run`: snapshot, changes since yesterday, Slack digest and
    cards, HubSpot (dry run), Instantly-ready CSV, optional email to yourself. Dry run by default."""
    from datetime import date

    from tripwire import prospects as pr
    from tripwire.delivery import email_digest, hubspot, instantly, payload, slack
    from tripwire.settings import get_settings

    cfg = load_config(config)
    settings = get_settings()
    today = date.today()
    payload.take_snapshot(cfg, today)
    force = {f.strip() for f in (card_for or "").split(",") if f.strip()}
    d = payload.build(cfg, today, force)
    if force:  # requested cards first
        d.cards.sort(key=lambda c: not any(f.lower() in c.firm.lower() for f in force))
    n_changes = payload.store_changes(d)
    top, watch, _ = pr.prepare(cfg, with_watchlist=True)
    export_csv, _, _ = pr.export(cfg, top + watch)
    leads, n_leads = instantly.write(cfg.name, export_csv)

    console.rule("Slack digest")
    console.print(slack.render(d), markup=False)
    for c in d.cards[:cards]:
        console.rule(f"Card: {c.firm}")
        console.print("\n".join(slack.card_lines(c)), markup=False)
    console.rule("Delivery")
    if send_slack:
        if not settings.slack_webhook_url:
            console.print("[yellow]--send-slack: SLACK_WEBHOOK_URL is not set in .env[/yellow]")
        else:
            url = settings.slack_webhook_url.get_secret_value()
            slack.send(url, slack.digest_blocks(d), slack.render(d))
            for c in d.cards[:cards]:
                slack.send(url, slack.card_blocks(c), f"{c.firm}: {c.change}")
            console.print(f"Slack: digest + {min(cards, len(d.cards))} cards sent")
    else:
        console.print(f"Slack: dry run ({len(slack.digest_blocks(d))} blocks + {len(d.cards)} cards). "
                      "Pass --send-slack to post.")  # fmt: skip
    calls = [hubspot.plan(c) for c in d.cards[:cards]]
    if hubspot_live:
        if not settings.hubspot_token:
            console.print("[yellow]--hubspot-live: HUBSPOT_TOKEN is not set in .env[/yellow]")
        else:
            for c in d.cards[:cards]:
                hubspot.push(c, settings.hubspot_token.get_secret_value())
            console.print(f"HubSpot: {len(calls)} companies updated with a note and a task")
    else:
        console.print(f"HubSpot: dry run, {sum(len(x) for x in calls)} API calls planned for "
                      f"{len(calls)} firms (search/create company, note, task). Pass --hubspot-live.")  # fmt: skip
    console.print(f"Instantly-ready CSV: {n_leads} leads -> {leads} (email column empty by design)")
    console.print(f"Changes stored for the dashboard: {n_changes} rows (bronze.raw_daily_changes)")
    if email:
        email_digest.send(
            f"tripwire digest {today}", slack.render(d), settings.smtp_user or "",
            settings.smtp_app_password.get_secret_value() if settings.smtp_app_password else "",
            settings.digest_email_to or "", settings.smtp_host,
        )  # fmt: skip
        console.print(f"Email digest sent to {settings.digest_email_to} (your own address)")


@app.command()
def backfill(
    config: str = ConfigOpt,
    days: int = typer.Option(365, help="How far back to collect SEC 8-K and Form D events"),
    batch: int = typer.Option(1, help="Which batch to run (1-based)"),
    batches: int = typer.Option(2, help="Split the firms into this many batches"),
) -> None:
    """Collect older SEC 8-K and Form D events (history for the backtest). Cached; capped."""
    from tripwire.backfill import run as run_backfill
    from tripwire.http import HttpClient
    from tripwire.llm.client import LLM
    from tripwire.settings import CACHE_DIR, get_settings
    from tripwire.spend import SpendGuard

    cfg = load_config(config)
    settings = get_settings()
    spend = SpendGuard(cfg.caps)
    llm = LLM(spend, CACHE_DIR, settings.anthropic_api_key)
    http = HttpClient(CACHE_DIR, settings.sec_user_agent())
    st = run_backfill(cfg, http, llm, days, batch, batches)
    console.print(
        f"Batch {batch}/{batches}: {st.firms} firms, {st.events} events labeled, {st.signals} signals, "
        f"{st.errors} firms with errors. {st.stopped}"
    )
    console.print(
        f"Cost: Claude ${spend.claude_usd:.4f} ({spend.claude_calls} calls, "
        f"{llm.cache_hits} cached; events cap ${cfg.caps.events_haiku_usd:.2f})"
    )


@app.command()
def backtest(config: str = ConfigOpt) -> None:
    """Point-in-time backtest at 90 and 180 days ago vs a random 25 and a hiring-only ranking."""
    from tripwire.backtest import OUTCOME_DAYS, run, save

    cfg = load_config(config)
    results = run(cfg)
    save(cfg, results)  # the site reads these
    for r in results:
        console.print(
            f"\n[bold]As of {r.as_of} ({r.horizon} days ago)[/bold]: {r.eligible} firms pass fit, "
            f"{r.with_signals} had a signal then ({r.events_known} events, {r.hiring_known} jobs known)."
        )
        console.print(
            f"  outcome: a new deal / fund / leader event in the next {OUTCOME_DAYS} days. "
            f"Base rate (random 25): {r.base_rate:.0%} (95% of random draws: "
            f"{r.random_p5:.0%}-{r.random_p95:.0%})"
        )
        for g in (r.model, r.hiring_only):
            if not g.n:
                console.print(f"  {g.name}: not measurable (no firm had this signal then)")
                continue
            lo, hi = g.ci
            lift = g.rate / r.base_rate if r.base_rate else float("nan")
            console.print(
                f"  {g.name}: {g.hits}/{g.n} = {g.rate:.0%} (95% CI {lo:.0%}-{hi:.0%}), "
                f"lift {lift:.2f}x (CI {lo / r.base_rate:.2f}x-{hi / r.base_rate:.2f}x)"
            )


@app.command(name="tiers:calibrate")
def tiers_calibrate(
    config: str = ConfigOpt,
    a_pct: float = typer.Option(0.90, help="Tier A = at or above this percentile"),
    b_pct: float = typer.Option(0.60, help="Tier B = at or above this percentile"),
) -> None:
    """Set tier cut-offs from the real score distribution (firms with at least one live signal)."""
    from tripwire import db
    from tripwire.settings import DB_PATH

    cfg = load_config(config)
    con = db.connect(DB_PATH)
    try:
        xs = sorted(
            r[0]
            for r in con.execute(
                "select score from gold.account_scores where config_name = ? "
                "and fit_gate and n_signal_types > 0",
                [cfg.name],
            ).fetchall()
        )
    finally:
        con.close()
    if len(xs) < 10:
        raise typer.BadParameter(f"only {len(xs)} scored firms: too few to set cut-offs")

    def pct(q: float) -> float:
        return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]

    a, b = round(pct(a_pct)), round(pct(b_pct))
    path = Path(__file__).resolve().parents[2] / "dbt" / "seeds" / "tiers.csv"
    path.write_text(f"tier,min_score\nA,{a}\nB,{b}\nC,0\n")
    console.print(
        f"{len(xs)} firms with signals: A >= {a} (P{a_pct * 100:.0f}), B >= {b} (P{b_pct * 100:.0f}). "
        f"Wrote {path}; run `tripwire run` or dbt build to apply."
    )


@app.command(name="clay:import-predictleads")
def clay_import_predictleads(
    file: Path = typer.Argument(
        Path("data/imports/clay_predictleads_top23.csv"), exists=True, dir_okay=False
    ),
    config: str = ConfigOpt,
) -> None:
    """Import PredictLeads job postings exported from Clay (source=clay_predictleads)."""
    from collections import Counter

    from tripwire.predictleads import import_jobs

    cfg = load_config(config)
    s = import_jobs(cfg, file)
    console.print(
        f"{s.firms} firms ({s.firms_matched} matched, {s.no_jobs} with no jobs found). "
        f"Jobs: {s.jobs_in_file} in the file, {s.jobs_kept} corporate roles kept."
    )
    for why, n in Counter(r.split(" (")[0].split(",")[0] for _, _, r in s.dropped).most_common():
        console.print(f"  dropped {n} x {why}")
    console.print(f"Every dropped job with its reason: {s.log_path} (gitignored)")
    console.print("Run `tripwire run` so these firms count as checked (layer 5) and re-score.")


@app.command(name="boards:discover")
def boards_discover(
    config: str = ConfigOpt,
    top: int = typer.Option(80, help="Look at the unchecked firms among the top N by fit"),
) -> None:
    """Find readable job boards for unchecked firms (robots.txt respected) and save them."""
    from tripwire.board_discovery import discover
    from tripwire.http import HttpClient
    from tripwire.settings import CACHE_DIR, get_settings

    cfg = load_config(config)
    http = HttpClient(CACHE_DIR, get_settings().sec_user_agent())
    found = discover(cfg, http, top, Path("data/imports/clay_signals.csv"))
    for f in found:
        if f.board:
            console.print(
                f"[green]found[/green] {f.firm}: {f.board.split('|')[0]} ({f.n_jobs} jobs)"
            )
    for f in found:
        if not f.board:
            console.print(
                f"[yellow]to Clay[/yellow] {f.firm}: {f.reason}; tried {', '.join(f.tried) or 'nothing'}"
            )
    console.print(
        "Run `tripwire run` to read the new boards; `tripwire clay:export-hiring` lists the rest."
    )


@app.command(name="apollo:jobs")
def apollo_jobs(
    config: str = ConfigOpt,
    confirm: bool = typer.Option(False, "--confirm", help="Actually call Apollo (spends credits)"),
) -> None:
    """Layer 7 (off by default): plan, then optionally fetch Apollo job postings."""
    from tripwire.http import HttpClient
    from tripwire.settings import CACHE_DIR, get_settings
    from tripwire.sources import apollo_jobs as aj
    from tripwire.spend import SpendGuard

    cfg = load_config(config)
    http = HttpClient(CACHE_DIR, get_settings().sec_user_agent())
    p = aj.plan(cfg, http)
    console.print(
        f"Eligible: top {aj.ELIGIBLE_TOP_N} unchecked firms by fit → {len(p.firms)} firms, "
        f"{p.calls_needed} calls needed, cap {p.calls_allowed} calls this run."
    )
    console.print(
        f"Worst case this run: [bold]~{p.credits_worst_case} Apollo credits[/bold] "
        f"(~{aj.CREDITS_PER_CALL_ESTIMATE}/call). No emails are revealed."
    )
    for c in p.firms[:10]:
        console.print(f"  · {c.name} ({c.domain})")
    if not confirm:
        console.print("[yellow]Plan only. Re-run with --confirm to spend credits.[/yellow]")
        return
    key = get_settings().apollo_api_key
    if not key:
        raise typer.BadParameter("APOLLO_API_KEY is not set in .env")
    spend = SpendGuard(cfg.caps)
    firms, jobs = aj.run(cfg, http, spend, key)
    console.print(
        f"Apollo: {firms} firms checked, {jobs} postings, {spend.apollo_jobs_calls} calls used."
    )


def _print_companies(companies, limit: int) -> None:
    t = Table(title=f"Companies ({len(companies)} total, showing {min(limit, len(companies))})")
    for col in ("Name", "Type", "Source", "Ticker", "Domain", "Employees"):
        t.add_column(col)
    for c in companies[:limit]:
        emp = (
            "ext. managed"
            if c.externally_managed and not c.employees
            else (str(c.employees) if c.employees else "-")
        )
        t.add_row(c.name, c.company_type or "-", c.source, c.ticker or "-", c.domain or "-", emp)
    console.print(t)


def _print_stats(stats: dict, excluded: list[str]) -> None:
    console.print("  ".join(f"{k}={v}" for k, v in stats.items()))
    if excluded:
        console.print(
            f"[yellow]Excluded (existing customers / do-not-contact):[/yellow] "
            f"{', '.join(excluded)}"
        )


def _print_coverage(cfg) -> None:
    from tripwire.coverage import load_rows, summarize

    s = summarize(load_rows(cfg))
    console.print(
        f"[bold]Hiring coverage:[/bold] {s['checked']}/{s['eligible']} firms checked "
        f"([bold]{s['pct']:.0f}%[/bold]); {s['externally_managed']} externally managed (not counted). "
        f"Details: `tripwire coverage --config {cfg.name}`"
    )


if __name__ == "__main__":
    app()
