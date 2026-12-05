-- =====================================================================================
-- ScrollPing 005 (registration controls) - SQL tests
--
-- !!! THROWAWAY SUPABASE PROJECT ONLY. NEVER RUN THIS ON PRODUCTION. !!!
-- Block 1 refuses to continue unless the project holds nothing but the three test users, but do not
-- rely on that: check the project name in the dashboard before you paste anything.
--
-- HOW TO RUN: paste ONE block at a time into the Supabase SQL editor and press Run. Blocks are
-- separated by lines of "=====". The editor shows only the result of the LAST statement, so every
-- block ends with a SELECT you can read. Every row must say ok = true before you move on.
-- (The editor may ask you to confirm queries that contain DELETE or DROP: that is expected.)
--
-- BEFORE BLOCK 1:
--   a. Apply migrations 001 to 005 on the throwaway project.
--   b. Create three test users with the repo's own helper, run from a separate copy of the repo whose
--      .env file holds the THROWAWAY keys:
--         database.create_user(9000000011, "t005_a")
--         database.create_user(9000000012, "t005_b")
--         database.create_user(9000000013, "t005_c")
--      (If you still have the three users from the 003 tests, delete them first: the guard in block 1
--       accepts only these three Telegram ids.)
--
-- Block 4 DELETES the auth user of test user C (that is how it proves the cooldown starts). Test user C
-- is gone afterwards; create it again with the helper if you want to rerun, after block 9.
--
-- Results are collected in the table public._t005_results; block 8 shows all of them.
-- Test ids: 9000000011-13 are the users, 9100000000-99 are made-up ids for ban and cooldown rows.
-- =====================================================================================


-- =====================================================================================
-- BLOCK 1 - SETUP AND PRECONDITIONS. Run it, every row must say ok = true.
-- =====================================================================================
create table if not exists public._t005_results (n bigserial primary key, step text, ok boolean, detail text);
create table if not exists public._t005_params  (k text primary key, v text);
alter table public._t005_results enable row level security;
alter table public._t005_params  enable row level security;
revoke all on public._t005_results, public._t005_params from anon, authenticated;
truncate public._t005_results;

create or replace function public._t005_rec(p_step text, p_ok boolean, p_detail text default null) returns void
language sql as $$ insert into public._t005_results(step, ok, detail) values (p_step, coalesce(p_ok, false), p_detail) $$;

create or replace function public._t005_p(p_key text) returns uuid
language sql stable as $$ select v::uuid from public._t005_params where k = p_key $$;

-- tries a direct insert into users: reports the trigger's message, or 'passed_trigger_fk' when the trigger let it through
-- (the insert then stops at the foreign key to auth.users, because the made-up id has no auth user)
create or replace function public._t005_try_insert(p_tg bigint) returns text
language plpgsql as $$
begin
  insert into public.users (id, telegram_user_id, username) values (gen_random_uuid(), p_tg, 't005');
  return 'inserted';
exception when others then
  return case when sqlstate = '23503' then 'passed_trigger_fk' else sqlerrm end;
end $$;

