-- =====================================================================================
-- schema_checks.sql - structural checks for account deletion. READ-ONLY: it changes nothing.
--
-- Run it in the Supabase SQL editor (any project): after any migration that adds a table, and before each launch step.
-- It returns one row per PROBLEM (columns: problem, detail). An EMPTY result means every check passed.
--
-- Why: an account is deleted by deleting its auth user and letting the foreign keys cascade
-- (auth.users -> users -> user_subscriptions, user_site_tiers, pending_notifications). If a new table references users
-- without ON DELETE CASCADE, deleting an account would either fail or leave that person's data behind.
-- database.delete_user_account also re-checks the tables in database.USER_DATA_TABLES after every deletion.
-- =====================================================================================

-- 1. every foreign key that points at public.users must cascade
select 'foreign key to users does not cascade' as problem, c.conrelid::regclass::text as detail
  from pg_constraint c
 where c.contype = 'f' and c.confrelid = 'public.users'::regclass and c.confdeltype <> 'c'

union all
-- 2. users.id must have a foreign key to auth.users, and it must cascade (deleting the auth user deletes the account)
select 'users has no foreign key to auth.users', 'public.users'
 where not exists (select 1 from pg_constraint c
                    where c.contype = 'f' and c.conrelid = 'public.users'::regclass and c.confrelid = 'auth.users'::regclass)

union all
select 'users.id does not cascade from auth.users', c.conname::text
  from pg_constraint c
 where c.contype = 'f' and c.conrelid = 'public.users'::regclass and c.confrelid = 'auth.users'::regclass
   and c.confdeltype <> 'c'

union all
-- 3. the tables the code checks after a deletion (database.USER_DATA_TABLES) must still exist and reference users
select 'table the code checks after deletion has no foreign key to users', t.name
  from (values ('user_subscriptions'), ('user_site_tiers'), ('pending_notifications')) as t(name)
 where not exists (select 1 from pg_constraint c
                    where c.contype = 'f' and c.confrelid = 'public.users'::regclass
                      and c.conrelid = to_regclass('public.' || t.name))

union all
-- 4. a table that references users but is NOT in that list: add it to database.USER_DATA_TABLES
select 'table references users but is not checked after deletion (add it to USER_DATA_TABLES)', c.conrelid::regclass::text
  from pg_constraint c
 where c.contype = 'f' and c.confrelid = 'public.users'::regclass
   and c.conrelid not in (select to_regclass('public.' || n)
                            from unnest(array['user_subscriptions', 'user_site_tiers', 'pending_notifications']) as n
                           where to_regclass('public.' || n) is not null)

union all
-- 5. leftover sign-up accounts: placeholder auth users with no users row (a failed sign-up). Harmless: the next /start
--    of that person reuses them. Listed so you can see them; clean up only if you want to.
select 'leftover sign-up auth account (reused by the next /start of that person)', count(*)::text
  from auth.users a
  left join public.users u on u.id = a.id
 where u.id is null and a.email like 'tg%@scrollping.invalid'
having count(*) > 0;
