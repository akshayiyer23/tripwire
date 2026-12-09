-- score = fit_gate x (fit_points + timing_points x bonus_multiplier x pattern_multiplier)
--         x lender_multiplier
--   lender_multiplier = lender_factor (seeds) for a commercial mortgage lender, else 1
--   bonus_multiplier   = 1 + multi_signal_bonus x (distinct timing signal types - 1)   (breadth)
--   pattern_multiplier = 1 + acceleration + combos, from seeds/scoring_params.csv:
--     acceleration  the last 30 days hold at least acceleration_min_signals signals and
--                   acceleration_ratio x the firm's 180-day monthly average ("signals picking up")
--     combos        fund close / raise + hiring = "deploying new capital";
--                   new leader + hiring = "new leader building a team"
--   display_score = the score capped at 100, for people; tiers and ranks use the score itself.
--   tier from seeds/tiers.csv (cut-offs set from the real score distribution); rank per config
with timing as (
    select
        config_name,
        company_id,
        sum(points) as timing_points,
        count(*) as n_signal_types,
        max(effective_date) as freshest_signal,
        max(case when signal_type = 'hiring' then points end) as hiring_points,
        max(case when signal_type = 'hiring' then headline end) as hiring_headline,
        max(case when signal_type = 'hiring' then source_url end) as hiring_url,
        max(case when signal_type = 'hiring' then effective_date end) as hiring_date,
        max(case when signal_type = 'hiring' then date_basis end) as hiring_date_basis,
        max(case when signal_type = 'hiring' then n_signals_of_type end) as hiring_matches,
        max(case when signal_type = 'acquisition_or_fund_close' then points end) as event_points,
        max(case when signal_type = 'acquisition_or_fund_close' then headline end) as event_headline,
        max(case when signal_type = 'acquisition_or_fund_close' then source_url end) as event_url,
        max(case when signal_type = 'acquisition_or_fund_close' then effective_date end) as event_date,
        max(case when signal_type = 'new_leader' then points end) as leader_points,
        max(case when signal_type = 'new_leader' then headline end) as leader_headline,
        max(case when signal_type = 'new_leader' then source_url end) as leader_url,
        max(case when signal_type = 'new_leader' then effective_date end) as leader_date
    from {{ ref('account_timing') }}
    group by all
),

params as (
    select
        max(case when param = 'multi_signal_bonus' then cast(value as double) end) as bonus,
        max(case when param = 'acceleration_bonus' then cast(value as double) end) as accel_bonus,
        max(case when param = 'acceleration_ratio' then cast(value as double) end) as accel_ratio,
        max(case when param = 'acceleration_min_signals' then cast(value as double) end) as accel_min,
        max(case when param = 'combo_capital_bonus' then cast(value as double) end) as combo_capital,
        max(case when param = 'combo_leader_bonus' then cast(value as double) end) as combo_leader,
        max(case when param = 'lender_factor' then cast(value as double) end) as lender_factor
    from {{ ref('scoring_params') }}
),

-- Pace and combinations, over every US signal inside its look-back (the same role posted twice
-- is one signal).
pace as (
    select
        config_name,
        company_id,
        count(distinct case when age_days <= 30 then sig_key end) as n_30d,
        count(distinct sig_key) as n_180d,
        bool_or(subtype in ('fund_close', 'fund_raise')) as has_fund,
        bool_or(signal_type = 'hiring') as has_hiring,
        bool_or(signal_type = 'new_leader') as has_leader
    from (
        select
            *,
            case when signal_type = 'hiring' then lower(trim(headline)) else signal_id end as sig_key
        from {{ ref('account_signal_points') }}
        -- patterns only count US signals (a Europe-based leader doesn't make a US team build)
        where not {{ is_non_us('geography', "coalesce(location, '') || ' ' || headline") }}
    )
    group by all
),

combined as (
    select
        f.*,
        coalesce(t.timing_points, 0) as timing_points,
        coalesce(t.n_signal_types, 0) as n_signal_types,
        1 + p.bonus * greatest(coalesce(t.n_signal_types, 0) - 1, 0) as bonus_multiplier,
        coalesce(pc.n_30d, 0) as signals_last_30d,
        coalesce(pc.n_180d, 0) as signals_in_window,
        case
            when coalesce(pc.n_30d, 0) >= p.accel_min
                and pc.n_30d >= p.accel_ratio * pc.n_180d / 6.0
                then p.accel_bonus
            else 0
        end as acceleration,
        case when pc.has_fund and pc.has_hiring then p.combo_capital else 0 end as combo_capital,
        case when pc.has_leader and pc.has_hiring then p.combo_leader else 0 end as combo_leader,
        -- a commercial mortgage lender (from its 10-K) lends against property more than it buys it
        case when f.business_focus = 'commercial_mortgage' then p.lender_factor else 1.0 end
            as lender_multiplier,
        t.* exclude (config_name, company_id, timing_points, n_signal_types)
    from {{ ref('account_fit') }} f
    left join timing t on t.config_name = f.config_name and t.company_id = f.company_id
    left join pace pc on pc.config_name = f.config_name and pc.company_id = f.company_id
    cross join params p
),

patterned as (
    select
        *,
        1 + acceleration + combo_capital + combo_leader as pattern_multiplier,
        concat_ws(
            ', ',
            case when acceleration > 0 then 'signals picking up' end,
            case when combo_capital > 0 then 'deploying new capital' end,
            case when combo_leader > 0 then 'new leader building a team' end
        ) as patterns
    from combined
),

scored as (
    select
        *,
        round(
            case
                when fit_gate
                    then (fit_points + timing_points * bonus_multiplier * pattern_multiplier)
                        * lender_multiplier
                else 0
            end,
            2
        ) as score
    from patterned
)

select
    s.*,
    least(100, round(s.score)) as display_score,
    (select tier from {{ ref('tiers') }} t where s.score >= t.min_score order by t.min_score desc limit 1) as tier,
    row_number() over (
        partition by s.config_name
        order by s.score desc, s.freshest_signal desc nulls last, s.name
    ) as rank
from scored s
