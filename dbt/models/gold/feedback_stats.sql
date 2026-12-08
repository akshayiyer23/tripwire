-- Acceptance rate of your verdicts per signal type and per pattern (latest verdict per firm).
-- feature = 'all' | 'type:<signal type>' | 'pattern:<pattern>'
-- Holdout verdicts from the label session are left out: they only measure, never tune.
with latest as (
    select *
    from {{ source('bronze', 'raw_feedback') }}
    where coalesce(split, 'tune') <> 'holdout'
    qualify row_number() over (partition by config_name, company_id order by given_at desc) = 1
),

features as (
    select config_name, company_id, verdict, 'all' as feature from latest
    union all
    select config_name, company_id, verdict, 'type:' || unnest(signal_types) from latest
    union all
    select config_name, company_id, verdict, 'pattern:' || trim(unnest(string_split(patterns, ',')))
    from latest
    where coalesce(patterns, '') <> ''
)

select
    config_name,
    feature,
    count(*) as n,
    count(*) filter (where verdict = 'accept') as accepted,
    count(*) filter (where verdict = 'dismiss') as dismissed,
    round(count(*) filter (where verdict = 'accept') / count(*), 3) as accept_rate
from features
group by all
