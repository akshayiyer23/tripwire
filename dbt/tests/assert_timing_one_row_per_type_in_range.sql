-- account_timing: one row per firm and signal type, and points between 0 and that type's weight
-- (hiring's diminishing returns are capped at its weight).
with t as (
    select t.*, w.weight
    from {{ ref('account_timing') }} t
    join {{ ref('signal_weights') }} w using (signal_type)
)

select config_name, company_id, signal_type, 'duplicate' as problem
from t
group by all
having count(*) > 1

union all

select config_name, company_id, signal_type, 'points out of range: ' || points
from t
where points < 0 or points > weight + 0.01
