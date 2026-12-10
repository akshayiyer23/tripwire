-- Every signal inside its look-back, with its decayed points:
--   points = weight x weight_factor x 2^(-age_days / half_life_days)
-- account_timing keeps the strongest scored one per type. Signals outside the US stay here (shown,
-- marked "non-US, not scored") but never score: tripwire ranks US buyers.
with cfg as (
    select * from {{ source('bronze', 'raw_config') }}
),

scored as (
    select
        s.*,
        greatest(date_diff('day', s.effective_date, {{ as_of() }}), 0) as age_days,
        case s.signal_type
            when 'hiring' then c.hiring_lookback_days
            when 'acquisition_or_fund_close' then c.events_lookback_days
            when 'new_leader' then c.leader_lookback_days
        end as lookback_days,
        w.weight,
        w.half_life_days
    from {{ ref('account_signals') }} s
    join cfg c on c.config_name = s.config_name
    join {{ ref('signal_weights') }} w on w.signal_type = s.signal_type
)

select
    *,
    weight * weight_factor * pow(2, -age_days / half_life_days) as points,
    not {{ is_non_us('geography', "concat_ws(' ', location, headline, detail)") }} as scored
from scored
where age_days <= lookback_days
  and known_on <= {{ as_of() }}  -- point in time: nothing we couldn't have known on that day
