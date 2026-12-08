-- Fails if an account counts more than one signal of the same type.
select config_name, company_id, signal_type, count(*)
from {{ ref('account_timing') }}
group by all
having count(*) > 1
