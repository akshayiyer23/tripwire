-- One row per distinct posting per company. Rules:
--   * no source_url -> dropped (every signal must be traceable)
--   * signal_date = the board's posted date when it gives one, else the first day we saw it
--     (date_kind says which, so nobody mistakes "first seen" for "posted")
with all_postings as (
    select
        run_id, config_name, company_key, title, url, source_url, source, layer, posted_at,
        location, matched_keywords, via_label, department, seen_at
    from {{ source('bronze', 'raw_job_postings') }}
    where source_url is not null and trim(source_url) <> '' and trim(title) <> ''
),

-- A posting is its URL. Some feeds give every job the same board URL (PredictLeads on UKG):
-- when one URL carries several titles in the same run, the title is part of the key too. A title
-- that changed between runs (a parser fix) stays one posting.
shared_urls as (
    select config_name, company_key, url
    from all_postings
    where url is not null
    group by config_name, company_key, run_id, url
    having count(distinct lower(trim(title))) > 1
),

keyed as (
    select
        a.* exclude (run_id),
        md5(
            a.config_name || '|' || a.company_key || '|'
            || coalesce(a.url, lower(trim(a.title)))
            || case when s.url is not null then '|' || lower(trim(a.title)) else '' end
        ) as posting_id
    from all_postings a
    left join (select distinct * from shared_urls) s
        on s.config_name = a.config_name and s.company_key = a.company_key and s.url = a.url
),

agg as (
    select
        posting_id,
        min(seen_at) as first_seen_at,
        max(seen_at) as last_seen_at
    from keyed
    group by posting_id
),

-- The latest sighting, but a sighting that matched a role rule beats one that didn't: the same
-- URL can come from a board read (config keywords) and from Clay (corporate-role list).
latest as (
    select
        *,
        row_number() over (
            partition by posting_id order by (matched_keywords is not null) desc, seen_at desc
        ) as rn
    from keyed
)

select
    l.posting_id,
    md5(l.config_name || '|' || l.company_key) as company_id,
    l.config_name,
    l.company_key,
    l.title,
    l.url,
    l.source_url,
    l.source,
    l.layer,
    l.location,
    l.department,  -- team / category when the feed gives one (Jobvite, Taleo, Phenom, ...)
    -- seniority and role category from the title (same words everywhere, so they compare)
    case
        when regexp_matches(lower(l.title), '\bchief\b|\bhead of\b|\bpresident\b|\bevp\b|\bsvp\b|\bvp\b|vice president|managing director|\bprincipal\b|\bpartner\b') then 'executive'
        when regexp_matches(lower(l.title), '\bdirector\b|\blead\b|\bmanager\b|\bsenior\b|\bsr\.?\b|\bstaff\b') then 'senior'
        when regexp_matches(lower(l.title), '\bintern|\bsummer\b|\bentry\b|\bjunior\b|\bassistant\b|\bcoordinator\b|\btrainee\b') then 'entry'
        else 'mid'
    end as seniority,
    case
        when regexp_matches(lower(l.title), 'acquisition|invest|underwrit|capital markets|originat') then 'investments'
        when regexp_matches(lower(l.title), 'tenant|leasing|property portfolio') then 'property_operations'
        when regexp_matches(lower(l.title), 'asset manag|portfolio (manag|analyst)') then 'asset_portfolio_management'
        when regexp_matches(lower(l.title), 'investor relations|fund reporting') then 'investor_relations'
        when regexp_matches(lower(l.title), '\bdata\b|analytics|\bai\b|machine learning|artificial intelligence') then 'data_ai'
        when regexp_matches(lower(l.title), 'accountant|accounting|\btax\b|controller|treasury|financ') then 'finance_accounting'
        when regexp_matches(lower(l.title), 'software|engineer|developer|technology|\bsystems\b|network|cyber|cloud') or regexp_matches(l.title, '\bIT\b') then 'it_software'
        when regexp_matches(lower(l.title), 'maintenance|leasing|porter|custodian|resident|community|superintendent|property manager|facilit|store|warehouse|groundskeep|housekeep') then 'property_operations'
        else 'other'
    end as role_category,
    l.matched_keywords,
    l.matched_keywords is not null as is_role_match,
    l.via_label,
    l.posted_at,
    a.first_seen_at,
    a.last_seen_at,
    coalesce(l.posted_at, cast(a.first_seen_at as date)) as signal_date,
    case when l.posted_at is not null then 'posted' else 'first_seen' end as date_kind
from latest l
join agg a using (posting_id)
where l.rn = 1
