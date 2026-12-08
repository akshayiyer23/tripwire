-- Fails if a poor-fit account (gate closed) has any score: noise must not beat fit.
select * from {{ ref('account_scores') }} where not fit_gate and score <> 0
