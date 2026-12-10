-- tripwire on Supabase. Paste into the SQL editor once (Dashboard -> SQL -> New query -> Run).
--
-- public schema: what the site shows. Companies and signals only, never people. Row level
--   security is on for every table. The browser's publishable key (sb_publishable_..., the anon
--   role) may only SELECT. All writes come from `tripwire publish` (CI or local) with the secret
--   key (sb_secret_..., the service_role role), which bypasses RLS.
-- private schema: the room (buyer titles, drafts, the review queue). Add "private" to Settings ->
--   API -> Exposed schemas so `tripwire publish --private` can write it over REST with the
--   service role. The anon and authenticated roles get no grants and RLS has no policies, so they
--   can't read a row; only the service role (server side) can.

-- -- public -------------------------------------------------------------------------------------

create table if not exists public.firms (
    id              text primary key,          -- slug + short hash, stable across runs
    name            text not null,             -- the name people use
    domain          text,
    hq_state        text,
    company_type    text,
    property_types  text[] not null default '{}', -- approximate: from 10-K words, SIC and fund names
    score           double precision not null,
    display_score   integer not null,
    tier            text not null,
    rank            integer not null,
    why_now         text,
    patterns        text,
    score_breakdown text,
    hiring_points   double precision,
    event_points    double precision,
    leader_points   double precision,
    fit_points      double precision,
    hiring_volume   integer,
    is_discovered   boolean not null default false,
    discovered_on   date,
    is_lender       boolean not null default false,
    publish_id      text,
    published_at    timestamptz not null default now()
);

create table if not exists public.signals (
    id            text primary key,
    firm_id       text not null references public.firms (id) on delete cascade,
    signal_type   text not null,               -- hiring | acquisition_or_fund_close | new_leader
    subtype       text,                        -- role category or event label
    headline      text not null,
    amount_usd    double precision,
    signal_date   date,
    source_url    text not null,
    source        text,
    points        double precision,
    geography     text,
    location      text,
    publish_id    text
);
create index if not exists signals_firm on public.signals (firm_id);
create index if not exists signals_date on public.signals (signal_date desc);

create table if not exists public.daily_changes (
    id           bigint generated always as identity primary key,
    day          date not null,
    firm_id      text,
    firm_name    text,
    change_type  text not null,                -- new_signal | moved_up | moved_down | new_a | entered_top | discovered
    detail       text
);
create index if not exists daily_changes_day on public.daily_changes (day desc);

create table if not exists public.discovery_funnel (
    run_id        text primary key,
    run_on        date not null,
    candidates    integer,
    by_source     jsonb,
    known         integer,
    excluded      integer,
    after_dedupe  integer,
    accepted      integer,
    review        integer,
    rejected      integer,
    deferred      integer,
    rejected_by_reason jsonb
);

create table if not exists public.backtest (
    horizon_days  integer primary key,
    as_of         date,
    top_n         integer,
    model_rate    double precision,
    model_ci_lo   double precision,
    model_ci_hi   double precision,
    base_rate     double precision,
    lift          double precision,
    lift_ci_lo    double precision,
    lift_ci_hi    double precision,
    eligible      integer,
    computed_at   timestamptz not null default now()
);

create table if not exists public.eval_summary (
    metric        text primary key,            -- e.g. pairwise_all, pairwise_holdout
    model         double precision,
    model_ci_lo   double precision,
    model_ci_hi   double precision,
    baseline      double precision,
    baseline_ci_lo double precision,
    baseline_ci_hi double precision,
    n             integer,
    caveats       text,
    computed_at   timestamptz not null default now()
);

create table if not exists public.runs (
    run_id        text primary key,
    mode          text,
    started_at    timestamptz,
    finished_at   timestamptz,
    status        text,
    runtime_s     double precision,
    claude_usd    double precision,
    http_calls    integer,
    n_companies   integer
);

create table if not exists public.source_health (
    source         text primary key,
    kind           text,                       -- jobs | events | import
    read           integer,
    total          integer,
    rate           double precision,
    last_refreshed timestamptz
);

create table if not exists public.weights (
    signal_type    text primary key,
    weight         double precision,
    half_life_days double precision,
    lookback_days  integer,
    note           text
);

create table if not exists public.site_stats (
    key    text primary key,
    value  double precision,
    caption text
);

-- written by the site (server) and the lookup worker, read by the site
create table if not exists public.lookups (
    id          text primary key,
    query_hash  text not null,
    status      text not null,                -- queued | running | done | failed
    progress    jsonb not null default '[]',
    result      jsonb,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);
create index if not exists lookups_hash on public.lookups (query_hash, created_at desc);

create table if not exists public.answers (
    id          text primary key,
    question    text not null,
    answer      jsonb not null,
    created_at  timestamptz not null default now()
);

create table if not exists public.agent_log (
    id          bigint generated always as identity primary key,
    ts          timestamptz not null default now(),
    ip_hash     text,
    question    text,
    tools       jsonb,
    latency_ms  integer,
    cost_usd    double precision
);

-- RLS: on everywhere. The publishable key (anon role) may read the site's data; nothing else.
do $$
declare t text;
begin
    foreach t in array array['firms','signals','daily_changes','discovery_funnel','backtest',
                             'eval_summary','runs','source_health','weights','site_stats',
                             'lookups','answers','agent_log']
    loop
        execute format('alter table public.%I enable row level security', t);
    end loop;
    foreach t in array array['firms','signals','daily_changes','discovery_funnel','backtest',
                             'eval_summary','runs','source_health','weights','site_stats',
                             'lookups','answers']
    loop
        execute format('drop policy if exists anon_read on public.%I', t);
        execute format('create policy anon_read on public.%I for select to anon, authenticated using (true)', t);
    end loop;
end $$;
-- agent_log has no read policy: only the service role sees it.

-- -- private ------------------------------------------------------------------------------------

create schema if not exists private;
revoke all on schema private from anon, authenticated;

create table if not exists private.room_accounts (
    firm_id       text primary key,
    rank          integer,
    buyer_title   text,                        -- a title, never a name
    opener        text,
    follow_up     text,
    send_window   text,
    published_at  timestamptz not null default now()
);

create table if not exists private.review_queue (
    candidate_key text primary key,
    name          text not null,
    firm_type     text,
    confidence    double precision,
    reason        text,
    evidence_url  text,
    max_offering  double precision,
    first_seen    date
);

alter table private.room_accounts enable row level security;
alter table private.review_queue enable row level security;
grant usage on schema private to service_role;
grant all on all tables in schema private to service_role;
revoke all on all tables in schema private from anon, authenticated;

-- -- storage: the database snapshot the CI run and the lookup worker start from ------------------

insert into storage.buckets (id, name, public)
values ('snapshots', 'snapshots', false)
on conflict (id) do nothing;
