-- Every timing signal (hiring + events) in one shape, with the date we score it by.
--   date_basis = posted       the board printed a posting date
--                assumed_age  no posted date (a board that doesn't print one, or Clay "unknown"):
--                             we assume it was unknown_age_days old (one half-life) when we first
--                             saw it, instead of pretending it was posted that day. confidence=low.
--                event        the filing / news date
-- weight_factor scales the signal type's weight:
--   hiring       1 for deal, asset / portfolio, IR and data / AI roles; hiring_half_role_factor for
--                corporate finance / accounting, tax and general IT / software
--   new leader   ceo_leader_factor for a CEO, times 0.5 when it takes effect months from now
--   events       0.5 for capital to redeploy (a $100M+ sale or financing), else 1
with weights as (
    select * from {{ ref('signal_weights') }}
),

params as (
    select
        max(case when param = 'ceo_leader_factor' then cast(value as double) end) as ceo_factor,
        max(case when param = 'hiring_half_role_factor' then cast(value as double) end) as half_role,
        max(case when param = 'hiring_intern_factor' then cast(value as double) end) as intern
    from {{ ref('scoring_params') }}
),

hiring as (
    select
        p.posting_id as signal_id,
        p.company_id,
        p.config_name,
        'hiring' as signal_type,
        p.source,
        regexp_replace(p.title, '\s*Req\s*#?\s*\d+', '', 'gi') as headline,  -- "Req# 588" is noise
        p.location,
        cast(null as varchar) as geography,
        case
            when regexp_matches(lower(p.title), '\bintern(ship)?s?\b|summer (analyst|associate|program)')
                then pr.intern  -- "2027 Summer Internship - Acquisitions"
            -- accounting / tax inside a full-weight team is still accounting ("Portfolio Accountant")
            when regexp_matches(lower(p.title), 'accountant|accounting|\btax\b|controller|treasury')
                then pr.half_role
            when regexp_matches(
                lower(p.title),
                -- "portfolio" only as investment work: portfolio management / manager / analyst
                'acquisition|invest|asset manag|portfolio (manag|analyst)|investor relations|underwrit'
                || '|\bdata\b|analytics|\bai\b|machine learning|artificial intelligence'
            ) then 1.0
            else pr.half_role  -- finance, IT, software, engineering, anything else on the list
        end as weight_factor,
        cast(null as varchar) as detail,
        coalesce(p.url, p.source_url) as source_url,
        coalesce(
            p.posted_at, cast(p.first_seen_at as date) - cast(w.unknown_age_days as integer)
        ) as effective_date,
        case when p.posted_at is not null then 'posted' else 'assumed_age' end as date_basis,
        -- the day we could first have known: a printed posting date, else the day we first saw it
        coalesce(p.posted_at, cast(p.first_seen_at as date)) as known_on,
        p.role_category as subtype,
        case
            when p.posted_at is null then 'low'
            when p.source = 'clay_predictleads' then 'normal'  -- first seen by a crawler, a real date
            else 'high'
        end as confidence,
        -- the label the site shows: core roles count full, support roles and interns count less
        case
            when regexp_matches(lower(p.title), '\bintern(ship)?s?\b|summer (analyst|associate|program)')
                then 'intern'
            when regexp_matches(lower(p.title), 'accountant|accounting|\btax\b|controller|treasury')
                then 'support'
            when regexp_matches(
                lower(p.title),
                'acquisition|invest|asset manag|portfolio (manag|analyst)|investor relations|underwrit'
                || '|\bdata\b|analytics|\bai\b|machine learning|artificial intelligence'
            ) then 'core'
            else 'support'
        end as role_weight
    from {{ ref('stg_job_postings') }} p
    cross join (select unknown_age_days from weights where signal_type = 'hiring') w
    cross join params pr
    where p.is_role_match
      -- leasing / property roles never count, whatever list matched them ("Tenant Portfolio")
      and not regexp_matches(lower(p.title), 'tenant|leasing|property portfolio')
),

-- A leader change Clay showed takes effect months from now, when the same change came from an
-- 8-K first (8-K summaries are dropped because they can name the person, so their date is lost).
leader_effective as (
    select
        config_name,
        md5(config_name || '|' || company_key) as company_id,
        lower(split_part(value, '|', 1)) as leader_title,
        cast(split_part(value, '|', 2) as date) as effective_on
    from {{ source('bronze', 'raw_overrides') }}
    where field = 'leader_effective'
    qualify row_number() over (partition by config_name, company_key, value order by imported_at desc) = 1
),

events as (
    select
        s.signal_id,
        s.company_id,
        s.config_name,
        s.signal_type,
        s.source,
        -- Leader headlines are templates: a role, never a person's name.
        case
            when s.signal_type = 'new_leader' then 'New ' || s.leader_title
            -- an 8-K item that only points back to an earlier 8-K: say what the item reports
            when regexp_matches(s.headline, '(?i)references? (a|an|the|its) (prior|previous|earlier) (8-k|form 8-k|current report)|as previously disclosed in the current report')
                then 'Completed a previously disclosed acquisition or disposition of assets (8-K Item 2.01)'
            -- a raw press-release title ("BRIXMOR PROPERTY GROUP & EVERVIEW PARTNERS") or one
            -- without the deal's numbers: say the checked summary of the deal instead
            when s.summary is not null and length(s.summary) > 20 and (
                not regexp_matches(s.headline, '[a-z]')
                or (not regexp_matches(s.headline, '\d') and regexp_matches(s.summary, '\d'))
            ) then s.summary
            -- a fund's legal wrapper means nothing to a reader: "Fund XI Global-TE Feeder, L.P.
            -- raised ..." -> "Fund XI Global raised ..."
            when s.source = 'form_d' then {{ clean_fund_name('s.headline') }}
            else s.headline
        end as headline,
        s.location,
        s.geography,  -- the country the source gave (Clay), else null
        s.weight_factor * case
            when s.signal_type = 'new_leader'
                and regexp_matches(lower(s.leader_title), 'chief executive|\bceo\b')
                then pr.ceo_factor
            else 1.0
        end * case
            when s.weight_factor = 1.0 and le.effective_on > {{ as_of() }} + 30 then 0.5
            else 1.0
        end as weight_factor,
        -- One-line summary written at labeling time (number-checked against the source; leader
        -- summaries are dropped because they can name the person).
        case when s.signal_type = 'new_leader' then null else s.summary end as detail,
        s.source_url,
        s.signal_date as effective_date,
        'event' as date_basis,
        s.signal_date as known_on,  -- filing / news date
        s.signal_subtype as subtype,  -- acquisition | fund_close | fund_raise | capital_redeploy | new_leader
        'high' as confidence,
        cast(null as varchar) as role_weight
    from {{ ref('stg_event_signals') }} s
    cross join params pr
    left join leader_effective le
        on le.config_name = s.config_name and le.company_id = s.company_id
        and s.signal_type = 'new_leader' and lower(s.leader_title) = le.leader_title
)

select * from hiring
where source_url is not null and effective_date is not null
union all
select * from events
where source_url is not null and effective_date is not null
