-- =====================================================================================
-- ScrollPing 003 (subscription rules) - SQL tests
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
--   a. Apply migrations 001, 002 and 003 on the throwaway project.
--   b. Create three test users with the repo's own helper, run from a separate copy of the repo whose
--      .env file holds the THROWAWAY keys (exporting variables is not enough: some tests reload .env
--      and override the environment):
--         database.create_user(9000000001, "t003_a")
--         database.create_user(9000000002, "t003_b")
--         database.create_user(9000000003, "t003_c")
--
-- Blocks 7 and 8 need TWO SQL editor tabs open at the same time.
--
-- Results are collected in the table public._t003_results; the summary block shows all of them.
-- Test data lives on a made-up website (https://t003.invalid/), so it is easy to recognise and remove.
-- =====================================================================================


-- =====================================================================================
-- BLOCK 1 - SETUP AND PRECONDITIONS. Run it, every row must say ok = true.
-- Creates the scratch tables _t003_results and _t003_params and two helper functions, adds the test
-- website, remembers the current limit settings, then sets the TEST values (total 5, never-seen 2).
-- =====================================================================================
create table if not exists public._t003_results (n bigserial primary key, step text, ok boolean, detail text);
create table if not exists public._t003_params  (k text primary key, v text);
alter table public._t003_results enable row level security;
alter table public._t003_params  enable row level security;
revoke all on public._t003_results, public._t003_params from anon, authenticated;
truncate public._t003_results;

create or replace function public._t003_p(p_key text) returns uuid
language sql stable as $$ select v::uuid from public._t003_params where k = p_key $$;

create or replace function public._t003_rec(p_step text, p_ok boolean, p_detail text default null) returns void
language sql as $$ insert into public._t003_results(step, ok, detail) values (p_step, coalesce(p_ok, false), p_detail) $$;

do $$
declare v_web uuid; v_created boolean := false;
begin
  select id into v_web from public.websites where web_domain_name = 'https://t003.invalid/';
  if v_web is null then
    insert into public.websites (web_domain_name) values ('https://t003.invalid/') returning id into v_web;
    v_created := true;
  end if;
  insert into public._t003_params (k, v) values ('web_id', v_web::text)
    on conflict (k) do update set v = excluded.v;
  insert into public._t003_params (k, v) values ('web_created', v_created::text)
    on conflict (k) do nothing;                       -- keeps the answer from the FIRST run

  insert into public._t003_params (k, v)
    select 'user_a', id::text from public.users where telegram_user_id = 9000000001
    on conflict (k) do update set v = excluded.v;
  insert into public._t003_params (k, v)
    select 'user_b', id::text from public.users where telegram_user_id = 9000000002
    on conflict (k) do update set v = excluded.v;
  insert into public._t003_params (k, v)
    select 'user_c', id::text from public.users where telegram_user_id = 9000000003
    on conflict (k) do update set v = excluded.v;

  -- remember the real settings only the first time, so a second run of this block cannot lose them
  insert into public._t003_params (k, v)
    select 'orig_total', value from public.app_state where key = 'default_subscription_cap'
    on conflict (k) do nothing;
  insert into public._t003_params (k, v)
    select 'orig_unseen', value from public.app_state where key = 'default_unseen_cap'
    on conflict (k) do nothing;

  update public.app_state set value = '5', updated_at = now() where key = 'default_subscription_cap';
  update public.app_state set value = '2', updated_at = now() where key = 'default_unseen_cap';
end $$;

select 'this is a throwaway project: the only users are the three test users' as precondition,
       not exists (select 1 from public.users where telegram_user_id not in (9000000001, 9000000002, 9000000003)) as ok
union all
select 'the three test users exist',
       (select count(*) from public.users where telegram_user_id in (9000000001, 9000000002, 9000000003)) = 3
union all
select '003 is installed (function, both triggers, user_caps)',
       to_regprocedure('public.subscribe_to_novel(uuid,uuid,text)') is not null
       and exists (select 1 from pg_trigger where tgname = 'trg_enforce_subscription_limits')
       and exists (select 1 from pg_trigger where tgname = 'trg_drop_unseen_novel')
       and to_regclass('public.user_caps') is not null
union all
select 'test settings are in place (5 and 2)',
       (select value from public.app_state where key = 'default_subscription_cap') = '5'
       and (select value from public.app_state where key = 'default_unseen_cap') = '2'
union all
select 'the test website has no novels yet',
       not exists (select 1 from public.novels where web_id = public._t003_p('web_id'))
union all
select 'the test users have no subscriptions yet',
       not exists (select 1 from public.user_subscriptions
                    where user_id in (public._t003_p('user_a'), public._t003_p('user_b'), public._t003_p('user_c')));


-- =====================================================================================
-- BLOCK 2 - T1 defaults, T2 total limit through the function, T3 total limit through the trigger.
-- Creates 8 seen novels (seen-1 .. seen-8) and one more (t9-seen) on the test website.
-- =====================================================================================
do $$
declare
  a uuid := public._t003_p('user_a');
  w uuid := public._t003_p('web_id');
  l record; i int; res text[] := array[]::text[]; n0 int; n1 int; msg text;
begin
  insert into public.novels (novel_name, web_id, latest_chap, updated_at)
  select 'seen-' || g, w, 1, now() from generate_series(1, 8) g;
  insert into public.novels (novel_name, web_id, latest_chap, updated_at) values ('t9-seen', w, 3, now());

  select * into l from public.get_subscription_limits(a);
  perform public._t003_rec('T1 limits are (5, 2)', l.total_cap = 5 and l.unseen_cap = 2, l.total_cap || ',' || l.unseen_cap);

  for i in 1..5 loop
    res := res || public.subscribe_to_novel(a, w, 'seen-' || i);
  end loop;
  select count(*) into n0 from public.novels where web_id = w;
  res := res || public.subscribe_to_novel(a, w, 'brand-new-6');
  select count(*) into n1 from public.novels where web_id = w;
  perform public._t003_rec('T2 five added, sixth limit_reached, no new novel row',
    res = array['added','added','added','added','added','limit_reached'] and n0 = n1,
    array_to_string(res, ','));

  begin
    insert into public.user_subscriptions (user_id, novel_id)
    select a, id from public.novels where web_id = w and novel_name = 'seen-6';
  exception when others then msg := sqlerrm;
  end;
  perform public._t003_rec('T3 the trigger refuses a direct insert', msg = 'subscription_limit_reached', msg);
end $$;

select step, ok, detail from public._t003_results where step ~ '^T[123] ' order by n;


-- =====================================================================================
-- BLOCK 3 - T4 never-seen limit, T5 override, T6 override with a NULL value (user B).
-- =====================================================================================
do $$
declare
  b uuid := public._t003_p('user_b');
  w uuid := public._t003_p('web_id');
  res text[] := array[]::text[]; ex boolean; l record; s text;
begin
  res := res || public.subscribe_to_novel(b, w, 'new-1');
  res := res || public.subscribe_to_novel(b, w, 'new-2');
  res := res || public.subscribe_to_novel(b, w, 'new-3');
  res := res || public.subscribe_to_novel(b, w, 'seen-1');
  select exists (select 1 from public.novels where web_id = w and novel_name = 'new-3') into ex;
  perform public._t003_rec('T4 third new slug refused, no novel row, seen novel still allowed',
    res = array['added','added','unseen_limit_reached','added'] and not ex,
    array_to_string(res, ',') || '; row for new-3 exists: ' || ex);

  insert into public.user_caps (user_id, total_cap, unseen_cap) values (b, 20, 20);
  select * into l from public.get_subscription_limits(b);
  s := public.subscribe_to_novel(b, w, 'new-3');
  perform public._t003_rec('T5 override gives (20, 20) and the third slug is now added',
    l.total_cap = 20 and l.unseen_cap = 20 and s = 'added', l.total_cap || ',' || l.unseen_cap || ' ' || s);

  update public.user_caps set unseen_cap = null where user_id = b;
  select * into l from public.get_subscription_limits(b);
  perform public._t003_rec('T6 NULL in the override falls back to the default (20, 2)',
    l.total_cap = 20 and l.unseen_cap = 2, l.total_cap || ',' || l.unseen_cap);
end $$;

select step, ok, detail from public._t003_results where step ~ '^T[456] ' order by n;


-- =====================================================================================
-- BLOCK 4 - T7 lowering the default total limit, T8 bad settings fall back to 50 (user A, user C).
-- Restores the setting to 5 itself.
-- =====================================================================================
do $$
declare
  a uuid := public._t003_p('user_a');
  c uuid := public._t003_p('user_c');
  w uuid := public._t003_p('web_id');
  n_before int; s1 text; s2 text; x1 int; x2 int; x3 int;
begin
  update public.app_state set value = '3', updated_at = now() where key = 'default_subscription_cap';
  select count(*) into n_before from public.user_subscriptions where user_id = a;
  s1 := public.subscribe_to_novel(a, w, 'seen-8');
  delete from public.user_subscriptions
   where user_id = a and novel_id in (select id from public.novels where web_id = w and novel_name in ('seen-1','seen-2','seen-3'));
  s2 := public.subscribe_to_novel(a, w, 'seen-8');
  perform public._t003_rec('T7 five follows kept, new follow refused, after 3 removals one is allowed',
    n_before = 5 and s1 = 'limit_reached' and s2 = 'added', n_before || ' ' || s1 || ' ' || s2);

  update public.app_state set value = 'abc', updated_at = now() where key = 'default_subscription_cap';
  select total_cap into x1 from public.get_subscription_limits(c);
  update public.app_state set value = '', updated_at = now() where key = 'default_subscription_cap';
  select total_cap into x2 from public.get_subscription_limits(c);
  delete from public.app_state where key = 'default_subscription_cap';
  select total_cap into x3 from public.get_subscription_limits(c);
  perform public._t003_rec('T8 bad or missing setting falls back to 50, never unlimited',
    x1 = 50 and x2 = 50 and x3 = 50, x1 || ',' || x2 || ',' || x3);

  insert into public.app_state (key, value) values ('default_subscription_cap', '5')
    on conflict (key) do update set value = '5', updated_at = now();
end $$;

select step, ok, detail from public._t003_results where step ~ '^T[78] ' order by n;


-- =====================================================================================
-- BLOCK 5 - T9 a never-seen novel is deleted when its LAST follower leaves (users A and C).
-- =====================================================================================
do $$
declare
  a uuid := public._t003_p('user_a');
  c uuid := public._t003_p('user_c');
  w uuid := public._t003_p('web_id');
  x uuid; y uuid; ra boolean; rb boolean; rc boolean;
begin
  perform public.subscribe_to_novel(a, w, 'shared-unseen');
  perform public.subscribe_to_novel(c, w, 'shared-unseen');
  select id into x from public.novels where web_id = w and novel_name = 'shared-unseen';

  delete from public.user_subscriptions where user_id = a and novel_id = x;
  ra := exists (select 1 from public.novels where id = x);                -- (a) still there
  delete from public.user_subscriptions where user_id = c and novel_id = x;
  rb := not exists (select 1 from public.novels where id = x);            -- (b) gone

  select id into y from public.novels where web_id = w and novel_name = 't9-seen';
  perform public.subscribe_to_novel(a, w, 't9-seen');
  delete from public.user_subscriptions where user_id = a and novel_id = y;
  rc := exists (select 1 from public.novels where id = y);                -- (c) seen novel stays

  perform public._t003_rec('T9 (a) stays with one follower, (b) goes with none, (c) seen novel stays',
    ra and rb and rc, ra || ',' || rb || ',' || rc);
end $$;

select step, ok, detail from public._t003_results where step ~ '^T9 ' order by n;


-- =====================================================================================
-- BLOCK 6 - T14 cron job 2 (97 days), T15 cron job 1 (90-day marker), T16 saved originals.
-- Runs the REAL new cron commands from cron.job. Also saves the original job commands for T20.
-- =====================================================================================
do $$
declare
  a uuid := public._t003_p('user_a');
  w uuid := public._t003_p('web_id');
  j1 text; j2 text; n1 int; n2 int; m_free int; m_followed int; m_total int; b1 text; b2 text;
begin
  select count(*), max(command) into n2, j2 from cron.job
   where command ~* 'delete\s+from\s+(public\.)?novels' and command ~* '97\s*days?';
  select count(*), max(command) into n1, j1 from cron.job
   where command ~* 'insert\s+into\s+(public\.)?archive' and command ~* '90\s*days?';
  perform public._t003_rec('T14/T15 exactly one 97-day job and one 90-day job found', n1 = 1 and n2 = 1, n1 || ',' || n2);

  -- T14
  insert into public.novels (novel_name, web_id, latest_chap, updated_at) values
    ('old-followed', w, 5, now() - interval '100 days'),
    ('old-free',     w, 5, now() - interval '100 days');
  insert into public.user_subscriptions (user_id, novel_id)
    select a, id from public.novels where web_id = w and novel_name = 'old-followed';
  execute j2;
  perform public._t003_rec('T14 job 2 deletes the unfollowed old novel, keeps the followed one',
    exists (select 1 from public.novels where web_id = w and novel_name = 'old-followed')
    and not exists (select 1 from public.novels where web_id = w and novel_name = 'old-free'), null);

  -- T15
  insert into public.novels (novel_name, web_id, latest_chap, updated_at) values
    ('stale-free',     w, 5, now() - interval '95 days'),
    ('stale-followed', w, 5, now() - interval '95 days');
  insert into public.user_subscriptions (user_id, novel_id)
    select a, id from public.novels where web_id = w and novel_name = 'stale-followed';
  execute j1;
  execute j1;                                                  -- the second run must add nothing
  select count(*) into m_free from public.archive ar join public.novels n on n.id = ar.novel_id
   where n.web_id = w and n.novel_name = 'stale-free';
  select count(*) into m_followed from public.archive ar join public.novels n on n.id = ar.novel_id
   where n.web_id = w and n.novel_name in ('stale-followed', 'old-followed');
  select count(*) into m_total from public.archive ar join public.novels n on n.id = ar.novel_id where n.web_id = w;
  perform public._t003_rec('T15 one marker for the unfollowed stale novel, none for followed ones, none added by run 2',
    m_free = 1 and m_followed = 0 and m_total = 1, m_free || ',' || m_followed || ',' || m_total);

  -- T16
  select value into b1 from public.app_state where key = 'backup_cron_archive_job_before_003';
  select value into b2 from public.app_state where key = 'backup_cron_delete97_job_before_003';
  perform public._t003_rec('T16 both saved originals exist and differ from the live (new) commands',
    b1 is not null and b2 is not null and b1 is distinct from j1 and b2 is distinct from j2,
    'saved1 ' || coalesce(left(regexp_replace(b1, '\s+', ' ', 'g'), 60), 'MISSING')
    || ' | saved2 ' || coalesce(left(regexp_replace(b2, '\s+', ' ', 'g'), 60), 'MISSING'));

  -- remembered for T17 and T20
  insert into public._t003_params (k, v) values
    ('job1_orig', b1), ('job2_orig', b2),
    ('backup_md5', md5(coalesce(b1, '') || '|' || coalesce(b2, '')))
  on conflict (k) do update set v = excluded.v;
end $$;

select step, ok, detail from public._t003_results where step ~ '^T1[456] |^T14/T15' order by n;


-- =====================================================================================
-- BLOCKS 7A-7D - T11 two simultaneous adds with ONE slot left (users A and C).
-- Needs TWO SQL editor tabs. Read all four blocks first.
--   7A (tab 1): prepare. Run it and wait for it to finish.
--   7B (tab 1): starts "session 1": adds race-1, then holds its transaction open for 20 seconds.
--   7C (tab 2): press Run in the SECOND tab within about 8 seconds of starting 7B. It tries to add
--               race-2, must WAIT for session 1, and is then refused.
--   7D: after both have finished, run the check.
-- If 7C says it "did not wait", you started it too late: run 7A again and repeat.
-- =====================================================================================

-- ---- 7A (tab 1) ----
do $$
declare
  a uuid := public._t003_p('user_a');
  c uuid := public._t003_p('user_c');
  w uuid := public._t003_p('web_id');
begin
  delete from public.user_caps where user_id in (a, c);
  delete from public.user_subscriptions where user_id in (a, c);
  delete from public.novels where web_id = w and (novel_name like 'race-%' or novel_name = 'x-slug');
  delete from public._t003_results where step like 'T11 %';
  -- exactly one slot left for A
  insert into public.user_caps (user_id, total_cap, unseen_cap)
  values (a, (select count(*) + 1 from public.user_subscriptions where user_id = a), 50)
  on conflict (user_id) do update set total_cap = excluded.total_cap, unseen_cap = 50;
end $$;
select 'ready: A has a limit of ' || total_cap || ' and ' ||
       (select count(*) from public.user_subscriptions where user_id = public._t003_p('user_a')) || ' follows' as prepared
  from public.user_caps where user_id = public._t003_p('user_a');

-- ---- 7B (tab 1): session 1 ----
do $$
declare r text;
begin
  r := public.subscribe_to_novel(public._t003_p('user_a'), public._t003_p('web_id'), 'race-1');
  perform public._t003_rec('T11 session 1 added race-1', r = 'added', r);
  perform pg_sleep(20);                                 -- keep the transaction open
end $$;
select 'session 1 finished' as done;

-- ---- 7C (tab 2): session 2, start within ~8 seconds of 7B ----
do $$
declare t0 timestamptz := clock_timestamp(); r text; el numeric;
begin
  r := public.subscribe_to_novel(public._t003_p('user_a'), public._t003_p('web_id'), 'race-2');
  el := extract(epoch from clock_timestamp() - t0);
  perform public._t003_rec('T11 session 2 waited for session 1 and was refused',
    r = 'limit_reached' and el > 2, r || ' after ' || round(el, 1) || ' s' ||
    case when el <= 2 then ' (DID NOT WAIT: started too late, run 7A again)' else '' end);
end $$;
select step, ok, detail from public._t003_results where step like 'T11 session 2%';

-- ---- 7D: check (either tab, after both have finished) ----
do $$
declare
  a uuid := public._t003_p('user_a');
  w uuid := public._t003_p('web_id');
  n int; cap int; ex boolean;
begin
  select count(*) into n from public.user_subscriptions where user_id = a;
  select total_cap into cap from public.user_caps where user_id = a;
  select exists (select 1 from public.novels where web_id = w and novel_name = 'race-2') into ex;
  perform public._t003_rec('T11 A has exactly its limit and race-2 was never created',
    n = cap and not ex, n || ' follows, limit ' || cap || ', race-2 row: ' || ex);
end $$;
select step, ok, detail from public._t003_results where step like 'T11 %' order by n;


-- =====================================================================================
-- BLOCKS 8A-8D - T12 follow versus last-unfollow, follow starts FIRST (users A and C).
-- Never-seen novel x-slug is followed only by A.
--   8A (tab 1): prepare.
--   8B (tab 1): "session 1": C follows x-slug, then holds its transaction open for 20 seconds.
--   8C (tab 2): within ~8 seconds of 8B: A unfollows x-slug. It must WAIT for session 1.
--   8D: after both finished: x-slug must still exist and C must follow it.
-- =====================================================================================

-- ---- 8A (tab 1) ----
do $$
declare
  a uuid := public._t003_p('user_a');
  c uuid := public._t003_p('user_c');
  w uuid := public._t003_p('web_id');
  x uuid;
begin
  delete from public.user_caps where user_id in (a, c);
  delete from public.user_subscriptions where user_id in (a, c);
  delete from public.novels where web_id = w and (novel_name like 'race-%' or novel_name = 'x-slug');
  delete from public._t003_results where step like 'T12 %';
  perform public.subscribe_to_novel(a, w, 'x-slug');
  select id into x from public.novels where web_id = w and novel_name = 'x-slug';
  insert into public._t003_params (k, v) values ('x_id', x::text)
    on conflict (k) do update set v = excluded.v;
end $$;
select 'ready: x-slug exists and is followed by A only' as prepared,
       exists (select 1 from public.novels where id = public._t003_p('x_id')) as x_exists;

-- ---- 8B (tab 1): session 1 ----
do $$
declare r text;
begin
  r := public.subscribe_to_novel(public._t003_p('user_c'), public._t003_p('web_id'), 'x-slug');
  perform public._t003_rec('T12 session 1: C added x-slug', r = 'added', r);
  perform pg_sleep(20);
end $$;
select 'session 1 finished' as done;

-- ---- 8C (tab 2): session 2, start within ~8 seconds of 8B ----
do $$
declare t0 timestamptz := clock_timestamp(); n int; el numeric;
begin
  delete from public.user_subscriptions
   where user_id = public._t003_p('user_a') and novel_id = public._t003_p('x_id');
  get diagnostics n = row_count;
  el := extract(epoch from clock_timestamp() - t0);
  perform public._t003_rec('T12 session 2 waited for session 1',
    n = 1 and el > 2, n || ' row deleted after ' || round(el, 1) || ' s' ||
    case when el <= 2 then ' (DID NOT WAIT: started too late, run 8A again)' else '' end);
end $$;
select step, ok, detail from public._t003_results where step like 'T12 session 2%';

-- ---- 8D: check ----
select public._t003_rec('T12 x-slug still exists and C follows it',
  exists (select 1 from public.novels where id = public._t003_p('x_id'))
  and exists (select 1 from public.user_subscriptions
               where user_id = public._t003_p('user_c') and novel_id = public._t003_p('x_id')), null);
select step, ok, detail from public._t003_results where step like 'T12 %' order by n;


-- =====================================================================================
-- BLOCKS 9A-9D - T13 follow versus last-unfollow, UNFOLLOW starts first (users A and C).
--   9A (tab 1): prepare (x-slug followed only by A).
--   9B (tab 1): "session 1": A unfollows x-slug (the trigger deletes it), holds the transaction open 20 s.
--   9C (tab 2): within ~8 seconds of 9B: C follows x-slug. It must WAIT, then create a NEW novel row
--               and return 'added' with no error.
--   9D: after both finished: a novel x-slug exists with a different id than before, and C follows it.
-- =====================================================================================

-- ---- 9A (tab 1) ----
do $$
declare
  a uuid := public._t003_p('user_a');
  c uuid := public._t003_p('user_c');
  w uuid := public._t003_p('web_id');
  x uuid;
begin
  delete from public.user_caps where user_id in (a, c);
  delete from public.user_subscriptions where user_id in (a, c);
  delete from public.novels where web_id = w and (novel_name like 'race-%' or novel_name = 'x-slug');
  delete from public._t003_results where step like 'T13 %';
  perform public.subscribe_to_novel(a, w, 'x-slug');
  select id into x from public.novels where web_id = w and novel_name = 'x-slug';
  insert into public._t003_params (k, v) values ('x_id', x::text)
    on conflict (k) do update set v = excluded.v;
end $$;
select 'ready: x-slug exists and is followed by A only' as prepared,
       exists (select 1 from public.novels where id = public._t003_p('x_id')) as x_exists;

-- ---- 9B (tab 1): session 1 ----
do $$
begin
  delete from public.user_subscriptions
   where user_id = public._t003_p('user_a') and novel_id = public._t003_p('x_id');
  perform public._t003_rec('T13 session 1: the trigger deleted x-slug inside its transaction',
    not exists (select 1 from public.novels where id = public._t003_p('x_id')), null);
  perform pg_sleep(20);
end $$;
select 'session 1 finished' as done;

-- ---- 9C (tab 2): session 2, start within ~8 seconds of 9B ----
do $$
declare t0 timestamptz := clock_timestamp(); r text; el numeric;
begin
  r := public.subscribe_to_novel(public._t003_p('user_c'), public._t003_p('web_id'), 'x-slug');
  el := extract(epoch from clock_timestamp() - t0);
  perform public._t003_rec('T13 session 2 waited, then created a new novel and returned added',
    r = 'added' and el > 2, r || ' after ' || round(el, 1) || ' s' ||
    case when el <= 2 then ' (DID NOT WAIT: started too late, run 9A again)' else '' end);
end $$;
select step, ok, detail from public._t003_results where step like 'T13 session 2%';

-- ---- 9D: check ----
select public._t003_rec('T13 new x-slug row has a different id and C follows it',
  exists (select 1 from public.novels
           where web_id = public._t003_p('web_id') and novel_name = 'x-slug' and id <> public._t003_p('x_id'))
  and exists (select 1 from public.user_subscriptions s join public.novels n on n.id = s.novel_id
               where s.user_id = public._t003_p('user_c') and n.novel_name = 'x-slug'
                 and n.web_id = public._t003_p('web_id')), null);
select step, ok, detail from public._t003_results where step like 'T13 %' order by n;


-- =====================================================================================
-- BLOCK 10 - T10 account deletion cascade. This DELETES test user C (so it is run after the races).
-- C follows two never-seen novels (only C) and one seen novel, and has a tier row and a queue row.
-- The script deletes the auth user directly in SQL. The repo's own delete_user_account path is checked
-- separately (see the checklist).
-- =====================================================================================
do $$
declare
  c uuid := public._t003_p('user_c');
  w uuid := public._t003_p('web_id');
  seen uuid; g1 boolean; g2 boolean; keep boolean; cleaned boolean;
begin
  delete from public.user_caps where user_id = c;
  delete from public.user_subscriptions where user_id = c;
  perform public.subscribe_to_novel(c, w, 'casc-1');
  perform public.subscribe_to_novel(c, w, 'casc-2');
  perform public.subscribe_to_novel(c, w, 'seen-5');
  select id into seen from public.novels where web_id = w and novel_name = 'seen-5';
  insert into public.user_site_tiers (user_id, web_id) values (c, w);
  insert into public.pending_notifications (user_id, novel_id, chapter, chapter_url)
  values (c, seen, 90001, 'https://t003.invalid/seen-5/90001');

  delete from auth.users where id = c;

  g1 := not exists (select 1 from public.novels where web_id = w and novel_name = 'casc-1');
  g2 := not exists (select 1 from public.novels where web_id = w and novel_name = 'casc-2');
  keep := exists (select 1 from public.novels where id = seen);
  cleaned := not exists (select 1 from public.users where id = c)
         and not exists (select 1 from public.user_subscriptions where user_id = c)
         and not exists (select 1 from public.user_site_tiers where user_id = c)
         and not exists (select 1 from public.pending_notifications where user_id = c);
  perform public._t003_rec('T10 never-seen novels gone, seen novel stays, user rows all gone',
    g1 and g2 and keep and cleaned, g1 || ',' || g2 || ',' || keep || ',' || cleaned);
end $$;

select step, ok, detail from public._t003_results where step ~ '^T10 ' order by n;


-- =====================================================================================
-- BLOCK 11 - T18 permissions: anon and authenticated cannot use the new function or table.
-- =====================================================================================
do $$
declare
  a1 text := 'OPEN'; a2 text := 'OPEN';
  u1 text := 'OPEN'; u2 text := 'OPEN'; u3 text := 'OPEN';
begin
  set local role anon;
  begin perform public.subscribe_to_novel(gen_random_uuid(), gen_random_uuid(), 'x');
  exception when insufficient_privilege then a1 := 'denied'; end;
  begin perform * from public.user_caps;
  exception when insufficient_privilege then a2 := 'denied'; end;
  reset role;

  set local role authenticated;
  begin perform public.subscribe_to_novel(gen_random_uuid(), gen_random_uuid(), 'x');
  exception when insufficient_privilege then u1 := 'denied'; end;
  begin perform * from public.user_caps;
  exception when insufficient_privilege then u2 := 'denied'; end;
  begin perform public.get_subscription_limits(gen_random_uuid());
  exception when insufficient_privilege then u3 := 'denied'; end;
  reset role;

  perform public._t003_rec('T18 anon denied (function, table)', a1 = 'denied' and a2 = 'denied', a1 || ',' || a2);
  perform public._t003_rec('T18 authenticated denied (function, table, limits function)',
    u1 = 'denied' and u2 = 'denied' and u3 = 'denied', u1 || ',' || u2 || ',' || u3);
end $$;

select step, ok, detail from public._t003_results where step ~ '^T18 ' order by n;


-- =====================================================================================
-- T17 idempotence - TWO STEPS.
--   Step 1: run the WHOLE file 003_subscription_rules.sql again. It must finish without errors.
--   Step 2: run the block below.
-- =====================================================================================
select public._t003_rec('T17 settings kept their values (5 and 2) and saved originals are unchanged',
  (select value from public.app_state where key = 'default_subscription_cap') = '5'
  and (select value from public.app_state where key = 'default_unseen_cap') = '2'
  and md5(coalesce((select value from public.app_state where key = 'backup_cron_archive_job_before_003'), '') || '|' ||
          coalesce((select value from public.app_state where key = 'backup_cron_delete97_job_before_003'), ''))
      = (select v from public._t003_params where k = 'backup_md5'), null);
select step, ok, detail from public._t003_results where step like 'T17 %';


-- =====================================================================================
-- T19 through the API - MANUAL, from Python, run from the separate copy of the repo whose .env holds the
-- THROWAWAY keys (the repo's usual supabase client created with the secret key):
--     uid = "<uuid of test user A>"
--     print(supabase.rpc("get_subscription_limits", {"p_user_id": uid}).execute().data)
--     print(supabase.rpc("subscribe_to_novel",
--           {"p_user_id": uid, "p_web_id": "<test website id>", "p_slug": "api-check"}).execute().data)
-- Expect the limits as rows with total_cap and unseen_cap, and the string "added" (or one of the
-- other four result strings). Remove the follow afterwards (the cleanup block does this for you).
-- Write the result down for the checklist; nothing in this script reads it.
-- =====================================================================================


-- =====================================================================================
-- T20 rollback - FOUR STEPS.
--   Step 1: run the block below (records that 003 is installed).
--   Step 2: run the whole file 003_subscription_rules_rollback.sql (no errors expected).
--   Step 3: run BLOCK 12B (checks that everything is gone and the cron jobs are back to the originals).
--   Step 4: run the whole file 003_subscription_rules.sql again, then BLOCK 12C.
-- Also try the old Python flow between steps 2 and 4 (the version of the code that does not call
-- subscribe_to_novel); it should still work.
-- =====================================================================================

-- ---- BLOCK 12A ----
select public._t003_rec('T20 before the rollback, 003 is installed',
  to_regprocedure('public.subscribe_to_novel(uuid,uuid,text)') is not null
  and to_regclass('public.user_caps') is not null, null);
select step, ok, detail from public._t003_results where step like 'T20 before%';

-- ---- BLOCK 12B (after the rollback file) ----
select public._t003_rec('T20 after the rollback: functions, triggers, table and settings are gone',
  to_regprocedure('public.subscribe_to_novel(uuid,uuid,text)') is null
  and to_regprocedure('public.get_subscription_limits(uuid)') is null
  and to_regprocedure('public._state_int(text,int)') is null
  and to_regprocedure('public.enforce_subscription_limits()') is null
  and to_regprocedure('public.drop_unseen_novel_without_followers()') is null
  and not exists (select 1 from pg_trigger where tgname in ('trg_enforce_subscription_limits', 'trg_drop_unseen_novel'))
  and to_regclass('public.user_caps') is null
  and not exists (select 1 from public.app_state
                   where key in ('default_subscription_cap', 'default_unseen_cap',
                                 'backup_cron_archive_job_before_003', 'backup_cron_delete97_job_before_003')), null);
select public._t003_rec('T20 after the rollback: both cron commands equal the saved originals',
  exists (select 1 from cron.job where command = (select v from public._t003_params where k = 'job1_orig'))
  and exists (select 1 from cron.job where command = (select v from public._t003_params where k = 'job2_orig')), null);
select step, ok, detail from public._t003_results where step like 'T20 after the rollback%' order by n;

-- ---- BLOCK 12C (after running 003 again) ----
select public._t003_rec('T20 003 applied again: everything is back and the cron jobs are the new versions',
  to_regprocedure('public.subscribe_to_novel(uuid,uuid,text)') is not null
  and to_regclass('public.user_caps') is not null
  and exists (select 1 from pg_trigger where tgname = 'trg_enforce_subscription_limits')
  and exists (select 1 from pg_trigger where tgname = 'trg_drop_unseen_novel')
  and (select count(*) from cron.job where command ~* 'NOT\s+EXISTS' and command ~* 'user_subscriptions') >= 2, null);
select step, ok, detail from public._t003_results where step like 'T20 003 applied again%';


-- =====================================================================================
-- SUMMARY - every row must say ok = true (the last row counts them).
-- =====================================================================================
select step, ok, detail from (
  select n as ord, step, ok, detail from public._t003_results
  union all
  select 1000000, 'TOTAL: ' || count(*) filter (where ok) || ' passed, ' || count(*) filter (where not ok) || ' failed',
         count(*) filter (where not ok) = 0, null from public._t003_results
) s order by ord;


-- =====================================================================================
-- T21 CLEANUP, part 1 - removes every test row, resets the two limit settings to the values they had
-- before Block 1, and drops the scratch tables and helper functions. Run it LAST. It returns a
-- check table: every leftover count must be 0.
-- =====================================================================================
do $$
declare
  w uuid := public._t003_p('web_id');
  v_created boolean := (select v from public._t003_params where k = 'web_created') = 'true';
  v_total text := (select v from public._t003_params where k = 'orig_total');
  v_unseen text := (select v from public._t003_params where k = 'orig_unseen');
begin
  delete from public.user_caps where user_id in
    (select id from public.users where telegram_user_id in (9000000001, 9000000002, 9000000003));
  delete from public.user_subscriptions where novel_id in (select id from public.novels where web_id = w);
  delete from public.novels where web_id = w;
  delete from public.user_site_tiers where web_id = w;
  if v_created then
    delete from public.websites where id = w;
  end if;
  if v_total is not null then
    insert into public.app_state (key, value) values ('default_subscription_cap', v_total)
      on conflict (key) do update set value = excluded.value, updated_at = now();
  end if;
  if v_unseen is not null then
    insert into public.app_state (key, value) values ('default_unseen_cap', v_unseen)
      on conflict (key) do update set value = excluded.value, updated_at = now();
  end if;
end $$;

drop table if exists public._t003_results;
drop table if exists public._t003_params;
drop function if exists public._t003_p(text);
drop function if exists public._t003_rec(text, boolean, text);

select 'novels or websites left from the test' as leftover,
       (select count(*) from public.novels n join public.websites w on w.id = n.web_id
         where w.web_domain_name = 'https://t003.invalid/') as count
union all
select 'test follows or limit overrides left',
       (select count(*) from public.user_caps where user_id in
          (select id from public.users where telegram_user_id in (9000000001, 9000000002, 9000000003)))
union all
select 'scratch tables left',
       (select count(*) from pg_tables where schemaname = 'public' and tablename like '\_t003\_%')
union all
select 'default_subscription_cap is now', (select value::int from public.app_state where key = 'default_subscription_cap')
union all
select 'default_unseen_cap is now', (select value::int from public.app_state where key = 'default_unseen_cap');

-- CLEANUP, part 2 (optional, throwaway project only): delete the three test users. The spec's way is
-- the Auth admin API from Python; in the SQL editor this does the same thing:
--   delete from auth.users where id in (select id from public.users where telegram_user_id in (9000000001, 9000000002, 9000000003));
-- (User C is already gone after block 10.)
