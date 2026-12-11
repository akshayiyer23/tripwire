-- Stage 10 step 5: live lookups. Run once in the Supabase SQL editor (safe to re-run).

-- 1. Lookups are read and written by the server only (visitors type these names, like questions).
drop policy if exists anon_read on public.lookups;
revoke all on public.lookups from anon, authenticated;
grant all on public.lookups to service_role;

-- 2. What a lookup needs: the name asked, how it runs, what it cost, and why it failed.
alter table public.lookups add column if not exists query text;
alter table public.lookups add column if not exists domain text;
alter table public.lookups add column if not exists mode text not null default 'live';  -- live | daily
alter table public.lookups add column if not exists cost_usd double precision;
alter table public.lookups add column if not exists error text;
alter table public.lookups add column if not exists started_at timestamptz;
-- status: queued | running | done | failed | daily (waiting for the next daily run)
create index if not exists lookups_status on public.lookups (status, created_at);

notify pgrst, 'reload schema';

-- Checks (each should return no rows):
-- select grantee, privilege_type from information_schema.role_table_grants
--   where table_schema = 'public' and table_name = 'lookups' and grantee in ('anon', 'authenticated');
-- select policyname from pg_policies where tablename = 'lookups';
