-- One clean row per company per config.
-- Duplicate key: CIK if we have one, else domain, else the lowercased name.
with ranked as (
    select
        *,
        coalesce('cik:' || cik, 'domain:' || lower(domain), 'name:' || lower(trim(name))) as dedup_key,
        row_number() over (
            partition by config_name,
                coalesce('cik:' || cik, 'domain:' || lower(domain), 'name:' || lower(trim(name)))
            order by case source when 'seed' then 0 else 1 end, loaded_at desc
        ) as rn
    from {{ source('bronze', 'raw_companies') }}
),

-- Hiring volume: all open jobs a crawler saw (PredictLeads via Clay). For the dashboard; not scored.
job_counts as (
    select config_name, company_key, cast(value as integer) as hiring_volume,
        cast(imported_at as date) as hiring_volume_as_of
    from {{ source('bronze', 'raw_overrides') }}
    where field = 'job_count_total'
    qualify row_number() over (partition by config_name, company_key order by imported_at desc) = 1
),

-- Firms `tripwire discover` added: the day each was first seen
discovered as (
    select config_name, name, min(first_seen) as first_seen
    from {{ source('bronze', 'raw_discovered') }}
    where status = 'accepted'
    group by all
),

-- HQ state found outside the seed / EDGAR (e.g. Clay), with its evidence. Latest row wins.
hq_overrides as (
    select config_name, company_key, upper(value) as hq_state
    from {{ source('bronze', 'raw_overrides') }}
    where field = 'hq_state'
    qualify row_number() over (partition by config_name, company_key order by imported_at desc) = 1
)

select
    md5(r.config_name || '|' || r.dedup_key) as company_id,
    r.config_name,
    r.name,
    lower(domain)  as domain,
    company_type,
    employees,
    coalesce(r.hq_state, h.hq_state) as hq_state,
    upper(ticker)  as ticker,
    cik,
    sic,
    source,
    source_url,
    domain_via,
    domain_evidence,
    employees_source,
    coalesce(externally_managed, false) as externally_managed,
    manager_name,
    manager_evidence,
    business_focus,
    fit_override,
    is_pilot,
    j.hiring_volume,
    j.hiring_volume_as_of,
    run_id,
    loaded_at,
    source = 'discovery' as is_discovered,
    d.first_seen as discovered_on
from ranked r
left join job_counts j on j.config_name = r.config_name and j.company_key = r.dedup_key
left join hq_overrides h on h.config_name = r.config_name and h.company_key = r.dedup_key
left join discovered d on d.config_name = r.config_name and r.source = 'discovery'
    and lower(trim(d.name)) = lower(trim(r.name))
where rn = 1
