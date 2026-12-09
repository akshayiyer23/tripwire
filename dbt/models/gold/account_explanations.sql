-- A plain-English "why now" and a score breakdown for every account, built from the scored signals
-- (no model writes these; every word comes from a signal headline or a fixed phrase).
-- A firm with any US signal is described by its US signals only; a non-US-only firm (the
-- watchlist) by what it has.
with sig as (
    select
        *,
        {{ is_non_us('geography', "coalesce(location, '') || ' ' || headline") }} as non_us
    from {{ ref('account_signal_points') }}
),

scope as (
    select config_name, company_id, bool_or(not non_us) as has_us
    from sig
    group by all
),

usable as (
    select s.*
    from sig s
    join scope c using (config_name, company_id)
    where not (c.has_us and s.non_us)
),

top_per_type as (
    select
        config_name,
        company_id,
        signal_type,
        arg_max(headline, points) as headline,
        max(points) as points,
        count(distinct lower(trim(headline))) as n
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
            when 'hiring' then
                'Hiring ' || n || ' relevant role' || case when n > 1 then 's' else '' end
                || ', led by ' || {{ nice_title('headline') }}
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
            case when s.patterns <> '' then 'Pattern: ' || s.patterns end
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
)

select
    * exclude (why_raw),
    -- end with one full stop, unless the last headline already ends with punctuation
    case
        when why_raw = '' or regexp_matches(why_raw, '[.!?]$') then why_raw
        else why_raw || '.'
    end as why_now
from raw
