-- Latest hiring-waterfall result per company per config. A newer read that failed (a careers page
-- that timed out, a Claude cap hit in a lean CI run) never replaces a good read from the last 14
-- days: the good one stays until a later read succeeds or it ages out.
with ranked as (
    select
        *,
        row_number() over (partition by config_name, company_key order by checked_at desc) as rn_any,
        row_number() over (
            partition by config_name, company_key
            order by (hiring_status = 'checked') desc, checked_at desc
        ) as rn_good,
        max(checked_at) over (partition by config_name, company_key) as newest_at
    from {{ source('bronze', 'raw_hiring_checks') }}
),

latest as (
    select *, 1 as rn
    from ranked
    where (rn_good = 1 and hiring_status = 'checked' and checked_at >= newest_at - interval 14 day)
       or (rn_any = 1 and not exists (
           select 1 from ranked g
           where g.config_name = ranked.config_name and g.company_key = ranked.company_key
             and g.rn_good = 1 and g.hiring_status = 'checked' and g.checked_at >= g.newest_at - interval 14 day))
)

select
    md5(config_name || '|' || company_key) as company_id,
    config_name,
    company_key,
    company_name,
    hiring_status,
    layer,
    source,
    board_url,
    careers_url,
    reason,
    detected,
    n_postings,
    n_matching,
    note,
    run_id,
    checked_at
from latest
where rn = 1
