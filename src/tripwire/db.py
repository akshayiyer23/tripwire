"""DuckDB: one local file. Python writes raw rows into the `bronze` schema;
dbt turns bronze into `silver` (clean) and `gold` (scored)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

import duckdb

from tripwire.textfmt import clean_text

BRONZE_DDL = """
create schema if not exists bronze;

create table if not exists bronze.raw_companies (
    run_id        varchar not null,
    config_name   varchar not null,
    source        varchar not null,   -- 'edgar' | 'seed'
    source_url    varchar,
    name          varchar not null,
    domain        varchar,
    company_type  varchar,
    employees     integer,
    hq_state      varchar,
    ticker        varchar,
    cik           varchar,
    sic           varchar,
    is_pilot      boolean default false,
    loaded_at     timestamp default current_timestamp
);

create table if not exists bronze.raw_runs (
    run_id         varchar primary key,
    config_name    varchar not null,
    mode           varchar,            -- 'pilot' | 'full'
    dry_run        boolean,
    started_at     timestamp,
    finished_at    timestamp,
    runtime_s      double,
    n_companies    integer,
    n_excluded     integer,
    http_calls     integer,
    cache_hits     integer,
    claude_usd     double,
    apollo_calls   integer,
    status         varchar,
    notes          varchar
);

-- One row per company per run: did we find a jobs source we could read?
create table if not exists bronze.raw_hiring_checks (
    run_id         varchar not null,
    config_name    varchar not null,
    company_key    varchar not null,
    company_name   varchar not null,
    hiring_status  varchar not null,   -- 'checked' | 'externally_managed' | 'unchecked'
    layer          varchar,
    source         varchar,
    board_url      varchar,
    careers_url    varchar,
    reason         varchar,
    detected       varchar,           -- every job platform seen on the site, comma-separated
    n_postings     integer,
    n_matching     integer,
    note           varchar,
    checked_at     timestamp default current_timestamp
);

-- Every posting we saw. Append-only, so silver can compute "first seen" across runs.
create table if not exists bronze.raw_job_postings (
    run_id           varchar not null,
    config_name      varchar not null,
    company_key      varchar not null,
    title            varchar not null,
    url              varchar,
    source_url       varchar not null,
    source           varchar not null,  -- greenhouse | workday | careers_page | clay | ...
    layer            varchar,
    posted_at        date,
    location         varchar,
    matched_keywords varchar,          -- comma-separated config keywords found in the title
    via_label        varchar,          -- e.g. 'via Google Jobs'
    seen_at          timestamp default current_timestamp
);

-- Clay / Apollo results, one row per company per import.
create table if not exists bronze.raw_imported_hiring (
    import_id     varchar not null,
    source        varchar not null,    -- 'clay' | 'apollo'
    config_name   varchar not null,
    company_key   varchar not null,
    company_name  varchar,
    checked       boolean,
    n_jobs        integer,
    file          varchar,
    imported_at   timestamp default current_timestamp
);

create table if not exists bronze.raw_imported_postings (
    import_id     varchar not null,
    source        varchar not null,
    config_name   varchar not null,
    company_key   varchar not null,
    title         varchar not null,
    url           varchar not null,
    posted_at     date,
    via_label     varchar,
    imported_at   timestamp default current_timestamp
);

-- Every labeled event (including "other"/"disposition", kept for the eval), append-only.
create table if not exists bronze.raw_events (
    run_id         varchar not null,
    config_name    varchar not null,
    company_key    varchar not null,
    source         varchar not null,   -- edgar_8k | form_d | newsroom | prnewswire
    item_kind      varchar not null,
    headline       varchar,
    source_url     varchar,
    event_date     date,
    label          varchar not null,
    leader_title   varchar,
    leader_match   boolean,            -- leader_title is one of the config's new_leader titles
    about_company  boolean,
    classifier     varchar,
    summary        varchar,
    detail         varchar,
    seen_at        timestamp default current_timestamp
);

-- The scoring settings of each config at its latest run (dbt joins on config_name, so
-- several configs can live in one database and each is scored by its own rules).
create table if not exists bronze.raw_config (
    config_name             varchar primary key,
    company_types           varchar,   -- comma-separated
    exclude_business_focus  varchar,   -- comma-separated
    employees_min           integer,
    employees_max           integer,
    min_fit                 double,
    attention_budget        integer,
    export_top_n            integer,
    hiring_lookback_days    integer,
    events_lookback_days    integer,
    leader_lookback_days    integer,
    updated_at              timestamp default current_timestamp
);

-- Facts found outside EDGAR/seed (e.g. a domain Clay found). Latest row wins.
create table if not exists bronze.raw_overrides (
    config_name   varchar not null,
    company_key   varchar not null,
    field         varchar not null,    -- 'domain' | 'employees' | 'hq_state' | 'ats_board' | ...
    value         varchar not null,
    via           varchar not null,
    evidence      varchar,
    imported_at   timestamp default current_timestamp
);

