-- A plain-English "why now" and a score breakdown for every account, built from the scored signals
-- (no model writes these; every word comes from a signal headline or a fixed phrase).
-- Only scored signals are described: non-US ones never score, so they never explain a score.
with usable as (
    select * from {{ ref('account_signal_points') }} where scored
),

non_us_only as (
    select config_name, company_id
    from {{ ref('account_signal_points') }}
    group by all
    having not bool_or(scored)
),

-- Hiring leads with its strongest role: a key role (deal, asset management, IR, data / AI) before
-- a support role (accounting, tax, general IT), before an intern; inside each, by points.
top_per_type as (
    select
        config_name,
        company_id,
        signal_type,
        arg_max(
            headline,
            case role_weight when 'core' then 3 when 'support' then 2 when 'intern' then 1 else 3 end
                * 1000 + points
        ) as headline,
        max(points) as points,
        count(distinct lower(trim(headline))) as n,
        count(distinct case when coalesce(role_weight, 'core') = 'core' then lower(trim(headline)) end) as n_core,
        count(distinct case when role_weight = 'support' then lower(trim(headline)) end) as n_support,
        count(distinct case when role_weight = 'intern' then lower(trim(headline)) end) as n_intern
    from usable
    group by all
),

-- one short sentence per signal type, then joined strongest first (by points)
phrases as (
    select
        config_name,
        company_id,
        points,
        case signal_type
            -- "Hiring 4 key roles and 4 interns, led by ..." / "Hiring 1 key role: ...";
            -- support roles are never called key
            when 'hiring' then
                'Hiring ' || regexp_replace(concat_ws(', ',
                    case when n_core > 0 then n_core || ' key role' || case when n_core > 1 then 's' else '' end end,
                    case when n_support > 0 then n_support || ' support role' || case when n_support > 1 then 's' else '' end end,
                    case when n_intern > 0 then n_intern || ' intern' || case when n_intern > 1 then 's' else '' end end
                ), ', ([^,]*)$', ' and \1')
                || case when n = 1 then ': ' else ', led by ' end || {{ nice_title('headline') }}
            when 'new_leader' then 'Named a ' || lower(left(headline, 1)) || substr(headline, 2)
            -- a long headline ends at its last full clause: never mid-word, never "..."
            else case
                when length(headline) <= 170 then rtrim(headline, '.')
                when regexp_matches(left(headline, 170), ',') then regexp_replace(left(headline, 170), ',[^,]*$', '')
                -- no comma: cut at a word, then drop dangling small words ("... million to a")
                else regexp_replace(
                    regexp_replace(left(headline, 170), '\s+\S*$', ''),
                    '(\s+(to|a|an|the|and|or|of|for|with|in|from|by|at|on|its|their))+$', '', 'i'
                )
            end
        end as phrase
    from top_per_type
),

parts as (
    select config_name, company_id, string_agg(phrase, '. ' order by points desc) as signals_text
    from phrases
    group by all
),

raw as (
    select
        s.config_name,
        s.company_id,
        s.name,
        s.rank,
        s.tier,
        s.score,
        s.display_score,
        concat_ws(
            '. ',
            p.signals_text,
            case when s.patterns <> '' then 'Pattern: ' || s.patterns end,
            case when n.company_id is not null then 'No US signal yet; recent activity is outside the US (not scored)' end
        ) as why_raw,
        case
            when not s.fit_gate then 'score 0: ' || s.fit_reason
            else printf(
                '%.1f = fit %.0f + timing %.1f (hiring %.1f, deal/fund %.1f, leader %.1f) x breadth %.2f x patterns %.2f',
                s.score, s.fit_points, s.timing_points, coalesce(s.hiring_points, 0),
                coalesce(s.event_points, 0), coalesce(s.leader_points, 0), s.bonus_multiplier,
                s.pattern_multiplier
            ) || case when s.lender_multiplier < 1
                then printf(', then x lender %.2f (mostly lends, does not buy)', s.lender_multiplier) else '' end
        end as score_breakdown
    from {{ ref('account_scores') }} s
    left join parts p on p.config_name = s.config_name and p.company_id = s.company_id
    left join non_us_only n on n.config_name = s.config_name and n.company_id = s.company_id
)

select
    * exclude (why_raw),
    -- end with one full stop, unless the last headline already ends with punctuation
    case
        when why_raw = '' or regexp_matches(why_raw, '[.!?]$') then why_raw
        else why_raw || '.'
    end as why_now
from raw
