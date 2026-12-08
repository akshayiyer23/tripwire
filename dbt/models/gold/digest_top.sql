-- The attention budget: at most N accounts per config for the morning digest.
-- Only tier A/B accounts with at least one timing signal qualify (fit alone isn't "why now").
select s.*
from {{ ref('account_scores') }} s
join {{ source('bronze', 'raw_config') }} c on c.config_name = s.config_name
where s.tier in ('A', 'B') and s.n_signal_types >= 1
qualify row_number() over (partition by s.config_name order by s.rank) <= c.attention_budget
