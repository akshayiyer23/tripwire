-- One row per distinct event per company (latest label wins). Includes non-signals
-- ("other", "disposition") so the eval can measure labeling precision.
--
-- EDGAR, Form D and newsroom events are re-collected in full every run (each has its own
-- look-back window), so only the latest run counts: an event that older, looser rules
-- produced must disappear once the rules are fixed. PR Newswire feeds only cover ~3 days,
-- so for that source every run's items are kept and history accumulates. Clay imports are
-- separate from runs: the latest import replaces the earlier ones. History backfills
-- (`tripwire backfill`) add older SEC events, and `tripwire discover` adds events for the firms it
-- found; duplicates of daily-run events collapse below.
with latest_run as (
    select config_name, max(run_id) as run_id
    from {{ source('bronze', 'raw_events') }}
    where source not in ('prnewswire', 'clay') and run_id not like 'backfill-%'
      and run_id not like 'discovery-%'
    group by config_name
),

latest_clay as (
    select config_name, max(run_id) as run_id
    from {{ source('bronze', 'raw_events') }}
    where source = 'clay'
    group by config_name
),

current_events as (
    select e.*
    from {{ source('bronze', 'raw_events') }} e
    left join latest_run l on l.config_name = e.config_name
    left join latest_clay c on c.config_name = e.config_name
    where e.source = 'prnewswire'
       or e.run_id like 'backfill-%'  -- history backfills add to the daily run, never replace it
       or e.run_id like 'discovery-%'  -- so do discovery runs (newly found firms)
       or (e.source = 'clay' and e.run_id = c.run_id)
       or (e.source not in ('prnewswire', 'clay') and e.run_id = l.run_id)
),

ranked as (
    select
        *,
        md5(config_name || '|' || company_key || '|' || source || '|' || coalesce(source_url, '')
            || '|' || item_kind || '|' || coalesce(lower(trim(headline)), '')) as event_id,
        row_number() over (
            partition by config_name, company_key, source, source_url, item_kind, lower(trim(headline))
            order by seen_at desc
        ) as rn
    from current_events
)

select
    event_id,
    md5(config_name || '|' || company_key) as company_id,
    config_name,
    company_key,
    source,
    item_kind,
    headline,
    source_url,
    event_date,
    label,
    leader_title,
    coalesce(leader_match, false) as leader_match,
    coalesce(about_company, true) as about_company,
    classifier,
    summary,
    detail,
    coalesce(weight_factor, 1.0) as weight_factor,
    geography,
    location,
    seen_at
from ranked
where rn = 1
