"""One alert payload for every channel (Slack, HubSpot, email, the dashboard).

Built from the scored accounts, their explanations, the drafts, and a daily snapshot of scores
and signal ids, so "what changed since yesterday" is a plain comparison of two snapshots. When
yesterday's snapshot is missing (first run, a skipped day), it is rebuilt point-in-time: the gold
layer "as of" yesterday, with only signals known then.

Privacy: the payload carries the buyer's TITLE only, never a name. Names stay in the gitignored
checkpoint and exports.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, timedelta

from tripwire import db
from tripwire.config import Config
from tripwire.dbt_runner import run_dbt
from tripwire.geo import NON_US
from tripwire.money import first_amount, fmt
from tripwire.settings import DB_PATH, EXPORTS_DIR
from tripwire.textfmt import nice_title, short_location

TOP_N_DIGEST = 10
RISE_MIN = 3  # rank places gained to count as "rising"
KIND = {"hiring": "Hiring", "acquisition_or_fund_close": "Deal / fund", "new_leader": "New leader"}


@dataclass
class SignalLine:
    kind: str
    what: str
    amount: str
    place: str
    date: str
    url: str
    points: float


@dataclass
class Card:
    rank: int
    firm: str
    display_score: int
    tier: str
    change: str  # "new to the top 25", "up 4", "new A-tier", "new signals"
    why_now: str
    breakdown: str
    signals: list[SignalLine]
    more_signals: int
    buyer_title: str
    opener: str
    follow_up: str
    send_window: str
    domain: str | None = None


@dataclass
class Digest:
    config: str
    day: date
    top: list[tuple[int, str, int, str, str]]  # rank, firm, display score, tier, why now
    tier_counts: dict[str, int]
    signal_counts: dict[str, int]
    new_signals: list[tuple[str, str, str]]  # firm, kind, headline
    moved_up: list[tuple[str, int, int]]  # firm, yesterday's rank (0 = new), today's rank
    moved_down: list[tuple[str, int, int]]
    new_a: list[str]
    watchlist: list[tuple[str, int, str]]  # firm, display score, why
    cards: list[Card] = field(default_factory=list)
    # firms `tripwire discover` added since yesterday: firm, display score, tier, why, first seen, source
    discovered: list[tuple[str, int, str, str, str, str]] = field(default_factory=list)
    first_run: bool = False


# -- snapshots ----------------------------------------------------------------------------------

SNAPSHOT_DDL = """
create table if not exists bronze.raw_daily_snapshots (
    config_name    varchar not null,
    snapshot_date  date not null,
    company_id     varchar not null,
    name           varchar,
    score          double,
    display_score  integer,
    tier           varchar,
    rank           integer,
    signal_ids     varchar[],
    rebuilt        boolean default false,  -- true = rebuilt point-in-time, not seen live
    taken_at       timestamp default current_timestamp
);
create table if not exists bronze.raw_daily_changes (
    config_name    varchar not null,
    snapshot_date  date not null,
    company_id     varchar not null,
    name           varchar,
    change_type    varchar not null,  -- new_signal | moved_up | moved_down | new_a | entered_top | discovered
    detail         varchar,
    taken_at       timestamp default current_timestamp
);
"""


def _snapshot_rows(con, cfg: Config, schema: str, day: date, rebuilt: bool) -> list[tuple]:
    return con.execute(
        f"""select s.config_name, ?::date, s.company_id, s.name, s.score, s.display_score, s.tier,
                   s.rank, list(p.signal_id order by p.signal_id) filter (where p.signal_id is not null), ?
            from {schema}.account_scores s
            left join {schema}.account_signal_points p using (config_name, company_id)
            where s.config_name = ?
            group by all""",
        [day, rebuilt, cfg.name],
    ).fetchall()


def take_snapshot(cfg: Config, day: date) -> None:
    """Today's scores and signal ids. Yesterday's is rebuilt point-in-time if missing."""
    con = db.connect(DB_PATH)
    try:
        con.execute(SNAPSHOT_DDL)
        con.execute("delete from bronze.raw_daily_snapshots where config_name = ? and snapshot_date = ?",
                    [cfg.name, day])  # fmt: skip
        con.executemany(
            "insert into bronze.raw_daily_snapshots values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)",
            _snapshot_rows(con, cfg, "gold", day, False),
        )
        prev = day - timedelta(days=1)
        have = con.execute(
            "select count(*) from bronze.raw_daily_snapshots where config_name = ? and snapshot_date = ?",
            [cfg.name, prev],
        ).fetchone()[0]
    finally:
        con.close()
    if not have:
        run_dbt("run", cfg.name, select="path:models/gold",
                extra_vars={"as_of": prev.isoformat(), "gold_suffix": "_prev"})  # fmt: skip
        con = db.connect(DB_PATH)
        try:
            con.executemany(
                "insert into bronze.raw_daily_snapshots values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)",
                _snapshot_rows(con, cfg, "gold_prev", prev, True),
            )
        finally:
            con.close()


def _snapshot(con, cfg: Config, day: date) -> dict[str, tuple]:
    rows = con.execute(
        """select company_id, name, rank, tier, signal_ids from bronze.raw_daily_snapshots
           where config_name = ? and snapshot_date = ?""",
        [cfg.name, day],
    ).fetchall()
    return {r[0]: r[1:] for r in rows}


# -- the payload ----------------------------------------------------------------------------------


def _signal_lines(a, limit: int = 8) -> tuple[list[SignalLine], int]:
    seen, lines = set(), []
    for s in sorted(a.signals, key=lambda s: -s.points):
        key = (s.type, s.text.lower().strip())
        if key in seen:
            continue
        seen.add(key)
        amount = first_amount(s.text, s.detail)
        place = short_location(s.location) or s.place
        if s.geo == NON_US:
            place = f"non-US: {place}" if place else "non-US"
        what = nice_title(s.text) if s.type == "hiring" else a.rebrand(s.text)
        lines.append(SignalLine(KIND.get(s.type, s.type), what, fmt(amount) if amount else "",
                                place, s.date, s.url, round(s.points, 1)))  # fmt: skip
    return lines[:limit], max(0, len(lines) - limit)


def build(cfg: Config, day: date | None = None, force: set[str] | None = None) -> Digest:
    """`force`: firm names (any part) that always get a card, changed or not."""
    from tripwire import prospects as pr
    from tripwire.geo import send_window

    day = day or date.today()
    top, watch, _ = pr.prepare(cfg, with_watchlist=True)
    con = db.connect(DB_PATH)
    try:
        con.execute(SNAPSHOT_DDL)
        expl = {r[0]: r[1:] for r in con.execute(
            "select company_id, why_now, score_breakdown, display_score from gold.account_explanations "
            "where config_name = ?", [cfg.name]).fetchall()}  # fmt: skip
        tiers = dict(con.execute(
            "select tier, count(*) from gold.account_scores where config_name = ? group by 1",
            [cfg.name]).fetchall())  # fmt: skip
        kinds = dict(con.execute(
            "select signal_type, count(distinct company_id) from gold.account_timing "
            "where config_name = ? group by 1", [cfg.name]).fetchall())  # fmt: skip
        today_snap = _snapshot(con, cfg, day)
        prev_snap = _snapshot(con, cfg, day - timedelta(days=1))
        discovered = con.execute(
            """select coalesce(b.value, s.name), s.display_score, s.tier, coalesce(e.why_now, ''), c.discovered_on,
                      coalesce(d.evidence_urls[1], '')
               from gold.account_scores s
               join silver.stg_companies c using (config_name, company_id)
               left join gold.account_explanations e using (config_name, company_id)
               left join (select company_key, value from bronze.raw_overrides
                          where config_name = ? and field = 'brand_name' and via = 'discovery'
                          qualify row_number() over (partition by company_key order by imported_at desc) = 1) b
                 on b.company_key = coalesce('cik:' || c.cik, 'domain:' || lower(c.domain), 'name:' || lower(trim(c.name)))
               left join silver.stg_discovered d
                 on d.config_name = c.config_name and lower(trim(d.name)) = lower(trim(c.name))
               where s.config_name = ? and c.is_discovered and c.discovered_on >= ?
               order by s.score desc limit 10""",
            [cfg.name, cfg.name, day - timedelta(days=1)],
        ).fetchall()
        headlines = dict(con.execute(
            "select signal_id, signal_type || '|' || headline from gold.account_signal_points "
            "where config_name = ?", [cfg.name]).fetchall())  # fmt: skip
    finally:
        con.close()

    buyers = {r["company_id"]: r for r in csv.DictReader((EXPORTS_DIR / "checkpoints" / cfg.name / "buyers.csv").open(encoding="utf-8-sig"))
              if r.get("verified") == "True"} if (EXPORTS_DIR / "checkpoints" / cfg.name / "buyers.csv").exists() else {}  # fmt: skip
    copies: dict[str, dict] = {}
    copy_path = EXPORTS_DIR / "checkpoints" / cfg.name / "copy.csv"
    if copy_path.exists():
        for r in csv.DictReader(copy_path.open(encoding="utf-8-sig")):
            copies.setdefault(r["company_id"], r)  # the first buyer's draft

    prev_rank = {cid: v[1] for cid, v in prev_snap.items()}
    prev_tier = {cid: v[2] for cid, v in prev_snap.items()}
    prev_sigs = {cid: set(v[3] or []) for cid, v in prev_snap.items()}
    d = Digest(cfg.name, day, [], tiers, {KIND.get(k, k): v for k, v in kinds.items()}, [], [], [], [], [],
               first_run=not prev_snap)  # fmt: skip
    for pos, a in enumerate(top, 1):
        why, breakdown, disp = expl.get(a.company_id, ("", "", round(a.score)))
        if pos <= TOP_N_DIGEST:
            d.top.append((pos, a.display, int(disp), a.tier, a.rebrand(why)))
        sigs_today = set((today_snap.get(a.company_id) or (None,) * 4)[3] or [])
        new = sorted(sigs_today - prev_sigs.get(a.company_id, set())) if prev_snap else []
        for sid in new:
            kind, _, head = (headlines.get(sid) or "|").partition("|")
            d.new_signals.append((a.display, KIND.get(kind, kind), a.rebrand(head)))
        was = prev_rank.get(a.company_id)
        now = (today_snap.get(a.company_id) or (None, a.rank))[1]  # same ranking as yesterday's
        changes = []
        if prev_snap and (was is None or was > len(top) + 5):
            d.moved_up.append((a.display, 0, pos))
            changes.append("new to the top 25")
        elif was and was - now >= RISE_MIN:
            d.moved_up.append((a.display, was, now))
            changes.append(f"up {was - now}")
        elif was and now - was >= RISE_MIN:
            d.moved_down.append((a.display, was, now))
        if a.tier == "A" and prev_tier.get(a.company_id) != "A" and prev_snap:
            d.new_a.append(a.display)
            changes.append("new A-tier")
        if new:
            changes.append(f"{len(new)} new signal{'s' if len(new) > 1 else ''}")
        forced = any(f.lower() in a.display.lower() for f in force or ())
        if forced and not changes:
            changes.append("requested")
        if (a.tier in ("A", "B") and (changes or d.first_run)) or forced:
            lines, more = _signal_lines(a)
            c = copies.get(a.company_id, {})
            b = buyers.get(a.company_id, {})
            d.cards.append(Card(pos, a.display, int(disp), a.tier, ", ".join(changes) or "first run",
                                a.rebrand(why), breakdown, lines, more, b.get("title", ""),
                                a.rebrand(c.get("opener_best", "")), a.rebrand(c.get("follow_up", "")),
                                send_window(a.hq_state), a.domain))  # fmt: skip
    d.discovered = [
        (pr.display_name(n), int(ds), t, w, str(seen), url) for n, ds, t, w, seen, url in discovered
    ]
    for a in watch:
        why = expl.get(a.company_id, ("",))[0]
        d.watchlist.append((a.display, int(round(min(a.score, 100))), a.rebrand(why)))
    return d


def store_changes(d: Digest) -> int:
    """Keep each day's changes, so the dashboard can show trends."""
    rows = [(d.config, d.day, "", f, "new_signal", f"{k}: {h}") for f, k, h in d.new_signals]
    rows += [(d.config, d.day, "", f, "entered_top" if was == 0 else "moved_up", f"{was}->{now}")
             for f, was, now in d.moved_up]  # fmt: skip
    rows += [
        (d.config, d.day, "", f, "moved_down", f"{was}->{now}") for f, was, now in d.moved_down
    ]
    rows += [(d.config, d.day, "", f, "new_a", "") for f in d.new_a]
    rows += [
        (d.config, d.day, "", f, "discovered", f"first seen {seen}; {url}")
        for f, _, _, _, seen, url in d.discovered
    ]
    con = db.connect(DB_PATH)
    try:
        con.execute(SNAPSHOT_DDL)
        con.execute("delete from bronze.raw_daily_changes where config_name = ? and snapshot_date = ?",
                    [d.config, d.day])  # fmt: skip
        if rows:  # a quiet day has no changes (executemany refuses an empty list)
            con.executemany(
                "insert into bronze.raw_daily_changes (config_name, snapshot_date, company_id, name, "
                "change_type, detail) values (?, ?, ?, ?, ?, ?)",
                rows,
            )
    finally:
        con.close()
    return len(rows)
