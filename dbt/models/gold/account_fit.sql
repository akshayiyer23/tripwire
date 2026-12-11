-- Fit = type_match x size_match (never decays). See src/tripwire/fit.py for the same rule.
with cfg as (
    select
        *,
        string_split(company_types, ',') as types_list,
        string_split(coalesce(exclude_business_focus, ''), ',') as excluded_focus
    from {{ source('bronze', 'raw_config') }}
),

matched as (
    select
        c.company_id,
        c.config_name,
        c.name,
        c.company_type,
        c.employees,
        c.business_focus,
        c.fit_override,
        c.externally_managed,
        c.source,
        case
            when c.fit_override = 'poor' then 0.0
            when c.fit_override = 'good' then 1.0
            when c.business_focus is not null and list_contains(g.excluded_focus, c.business_focus) then 0.0
            when list_contains(g.types_list, c.company_type) then 1.0
            else 0.0
        end as type_match,
        case
            when c.employees is null then 0.5
            when c.employees between g.employees_min and g.employees_max then 1.0
            else 0.0
        end as size_match,
        g.min_fit,
        g.employees_min,
        g.employees_max,
        list_contains(g.excluded_focus, c.business_focus) as focus_excluded,
        list_contains(g.types_list, c.company_type) as type_in_icp
    from {{ ref('stg_companies') }} c
    join cfg g on g.config_name = c.config_name
    -- tripwire tracks commercial real estate: farmland and timber REITs (read from the 10-K) are
    -- never scored or listed. They stay in stg_companies, so discovery still knows them.
    where coalesce(c.business_focus, '') not in ('farmland', 'timber')
)

select
    company_id,
    config_name,
    name,
    company_type,
    employees,
    business_focus,
    externally_managed,
    source,
    type_match,
    size_match,
    type_match * size_match as fit_score,
    type_match * size_match >= min_fit as fit_gate,
    (select weight from {{ ref('signal_weights') }} where signal_type = 'fit') * type_match * size_match as fit_points,
    case
        when fit_override is not null then 'manual override: ' || fit_override
        when coalesce(focus_excluded, false) then 'excluded focus: ' || business_focus
        when not coalesce(type_in_icp, false) then 'type not in ICP: ' || coalesce(company_type, 'unknown')
        when employees is null then 'size unknown'
        when employees between employees_min and employees_max then employees || ' employees'
        else employees || ' employees (outside ' || employees_min || '-' || employees_max || ')'
    end as fit_reason
from matched
