-- Point in time: a score only uses signals we could have known on the scoring date.
select signal_id from {{ ref('account_signal_points') }}
where known_on > {{ as_of() }}
