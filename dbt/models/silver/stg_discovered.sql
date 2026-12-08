-- Firms found by `tripwire discover`: the latest verdict per firm, with the day it was first seen.
-- status: accepted (in the universe and scored) | review (a person decides) | rejected | deferred
select
    config_name,
    candidate_key,
    name,
    cik,
    lower(domain) as domain,
    domain_via,
    hq_state,
    firm_type,
    confidence,
    status,
    reason,
    sources,
    evidence_urls,
    vehicles,
    max_offering,
    min(first_seen) over (partition by config_name, candidate_key) as first_seen,
    needs_domain,
    seen_at
from {{ source('bronze', 'raw_discovered') }}
qualify row_number() over (partition by config_name, candidate_key order by seen_at desc) = 1
