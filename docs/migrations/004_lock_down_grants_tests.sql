-- =====================================================================================
-- ScrollPing 004 (lock down grants) - tests
--
-- Run on the THROWAWAY project first, then on production after the same results. Nothing here changes
-- real data: the only things created are two scratch tables, one scratch table and one scratch
-- function, all named _t004_*, which the last block removes.
--
-- HOW TO RUN: paste ONE block at a time into the Supabase SQL editor and press Run. Blocks are
-- separated by lines of "=====". Every row must say ok = true before you move on.
-- The grant test itself is the separate file grant_test.sql: an EMPTY result means pass.
-- =====================================================================================


-- =====================================================================================
-- STEP 1 - BEFORE running 004: run grant_test.sql.
--   Expected: MANY rows (the six older tables, for both roles). This proves the test can fail.
--   If it is already empty, 004 (or an equivalent) has been applied before.
-- STEP 2 - run 004_lock_down_grants.sql, then run grant_test.sql again. Expected: ZERO rows.
-- STEP 3 - run the blocks below.
-- =====================================================================================


-- =====================================================================================
-- BLOCK 1 - roles: anon and authenticated are refused, the secret key (service_role) still works.
-- (queue_stats_24h() is used for the service_role check because it only reads. Calling
-- claim_due_notifications would move a queued notification to "sending".)
-- =====================================================================================
create table if not exists public._t004_results (n bigserial primary key, step text, ok boolean, detail text);
alter table public._t004_results enable row level security;
revoke all on public._t004_results from anon, authenticated;
truncate public._t004_results;

do $$
declare
  a1 text := 'OPEN'; a2 text := 'OPEN'; a3 text := 'OPEN';
  u1 text := 'OPEN'; u2 text := 'OPEN';
  s1 text := 'FAILED'; s2 text := 'FAILED'; n bigint;
begin
  set local role anon;
  begin perform count(*) from public.novels;
  exception when insufficient_privilege then a1 := 'denied'; end;
  begin perform count(*) from public.users;
  exception when insufficient_privilege then a2 := 'denied'; end;
  begin perform * from public.queue_stats_24h();
  exception when insufficient_privilege then a3 := 'denied'; end;
  reset role;

  set local role authenticated;
  begin perform count(*) from public.users;
  exception when insufficient_privilege then u1 := 'denied'; end;
  begin perform count(*) from public.user_subscriptions;
  exception when insufficient_privilege then u2 := 'denied'; end;
  reset role;

  set local role service_role;
  begin select count(*) into n from public.novels; s1 := 'ok';
  exception when others then s1 := sqlerrm; end;
  begin perform * from public.queue_stats_24h(); s2 := 'ok';
  exception when others then s2 := sqlerrm; end;
  reset role;

  insert into public._t004_results (step, ok, detail) values
    ('anon: novels, users and a function are all refused', a1 = 'denied' and a2 = 'denied' and a3 = 'denied', a1 || ',' || a2 || ',' || a3),
    ('authenticated: users and user_subscriptions are refused', u1 = 'denied' and u2 = 'denied', u1 || ',' || u2),
    ('service_role: reads a table and calls a function', s1 = 'ok' and s2 = 'ok', s1 || ',' || s2);
end $$;

select step, ok, detail from public._t004_results order by n;


-- =====================================================================================
-- BLOCK 2 - a NEW table and a NEW function created in the SQL editor.
-- Table: must be closed to anon and authenticated (the default privileges are now closed).
-- Function: Postgres lets everyone run a new function by default, so "OPEN" here is NORMAL and is
-- the reason every migration that creates a function must end with the explicit REVOKE ... FROM PUBLIC
-- (see the note at the end of 004). The function row is information only; it is not a pass/fail.
-- =====================================================================================
create table if not exists public._t004_scratch_t (a int);
create or replace function public._t004_scratch_f() returns int language sql as 'select 1';

select 'new table closed to anon' as check_name,
       not has_table_privilege('anon', 'public._t004_scratch_t', 'SELECT') as ok, null::text as info
union all
select 'new table closed to authenticated',
       not has_table_privilege('authenticated', 'public._t004_scratch_t', 'SELECT'), null
union all
select 'new function: information only (open = the PUBLIC default, expected)', null,
       'anon can execute: ' || has_function_privilege('anon', 'public._t004_scratch_f()', 'EXECUTE');

-- Now run grant_test.sql. Expected: no row for _t004_scratch_t; a row for _t004_scratch_f() is normal.
-- Then run BLOCK 3.


-- =====================================================================================
-- BLOCK 3 - remove the two scratch objects and run 004 a SECOND time.
-- Run this block, then run 004_lock_down_grants.sql again (no errors expected), then grant_test.sql
-- again (expected: ZERO rows).
-- =====================================================================================
drop table if exists public._t004_scratch_t;
drop function if exists public._t004_scratch_f();
select 'scratch objects removed' as done,
       to_regclass('public._t004_scratch_t') is null and to_regprocedure('public._t004_scratch_f()') is null as ok;


-- =====================================================================================
-- STEP 4 (manual, throwaway project): run the repo's live smoke test and a local main.py run.
--   tests/test_live_database_smoke.py  against the throwaway project (throwaway keys in the environment)
--   a local run of main.py with a fake bot token
-- Both must pass: they use the secret key, which 004 does not touch.
-- =====================================================================================


-- =====================================================================================
-- OPTIONAL: test the 004 rollback (throwaway project only).
--   Step 1: run 004_lock_down_grants_rollback.sql.
--   Step 2: run BLOCK 4 below.
--   Step 3: run 004_lock_down_grants.sql again, then grant_test.sql (expected: ZERO rows).
-- =====================================================================================

-- ---- BLOCK 4 (after the rollback file) ----
select 'the six older tables are open again (as before 004)' as check_name,
       bool_and(has_table_privilege('anon', 'public.' || t, 'SELECT')
                and has_table_privilege('authenticated', 'public.' || t, 'SELECT')) as ok
  from unnest(array['archive', 'novels', 'scraper_logs', 'user_subscriptions', 'users', 'websites']) as t
union all
select 'the newer tables stay closed',
       bool_and(not has_table_privilege('anon', 'public.' || t, 'SELECT')
                and not has_table_privilege('authenticated', 'public.' || t, 'SELECT'))
  from unnest(array['app_state', 'pending_notifications', 'site_health', 'user_site_tiers', 'user_caps']) as t
union all
select 'the newer functions stay closed',
       not has_function_privilege('anon', 'public.subscribe_to_novel(uuid,uuid,text)', 'EXECUTE')
       and not has_function_privilege('authenticated', 'public.subscribe_to_novel(uuid,uuid,text)', 'EXECUTE')
       and not has_function_privilege('anon', 'public.claim_due_notifications(int)', 'EXECUTE');


-- =====================================================================================
-- CLEANUP - run last.
-- =====================================================================================
drop table if exists public._t004_results;
drop table if exists public._t004_scratch_t;
drop function if exists public._t004_scratch_f();
select count(*) as scratch_objects_left
  from pg_class c join pg_namespace n on n.oid = c.relnamespace
 where n.nspname = 'public' and c.relname like '\_t004\_%';