do $$
declare v_extra int; v_have int;
begin
  select count(*) into v_extra from public.users
   where telegram_user_id not in (9000000011, 9000000012, 9000000013);
  select count(*) into v_have from public.users
   where telegram_user_id in (9000000011, 9000000012, 9000000013);
  if v_extra > 0 or v_have <> 3 then
    raise exception 'STOP: this project must hold exactly the three test users (9000000011-13) and nothing else. Found % other user(s) and % of the 3 test users. Is this the throwaway project?', v_extra, v_have;
  end if;

  -- remember the real settings only the first time, so a second run of this block cannot lose them
  insert into public._t005_params (k, v)
    select 'orig_' || key, coalesce(value, '') from public.app_state
     where key in ('registration_mode', 'max_users', 'invite_code', 'sending_paused', 'reregister_cooldown_hours')
    on conflict (k) do nothing;

  insert into public._t005_params (k, v)
    select 'user_a', id::text from public.users where telegram_user_id = 9000000011
    on conflict (k) do update set v = excluded.v;
  insert into public._t005_params (k, v)
    select 'user_b', id::text from public.users where telegram_user_id = 9000000012
    on conflict (k) do update set v = excluded.v;
  insert into public._t005_params (k, v)
    select 'user_c', id::text from public.users where telegram_user_id = 9000000013
    on conflict (k) do update set v = excluded.v;

  delete from public.banned_telegram_ids where telegram_user_id between 9100000000 and 9100000099
                                             or telegram_user_id between 9000000011 and 9000000013;
  delete from public.recent_deletions    where telegram_user_id between 9100000000 and 9100000099
                                             or telegram_user_id between 9000000011 and 9000000013;

  update public.app_state set value = 'open',  updated_at = now() where key = 'registration_mode';
  update public.app_state set value = '100',   updated_at = now() where key = 'max_users';
  update public.app_state set value = '',      updated_at = now() where key = 'invite_code';
  update public.app_state set value = 'false', updated_at = now() where key = 'sending_paused';
  update public.app_state set value = '24',    updated_at = now() where key = 'reregister_cooldown_hours';

  perform public._t005_rec('pre: three test users exist', v_have = 3);
  perform public._t005_rec('pre: five settings exist',
    (select count(*) from public.app_state where key in ('registration_mode', 'max_users', 'invite_code',
       'sending_paused', 'reregister_cooldown_hours')) = 5);
  perform public._t005_rec('pre: both tables exist',
    to_regclass('public.banned_telegram_ids') is not null and to_regclass('public.recent_deletions') is not null);
  perform public._t005_rec('pre: all functions exist',
    to_regprocedure('public.registration_check(bigint,text)') is not null
    and to_regprocedure('public.ban_telegram_user(bigint,text)') is not null
    and to_regprocedure('public.unban_telegram_user(bigint)') is not null
    and to_regprocedure('public.forgive_deletion(bigint)') is not null
    and to_regprocedure('public.user_counts()') is not null
    and to_regprocedure('public._state_text(text,text)') is not null);
  perform public._t005_rec('pre: both triggers exist on users',
    (select count(*) from pg_trigger where tgrelid = 'public.users'::regclass
       and tgname in ('trg_enforce_registration_rules', 'trg_record_account_deletion')) = 2);
  perform public._t005_rec('pre: purge job is scheduled',
    (select count(*) from cron.job where jobname = 'purge-recent-deletions') = 1);
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 2 - registration_check gives the right answer in every situation.
-- =====================================================================================
do $$
declare v_users int;
begin
  select count(*) into v_users from public.users;

  update public.app_state set value = 'open' where key = 'registration_mode';
  perform public._t005_rec('check: open, room left -> allowed', public.registration_check(9100000001) = 'allowed');

  update public.app_state set value = v_users::text where key = 'max_users';
  perform public._t005_rec('check: user count equals the cap -> full', public.registration_check(9100000001) = 'full');
  update public.app_state set value = (v_users + 1)::text where key = 'max_users';
  perform public._t005_rec('check: one slot left -> allowed', public.registration_check(9100000001) = 'allowed');
  update public.app_state set value = 'abc' where key = 'max_users';
  perform public._t005_rec('check: cap that is not a number falls back to 100 (not unlimited)',
    public.registration_check(9100000001) = 'allowed'
    and (select max_users from public.user_counts()) = 100);
  update public.app_state set value = '100' where key = 'max_users';

  update public.app_state set value = 'closed' where key = 'registration_mode';
  perform public._t005_rec('check: closed -> closed', public.registration_check(9100000001) = 'closed');
  update public.app_state set value = 'opne' where key = 'registration_mode';
  perform public._t005_rec('check: a typo in the mode counts as closed', public.registration_check(9100000001) = 'closed');
  update public.app_state set value = ' OPEN ' where key = 'registration_mode';
  perform public._t005_rec('check: mode is trimmed and case-insensitive', public.registration_check(9100000001) = 'allowed');

  update public.app_state set value = 'invite' where key = 'registration_mode';
  update public.app_state set value = '' where key = 'invite_code';
  perform public._t005_rec('check: invite mode with no code set -> closed', public.registration_check(9100000001, 'anything') = 'closed');
  update public.app_state set value = 'sesame-42' where key = 'invite_code';
  perform public._t005_rec('check: invite mode, no code given -> invite_required', public.registration_check(9100000001) = 'invite_required');
  perform public._t005_rec('check: invite mode, wrong code -> invite_required', public.registration_check(9100000001, 'nope') = 'invite_required');
  perform public._t005_rec('check: invite mode, code is case-sensitive', public.registration_check(9100000001, 'SESAME-42') = 'invite_required');
  perform public._t005_rec('check: invite mode, right code -> allowed', public.registration_check(9100000001, 'sesame-42') = 'allowed');
  update public.app_state set value = (v_users)::text where key = 'max_users';
  perform public._t005_rec('check: right code but cap reached -> full', public.registration_check(9100000001, 'sesame-42') = 'full');
  update public.app_state set value = '100' where key = 'max_users';

  insert into public.banned_telegram_ids (telegram_user_id, reason) values (9100000002, 't005');
  perform public._t005_rec('check: banned beats everything (even the right code)', public.registration_check(9100000002, 'sesame-42') = 'banned');
  update public.app_state set value = 'open' where key = 'registration_mode';

  insert into public.recent_deletions (telegram_user_id, deleted_at) values (9100000003, now() - interval '2 hours');
  perform public._t005_rec('check: deleted 2 hours ago -> cooldown', public.registration_check(9100000003) = 'cooldown');
  insert into public.recent_deletions (telegram_user_id, deleted_at) values (9100000004, now() - interval '25 hours');
  perform public._t005_rec('check: deleted 25 hours ago -> allowed', public.registration_check(9100000004) = 'allowed');
  update public.app_state set value = '48' where key = 'reregister_cooldown_hours';
  perform public._t005_rec('check: cooldown follows the setting (48 hours)', public.registration_check(9100000004) = 'cooldown');
  update public.app_state set value = '24' where key = 'reregister_cooldown_hours';
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 3 - the trigger on users enforces the same hard rules for a direct insert.
-- A refused insert stops with the trigger's own message; an allowed one stops later at the foreign key.
-- =====================================================================================
do $$
declare v_users int;
begin
  select count(*) into v_users from public.users;
  update public.app_state set value = 'open' where key = 'registration_mode';
  update public.app_state set value = '100'  where key = 'max_users';
  update public.app_state set value = ''     where key = 'invite_code';

  perform public._t005_rec('trigger: allowed insert passes the trigger', public._t005_try_insert(9100000010) = 'passed_trigger_fk',
    public._t005_try_insert(9100000010));

  insert into public.banned_telegram_ids (telegram_user_id, reason) values (9100000011, 't005');
  perform public._t005_rec('trigger: banned id refused', public._t005_try_insert(9100000011) = 'registration_banned');

  insert into public.recent_deletions (telegram_user_id, deleted_at) values (9100000012, now());
  perform public._t005_rec('trigger: cooldown refused', public._t005_try_insert(9100000012) = 'registration_cooldown');

  update public.app_state set value = v_users::text where key = 'max_users';
  perform public._t005_rec('trigger: full refused', public._t005_try_insert(9100000013) = 'registration_full');
  update public.app_state set value = '100' where key = 'max_users';

  update public.app_state set value = 'closed' where key = 'registration_mode';
  perform public._t005_rec('trigger: closed refused', public._t005_try_insert(9100000014) = 'registration_closed');

  update public.app_state set value = 'invite' where key = 'registration_mode';
  perform public._t005_rec('trigger: invite mode with no code set refused', public._t005_try_insert(9100000015) = 'registration_closed');
  update public.app_state set value = 'sesame-42' where key = 'invite_code';
  perform public._t005_rec('trigger: invite mode with a code set passes (the code itself is checked by registration_check)',
    public._t005_try_insert(9100000016) = 'passed_trigger_fk');

  update public.app_state set value = 'open' where key = 'registration_mode';
  update public.app_state set value = '' where key = 'invite_code';
  perform public._t005_rec('trigger: nothing was inserted by these tests',
    (select count(*) from public.users) = v_users);
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 4 - deleting an account starts the cooldown. DELETES the auth user of test user C.
-- =====================================================================================
do $$
declare v_c uuid := public._t005_p('user_c');
begin
  perform public._t005_rec('delete: test user C exists before', exists (select 1 from public.users where id = v_c));
  perform public._t005_rec('delete: no cooldown row before',
    not exists (select 1 from public.recent_deletions where telegram_user_id = 9000000013));

  delete from auth.users where id = v_c;           -- cascades to users, which fires the AFTER DELETE trigger

  perform public._t005_rec('delete: the users row is gone', not exists (select 1 from public.users where id = v_c));
  perform public._t005_rec('delete: a cooldown row was recorded',
    exists (select 1 from public.recent_deletions where telegram_user_id = 9000000013));
  perform public._t005_rec('delete: registration_check says cooldown', public.registration_check(9000000013) = 'cooldown');
  perform public._t005_rec('delete: a direct insert is refused too', public._t005_try_insert(9000000013) = 'registration_cooldown');
  perform public._t005_rec('delete: forgive_deletion reports it cleared one row', public.forgive_deletion(9000000013) = true);
  perform public._t005_rec('delete: after forgive, allowed again', public.registration_check(9000000013) = 'allowed');
  perform public._t005_rec('delete: forgive again reports nothing to clear', public.forgive_deletion(9000000013) = false);
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 5 - ban, unban and the counts. Test user B is banned (its account is NOT deleted by this function:
-- the bot deletes it through the admin API).
-- =====================================================================================
do $$
declare v_b uuid := public._t005_p('user_b'); v_ret uuid; v_counts record; v_before int;
begin
  select banned_ids into v_before from public.user_counts();

  v_ret := public.ban_telegram_user(9000000012, 'first reason');
  perform public._t005_rec('ban: returns the existing account id', v_ret = v_b);
  perform public._t005_rec('ban: id is in the ban list with the reason',
    exists (select 1 from public.banned_telegram_ids where telegram_user_id = 9000000012 and reason = 'first reason'));
  perform public._t005_rec('ban: registration_check says banned', public.registration_check(9000000012) = 'banned');

  v_ret := public.ban_telegram_user(9100000020, null);
  perform public._t005_rec('ban: an id with no account returns null and is still banned',
    v_ret is null and exists (select 1 from public.banned_telegram_ids where telegram_user_id = 9100000020));

  perform public.ban_telegram_user(9000000012, 'second reason');
  perform public._t005_rec('ban: banning again updates the reason',
    (select reason from public.banned_telegram_ids where telegram_user_id = 9000000012) = 'second reason');
  perform public.ban_telegram_user(9000000012, null);
  perform public._t005_rec('ban: banning again with no reason keeps the old one',
    (select reason from public.banned_telegram_ids where telegram_user_id = 9000000012) = 'second reason');

  v_ret := public.ban_telegram_user(9100000021, repeat('x', 500));
  perform public._t005_rec('ban: a reason longer than 200 characters is cut, not an error',
    v_ret is null
    and (select length(reason) from public.banned_telegram_ids where telegram_user_id = 9100000021) = 200);

  select * into v_counts from public.user_counts();
  perform public._t005_rec('counts: total matches the users table', v_counts.total_users = (select count(*) from public.users));
  perform public._t005_rec('counts: active + paused = total', v_counts.active_users + v_counts.paused_users = v_counts.total_users);
  perform public._t005_rec('counts: banned ids counted',
    v_counts.banned_ids = (select count(*) from public.banned_telegram_ids) and v_counts.banned_ids > v_before);
  perform public._t005_rec('counts: settings shown', v_counts.max_users = 100 and v_counts.registration_mode = 'open'
    and v_counts.sending_paused = false);

  update public.app_state set value = 'true' where key = 'sending_paused';
  perform public._t005_rec('counts: sending_paused true shows as paused', (select sending_paused from public.user_counts()) = true);
  update public.app_state set value = 'maybe' where key = 'sending_paused';
  perform public._t005_rec('counts: any value except false counts as paused', (select sending_paused from public.user_counts()) = true);
  update public.app_state set value = ' FALSE ' where key = 'sending_paused';
  perform public._t005_rec('counts: false (trimmed, any case) is not paused', (select sending_paused from public.user_counts()) = false);
  update public.app_state set value = 'false' where key = 'sending_paused';

  perform public._t005_rec('unban: removes the id', public.unban_telegram_user(9000000012) = true);
  perform public._t005_rec('unban: registration_check no longer says banned', public.registration_check(9000000012) <> 'banned');
  perform public._t005_rec('unban: again reports nothing to remove', public.unban_telegram_user(9000000012) = false);
  perform public.unban_telegram_user(9100000020);
  perform public.unban_telegram_user(9100000021);
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 6 - the purge job keeps a row for the cooldown plus one hour, then removes it.
-- =====================================================================================
do $$
declare v_cmd text;
begin
  select command into v_cmd from cron.job where jobname = 'purge-recent-deletions';
  perform public._t005_rec('purge: the job has a command', v_cmd is not null and v_cmd ilike '%recent_deletions%');

  insert into public.recent_deletions (telegram_user_id, deleted_at) values
    (9100000030, now() - interval '3 days'),
    (9100000031, now() - interval '2 hours'),
    (9100000032, now() - interval '24 hours 30 minutes')
  on conflict (telegram_user_id) do update set deleted_at = excluded.deleted_at;

  execute v_cmd;

  perform public._t005_rec('purge: a row older than cooldown + 1 hour is removed',
    not exists (select 1 from public.recent_deletions where telegram_user_id = 9100000030));
  perform public._t005_rec('purge: a recent row stays',
    exists (select 1 from public.recent_deletions where telegram_user_id = 9100000031));
  perform public._t005_rec('purge: a row inside the extra hour stays (cooldown is never cut short)',
    exists (select 1 from public.recent_deletions where telegram_user_id = 9100000032));

  update public.app_state set value = '72' where key = 'reregister_cooldown_hours';
  insert into public.recent_deletions (telegram_user_id, deleted_at) values (9100000033, now() - interval '3 days')
    on conflict (telegram_user_id) do update set deleted_at = excluded.deleted_at;
  execute v_cmd;
  perform public._t005_rec('purge: follows a longer cooldown setting (72 h keeps a 3-day-old row)',
    exists (select 1 from public.recent_deletions where telegram_user_id = 9100000033));
  update public.app_state set value = '24' where key = 'reregister_cooldown_hours';
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 7 - permissions: only the secret key (service_role) can reach any of it.
-- =====================================================================================
do $$
declare f text;
begin
  foreach f in array array[
    'public.registration_check(bigint,text)', 'public.ban_telegram_user(bigint,text)',
    'public.unban_telegram_user(bigint)', 'public.forgive_deletion(bigint)',
    'public.user_counts()', 'public._state_text(text,text)'] loop
    perform public._t005_rec('grants: ' || f || ' closed to anon and authenticated',
      not has_function_privilege('anon', f, 'execute') and not has_function_privilege('authenticated', f, 'execute'));
    perform public._t005_rec('grants: ' || f || ' open to service_role', has_function_privilege('service_role', f, 'execute'));
  end loop;

  foreach f in array array['public.enforce_registration_rules()', 'public.record_account_deletion()'] loop
    perform public._t005_rec('grants: trigger function ' || f || ' closed to anon and authenticated',
      not has_function_privilege('anon', f, 'execute') and not has_function_privilege('authenticated', f, 'execute'));
  end loop;

  foreach f in array array['public.banned_telegram_ids', 'public.recent_deletions'] loop
    perform public._t005_rec('grants: table ' || f || ' closed to anon and authenticated',
      not has_table_privilege('anon', f, 'select') and not has_table_privilege('authenticated', f, 'select')
      and not has_table_privilege('anon', f, 'insert') and not has_table_privilege('authenticated', f, 'insert'));
    perform public._t005_rec('grants: table ' || f || ' open to service_role',
      has_table_privilege('service_role', f, 'select') and has_table_privilege('service_role', f, 'insert')
      and has_table_privilege('service_role', f, 'delete'));
    perform public._t005_rec('grants: table ' || f || ' has row level security on',
      (select relrowsecurity from pg_class where oid = f::regclass));
  end loop;
