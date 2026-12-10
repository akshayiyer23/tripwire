-- Grants. New Supabase projects don't grant table privileges automatically for tables created in
-- SQL, so the roles get exactly what they need here. Paste into the SQL editor and run once.
--
--   anon / authenticated (the browser's publishable key): read the site's public tables, nothing
--     else; RLS policies from 0001 still apply on top. No access to the private schema at all.
--   service_role (the secret key: publish, snapshots, the site's server routes): everything.

grant usage on schema public to anon, authenticated, service_role;

grant select on public.firms, public.signals, public.daily_changes, public.discovery_funnel,
    public.backtest, public.eval_summary, public.runs, public.source_health, public.weights,
    public.site_stats, public.lookups, public.answers
    to anon, authenticated;

grant all on all tables in schema public to service_role;
grant usage, select on all sequences in schema public to service_role;

-- private: the service role only
grant usage on schema private to service_role;
grant all on all tables in schema private to service_role;
revoke all on schema private from anon, authenticated, public;
revoke all on all tables in schema private from anon, authenticated, public;

-- after exposing "private" in Settings -> API, make PostgREST pick up the changes now
notify pgrst, 'reload schema';

-- Check (should list service_role only for private, and no anon / authenticated row):
-- select grantee, table_name, privilege_type from information_schema.role_table_grants
-- where table_schema = 'private' order by 1, 2, 3;
-- select has_schema_privilege('anon', 'private', 'USAGE') as anon_can_use_private;  -- false
