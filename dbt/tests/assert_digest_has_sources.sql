-- Fails if a digest account's signal has no source URL (no source = no signal).
select * from {{ ref('digest_top') }}
where (hiring_points is not null and hiring_url is null)
   or (event_points is not null and event_url is null)
   or (leader_points is not null and leader_url is null)