end $$;
select n, step, ok, detail from public._t005_results order by n;


-- =====================================================================================
-- BLOCK 8 - SUMMARY. Every row of the first result must be ok = true. Read the whole list once.
-- =====================================================================================
select count(*) as checks, count(*) filter (where ok) as passed, count(*) filter (where not ok) as failed
  from public._t005_results;
-- (If failed is not 0, run:  select * from public._t005_results where not ok order by n;)


-- =====================================================================================
-- BLOCK 9 - CLEANUP. Puts the real settings back, removes every test row and the scratch objects.
-- Run the grant test (grant_test.sql) after this block: it must return no rows.
-- =====================================================================================
do $$
declare r record;
begin
  for r in select k, v from public._t005_params where k like 'orig\_%' loop
    update public.app_state set value = r.v, updated_at = now() where key = substr(r.k, 6);
  end loop;
  delete from public.banned_telegram_ids where telegram_user_id between 9100000000 and 9100000099
                                             or telegram_user_id between 9000000011 and 9000000013;
  delete from public.recent_deletions    where telegram_user_id between 9100000000 and 9100000099
                                             or telegram_user_id between 9000000011 and 9000000013;
end $$;
drop function if exists public._t005_try_insert(bigint);
drop function if exists public._t005_p(text);
drop function if exists public._t005_rec(text, boolean, text);
drop table if exists public._t005_results;
drop table if exists public._t005_params;
select key, value from public.app_state
 where key in ('registration_mode', 'max_users', 'invite_code', 'sending_paused', 'reregister_cooldown_hours')
 order by key;
