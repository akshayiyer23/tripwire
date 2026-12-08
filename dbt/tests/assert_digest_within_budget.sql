-- Fails if any config's digest has more accounts than its attention budget.
select d.config_name, count(*) as n, max(c.attention_budget) as budget
from {{ ref('digest_top') }} d
join {{ source('bronze', 'raw_config') }} c on c.config_name = d.config_name
group by d.config_name
having count(*) > max(c.attention_budget)
