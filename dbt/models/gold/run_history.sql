-- Run log for the dashboard and the eval report. Companies/cost/runtime per run.
select
    run_id,
    config_name,
    mode,
    dry_run,
    started_at,
    runtime_s,
    n_companies,
    n_excluded,
    http_calls,
    cache_hits,
    claude_usd,
    apollo_calls,
    status
from {{ source('bronze', 'raw_runs') }}
order by started_at desc
