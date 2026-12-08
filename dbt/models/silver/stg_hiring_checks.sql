-- Latest hiring-waterfall result per company per config.
with latest as (
    select
        *,
        row_number() over (partition by config_name, company_key order by checked_at desc) as rn
    from {{ source('bronze', 'raw_hiring_checks') }}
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