-- Your verdict on an account (Stage 8), with what the account looked like when you gave it, so
-- tuning learns from what you actually saw. Append-only; the latest verdict per firm counts.
create table if not exists bronze.raw_feedback (
    config_name    varchar not null,
    company_id     varchar not null,
    company_name   varchar,
    verdict        varchar not null,   -- accept | dismiss
    reason         varchar,
    source         varchar,            -- cli | csv
    score          double,
    tier           varchar,
    rank           integer,
    signal_types   varchar[],
    patterns       varchar,
    given_at       timestamp default current_timestamp
);

-- Firms found by `tripwire discover` that weren't in the universe: one row per firm per run
-- (latest wins). Companies only: never the people named in a filing.
create table if not exists bronze.raw_discovered (
    run_id         varchar not null,
    config_name    varchar not null,
    candidate_key  varchar not null,   -- sponsor key after dedupe ("landrock")
    name           varchar not null,   -- sponsor / firm name shown to people
    cik            varchar,            -- the firm's own CIK (8-K filers), never a fund's
    domain         varchar,
    domain_via     varchar,            -- form_8k | site_check | wire | given
    hq_state       varchar,
    firm_type      varchar,            -- reit | re_private_equity | re_investment_manager | ...
    confidence     double,
    status         varchar not null,   -- accepted | review | rejected
    reason         varchar,            -- plain words, e.g. "broker: arranges sales for others"
    sources        varchar[],          -- form_d | edgar_8k | wire
    evidence_urls  varchar[],
    vehicles       varchar[],          -- fund / issuer names that collapsed into this firm
    max_offering   double,
    first_seen     date,
    needs_domain   boolean,
    seen_at        timestamp default current_timestamp
);

