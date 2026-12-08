-- Events that count as buying signals. No source URL or no date -> not a signal.
--   acquisition_or_fund_close: the company bought something, or closed / raised a fund
--   new_leader:                someone was appointed to one of the config's leader titles
-- A fund files one Form D per vehicle (the main fund, its feeder, an offshore parallel): those
-- are one raise, so only one is kept (the main fund) per firm, fund name and 30-day window.
with signals as (
select
    event_id as signal_id,
    company_id,
    config_name,
    company_key,
    case
        when label in ('acquisition', 'fund_close', 'fund_raise', 'capital_redeploy')
            then 'acquisition_or_fund_close'
        when label = 'new_leader' then 'new_leader'
    end as signal_type,
    label as signal_subtype,
    source,
    headline,
    summary,
    leader_title,
    source_url,
    weight_factor,
    geography,
    location,
    event_date as signal_date
from {{ ref('stg_events') }}
where about_company
  and source_url is not null and trim(source_url) <> ''
  and event_date is not null
  and (
      label in ('acquisition', 'fund_close', 'fund_raise', 'capital_redeploy')
      or (label = 'new_leader' and leader_match)
  )
),

keyed as (
    select
        *,
        case when source = 'form_d' then trim(regexp_replace(regexp_replace(lower(headline),
            -- "... Trust-V Feeder, LP launched a new fund" -> "heitman core-plus real estate storage trust-v"
            '\s*(launched|raised|closed|filed)\b.*$', ''),
            '[\s,-]*\b(feeder|offshore|onshore|parallel|blocker|aiv|master|domestic|international|cayman|delaware|(?:l\.?p\.?|llc|l\.?l\.?c\.?|ltd|inc)\.?)\b|[(),.]', '', 'g'))
        end as fund_key,
        regexp_matches(lower(headline), '\b(feeder|offshore|parallel|blocker|aiv)\b') as is_vehicle
    from signals
)

select * exclude (fund_key, is_vehicle)
from keyed k
where fund_key is null
   or not exists (
       select 1 from keyed o
       where o.config_name = k.config_name and o.company_id = k.company_id
         and o.fund_key = k.fund_key and o.signal_id <> k.signal_id
         and abs(date_diff('day', o.signal_date, k.signal_date)) <= 30
         -- keep the main fund; between two of the same kind, the earliest filing
         and (o.is_vehicle, o.signal_date, o.signal_id) < (k.is_vehicle, k.signal_date, k.signal_id)
   )
