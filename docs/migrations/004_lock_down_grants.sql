-- =====================================================================================
-- 004: remove anon / authenticated privileges from everything in the public schema.
--
-- The bot and the scraper connect with the secret key (the service_role role), which keeps its own
-- grants, so nothing they do changes. anon and authenticated are the roles a publishable key would
-- use; today nothing needs them to reach any table, sequence or function. Without these grants, the
-- data is protected by two layers (no privileges, then row level security) instead of one.
-- postgres and service_role are untouched. Safe to run more than once.
--
-- ORDER: run 003 first, then this file, then grant_test.sql (an empty result means pass).
--
-- WHEN A WEB FRONTEND EXISTS: grant access back narrowly (one table, one operation at a time),
-- together with row level security policies. Do not undo this file wholesale.
--
-- EVERY FUTURE MIGRATION that creates a function must end with
--   REVOKE ALL ON FUNCTION <signature> FROM PUBLIC, anon, authenticated;
--   GRANT EXECUTE ON FUNCTION <signature> TO service_role;
-- because Postgres lets every role run a new function by default (through PUBLIC), and that default
-- cannot be switched off per schema. Run grant_test.sql after every migration to catch a forgotten one.
-- =====================================================================================

-- 1. Tables (every table, including any that were forgotten earlier)
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT schemaname, tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('REVOKE ALL ON TABLE %I.%I FROM anon, authenticated', r.schemaname, r.tablename);
    END LOOP;
END $$;

-- 2. Sequences
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;

-- 3. Functions (also from PUBLIC, because new functions are executable by PUBLIC unless revoked)
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO service_role;

-- 4. Keep the secret key's access explicit
GRANT ALL ON ALL TABLES    IN SCHEMA public TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO service_role;

-- 5. Stop NEW objects created by postgres from being granted to anon / authenticated
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON TABLES    FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM anon, authenticated;

-- 6. Same for objects created by supabase_admin, if the SQL editor is allowed to change that (it may not be)
DO $$
BEGIN
    ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA public REVOKE ALL ON TABLES    FROM anon, authenticated;
    ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
    ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM anon, authenticated;
EXCEPTION WHEN insufficient_privilege OR undefined_object THEN
    RAISE NOTICE 'Could not change the supabase_admin default privileges (%). Every future migration must revoke explicitly and run the grant test.', SQLERRM;
END $$;

NOTIFY pgrst, 'reload schema';

-- Note: anon and authenticated keep USAGE on the public schema on purpose. The REST layer needs it to
-- describe the schema; it grants no access to any table or function.