-- Each `tripwire backtest`: one row per horizon (the site's headline numbers).
create table if not exists bronze.raw_backtest_results (
    config_name   varchar not null,
    horizon_days  integer not null,
    as_of         date,
    eligible      integer,
    top_n         integer,
    model_hits    integer,
    model_n       integer,
    hiring_hits   integer,
    hiring_n      integer,
    base_rate     double,
    random_p5     double,
    random_p95    double,
    computed_at   timestamp default current_timestamp
);

-- Each `tripwire discover`: the funnel counts (the site's /how page).
create table if not exists bronze.raw_discovery_runs (
    run_id        varchar not null,
    config_name   varchar not null,
    run_on        date,
    days          integer,
    candidates    integer,
    by_source     varchar,             -- JSON: {"form_d": 906, ...}
    known         integer,
    excluded      integer,
    after_dedupe  integer,
    accepted      integer,
    review        integer,
    rejected      integer,
    deferred      integer,
    recorded_at   timestamp default current_timestamp
);

-- Stage 9 eval labels from the label session: your grade of the account and its opener, and
-- whether the account is used to tune (tune) or only to measure (holdout).
create table if not exists bronze.raw_labels (
    config_name    varchar not null,
    company_id     varchar not null,
    company_name   varchar,
    label          varchar not null,   -- great | okay | poor
    verdict        varchar,            -- accept | dismiss
    opener_ok      varchar,            -- y | n | blank (no opener drafted)
    reason         varchar,
    split          varchar not null,   -- tune | holdout
    sample_group   varchar,            -- top20 | sample_26_150
    rank_at_label  integer,
    score_at_label double,
    session_file   varchar,
    labeled_at     timestamp default current_timestamp
);
"""

# Columns added after Stage 1; ALTER keeps existing databases working.
MIGRATIONS = [
    "alter table bronze.raw_feedback add column if not exists split varchar",
    "alter table bronze.raw_companies add column if not exists domain_via varchar",
    "alter table bronze.raw_companies add column if not exists domain_evidence varchar",
    "alter table bronze.raw_companies add column if not exists employees_source varchar",
    "alter table bronze.raw_companies add column if not exists externally_managed boolean",
    "alter table bronze.raw_companies add column if not exists manager_name varchar",
    "alter table bronze.raw_companies add column if not exists manager_evidence varchar",
    "alter table bronze.raw_companies add column if not exists business_focus varchar",
    "alter table bronze.raw_companies add column if not exists fit_override varchar",
    # Stage 5 Clay import: half-weight events, and the country / city the source gave.
    "alter table bronze.raw_events add column if not exists weight_factor double",
    "alter table bronze.raw_job_postings add column if not exists department varchar",
    "alter table bronze.raw_imported_postings add column if not exists location varchar",
    "alter table bronze.raw_events add column if not exists geography varchar",
    "alter table bronze.raw_events add column if not exists location varchar",
]

COMPANY_COLUMNS = (
    "run_id", "config_name", "source", "source_url", "name", "domain", "company_type",
    "employees", "hq_state", "ticker", "cik", "sic", "is_pilot",
    "domain_via", "domain_evidence", "employees_source", "externally_managed",
    "manager_name", "manager_evidence", "business_focus", "fit_override",
)  # fmt: skip

OVERRIDE_COLUMNS = ("config_name", "company_key", "field", "value", "via", "evidence")

HIRING_COLUMNS = (
    "run_id", "config_name", "company_key", "company_name", "hiring_status", "layer", "source",
    "board_url", "careers_url", "reason", "detected", "n_postings", "n_matching", "note",
)  # fmt: skip

POSTING_COLUMNS = (
    "run_id", "config_name", "company_key", "title", "url", "source_url", "source", "layer",
    "posted_at", "location", "matched_keywords", "via_label", "department",
)  # fmt: skip


EVENT_COLUMNS = (
    "run_id", "config_name", "company_key", "source", "item_kind", "headline", "source_url",
    "event_date", "label", "leader_title", "leader_match", "about_company", "classifier",
    "summary", "detail",
)  # fmt: skip


def connect(path: Path, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    if read_only:
        return duckdb.connect(str(path), read_only=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(BRONZE_DDL)
    for stmt in MIGRATIONS:
        con.execute(stmt)
    return con


def insert(
    con: duckdb.DuckDBPyConnection, table: str, columns: Sequence[str], rows: Iterable[Sequence]
) -> int:
    rows = [tuple(clean_text(v) if isinstance(v, str) else v for v in r) for r in rows]
    if rows:
        cols = ", ".join(columns)
        marks = ", ".join("?" for _ in columns)
        con.executemany(f"insert into {table} ({cols}) values ({marks})", rows)
    return len(rows)


def replace_companies(
    con: duckdb.DuckDBPyConnection, config_name: str, rows: Iterable[Sequence]
) -> int:
    """The universe is a snapshot: drop this config's old rows, insert the new ones."""
    con.execute("delete from bronze.raw_companies where config_name = ?", [config_name])
    return insert(con, "bronze.raw_companies", COMPANY_COLUMNS, rows)


def record_run(con: duckdb.DuckDBPyConnection, run: dict) -> None:
    cols = ", ".join(run)
    marks = ", ".join("?" for _ in run)
    con.execute(
        f"insert or replace into bronze.raw_runs ({cols}) values ({marks})", list(run.values())
    )


def overrides(
    con: duckdb.DuckDBPyConnection, config_name: str
) -> dict[tuple[str, str], tuple[str, str, str]]:
    """{(company_key, field): (value, via, evidence)}, latest import wins."""
    rows = con.execute(
        """select company_key, field, value, via, evidence from (
               select *, row_number() over (partition by company_key, field order by imported_at desc) rn
               from bronze.raw_overrides where config_name = ?) where rn = 1""",
        [config_name],
    ).fetchall()
    return {(k, f): (v, via, ev) for k, f, v, via, ev in rows}


def upsert_config(con: duckdb.DuckDBPyConnection, cfg) -> None:
    """Save the scoring settings dbt needs for this config (latest run wins)."""
    sig = cfg.signals
    con.execute(
        "insert or replace into bronze.raw_config (config_name, company_types, exclude_business_focus, "
        "employees_min, employees_max, min_fit, attention_budget, export_top_n, hiring_lookback_days, "
        "events_lookback_days, leader_lookback_days, updated_at) "
        "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)",
        [
            cfg.name,
            ",".join(cfg.fit.company_types),
            ",".join(cfg.fit.exclude_business_focus),
            cfg.fit.employees.min,
            cfg.fit.employees.max,
            cfg.fit.min_fit,
            cfg.output.attention_budget,
            cfg.output.export_top_n,
            sig.hiring.lookback_days,
            sig.events.lookback_days,
            sig.new_leader.lookback_days,
        ],
    )


def clean_stored_text(con: duckdb.DuckDBPyConnection) -> int:
    """One-time repair for rows stored before insert() cleaned text: non-breaking and thin
    spaces become plain spaces in every bronze text column. Returns rows changed."""
    changed = 0
    cols = con.execute(
        """select table_name, column_name from information_schema.columns
           where table_schema = 'bronze' and data_type = 'VARCHAR'"""
    ).fetchall()
    for table, col in cols:
        n = con.execute(
            f"""update bronze."{table}" set "{col}" = regexp_replace("{col}", '[\u00a0\u2007\u202f\u2009]', ' ', 'g')
                where regexp_matches("{col}", '[\u00a0\u2007\u202f\u2009]')"""
        ).fetchone()[0]
        changed += n
    return changed
