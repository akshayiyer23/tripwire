-- Stage 10 step 3: the Ask agent.
-- Run once in the Supabase SQL editor (safe to re-run).

-- 1. Answers are served one at a time by id, from the server (secret key). The publishable key
--    can no longer list them, so nobody can read other people's questions.
drop policy if exists anon_read on public.answers;
revoke all on public.answers from anon, authenticated;
grant all on public.answers to service_role;

-- 2. The answer cache: a repeated question for the same published data is answered from here.
alter table public.answers add column if not exists question_hash text;
alter table public.answers add column if not exists publish_id text;
create index if not exists answers_hash on public.answers (question_hash, created_at desc);

-- 3. The agent log: a hash of the IP only, never the IP itself.
alter table public.agent_log add column if not exists input_tokens integer;
alter table public.agent_log add column if not exists output_tokens integer;
alter table public.agent_log add column if not exists cached boolean not null default false;
alter table public.agent_log add column if not exists outcome text;  -- answer | no_data | refused | error | limited

-- 4. Hiring signals carry their role category (deals, asset management, data / AI, ...) so the agent
--    can filter "firms hiring data teams". Companies only; no people.
alter table public.signals add column if not exists role_category text;

notify pgrst, 'reload schema';

-- Checks (each should return no rows / false):
-- select grantee, privilege_type from information_schema.role_table_grants
--   where table_schema = 'public' and table_name = 'answers' and grantee in ('anon', 'authenticated');
-- select policyname from pg_policies where tablename = 'answers';
