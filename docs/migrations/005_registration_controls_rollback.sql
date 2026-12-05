-- =====================================================================================
-- Rollback of 005. Order: the pg_cron job, triggers, functions, tables, settings.
--
-- Notes:
--   * Dropping the tables drops the ban list and the cooldown records. Banned people can register again.
--   * After a rollback, the code that calls registration_check / user_counts and the pause flag stops
--     working: roll the code back too (the old code needs none of this).
--   * 003 (public._state_int) is NOT touched.
-- =====================================================================================

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM cron.job WHERE jobname = 'purge-recent-deletions') THEN
        PERFORM cron.unschedule('purge-recent-deletions');
    END IF;
END $$;

DROP TRIGGER IF EXISTS trg_enforce_registration_rules ON public.users;
DROP TRIGGER IF EXISTS trg_record_account_deletion    ON public.users;

DROP FUNCTION IF EXISTS public.enforce_registration_rules();
DROP FUNCTION IF EXISTS public.record_account_deletion();
DROP FUNCTION IF EXISTS public.registration_check(bigint, text);
DROP FUNCTION IF EXISTS public.ban_telegram_user(bigint, text);
DROP FUNCTION IF EXISTS public.unban_telegram_user(bigint);
DROP FUNCTION IF EXISTS public.forgive_deletion(bigint);
DROP FUNCTION IF EXISTS public.user_counts();
DROP FUNCTION IF EXISTS public._state_text(text, text);

DROP TABLE IF EXISTS public.banned_telegram_ids;
DROP TABLE IF EXISTS public.recent_deletions;

DELETE FROM public.app_state WHERE key IN
    ('registration_mode', 'max_users', 'invite_code', 'sending_paused', 'reregister_cooldown_hours');

NOTIFY pgrst, 'reload schema';
