-- Display scores read 0-100; the pattern multiplier never lowers a score.
select company_id from {{ ref('account_scores') }}
where display_score > 100 or display_score < 0 or pattern_multiplier < 1
