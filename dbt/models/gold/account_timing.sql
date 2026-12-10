-- Points per account per signal type, from account_signal_points (each signal already decayed):
--   deal / fund, new leader   the strongest one counts (40 job posts can't outweigh a fund close)
--   hiring                    diminishing returns over distinct roles: 1st role full, 2nd adds
--                             hiring_second_role_factor, 3rd+ add hiring_more_roles_factor each,
--                             capped at the hiring weight (40)
-- The headline, link and date shown are the strongest signal's.
with params as (
    select
        max(case when param = 'hiring_second_role_factor' then cast(value as double) end) as second,
        max(case when param = 'hiring_more_roles_factor' then cast(value as double) end) as more,
        max(case when param = 'low_confidence_hiring_cap' then cast(value as double) end) as low_cap
    from {{ ref('scoring_params') }}
),

-- the same title posted in several places is one role
distinct_roles as (
    select *
    from {{ ref('account_signal_points') }}
    where scored  -- non-US signals never score
    qualify row_number() over (
        partition by config_name, company_id, signal_type,
            case when signal_type = 'hiring' then lower(trim(headline)) else signal_id end
        order by points desc, effective_date desc
    ) = 1
),

ranked as (
    select
        *,
        row_number() over (
            partition by config_name, company_id, signal_type
            order by points desc, effective_date desc, signal_id
        ) as rn,
        count(*) over (partition by config_name, company_id, signal_type) as n_signals_of_type
    from distinct_roles
),

totals as (
    select
        r.config_name,
        r.company_id,
        r.signal_type,
        least(
            sum(
                r.points * case
                    when r.rn = 1 then 1.0
                    when r.signal_type <> 'hiring' then 0.0
                    when r.rn = 2 then p.second
                    else p.more
                end
            ),
            -- hiring with only undated (low-confidence) jobs is capped lower
            case
                when r.signal_type = 'hiring' and not bool_or(r.confidence <> 'low') then max(p.low_cap)
                else max(r.weight)
            end
        ) as type_points
    from ranked r
    cross join params p
    group by r.config_name, r.company_id, r.signal_type
)

select
    r.config_name,
    r.company_id,
    r.signal_type,
    round(t.type_points, 2) as points,
    r.age_days,
    r.effective_date,
    r.date_basis,
    r.confidence,
    r.headline,
    r.source_url,
    r.source,
    r.n_signals_of_type
from ranked r
join totals t using (config_name, company_id, signal_type)
where r.rn = 1
