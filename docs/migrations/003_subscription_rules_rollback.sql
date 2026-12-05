-- =====================================================================================
-- Rollback of 003.
-- The two pg_cron jobs are restored FIRST: if their saved original commands are missing, the script
-- stops here, before anything is dropped. Then: triggers, functions, the table, settings.
--
-- Notes:
--   * Dropping user_caps also drops any override rows (for example an owner's higher limit).
--   * Novels that the 003 trigger deleted (never-seen, no followers) cannot be restored.
--   * After a rollback, the code that calls subscribe_to_novel stops working: roll the code back too.
-- =====================================================================================

-- put the two cron jobs back exactly as they were
DO $$
DECLARE
    v_old1 text; v_old2 text; v_id1 bigint; v_id2 bigint;
BEGIN
    SELECT value INTO v_old1 FROM public.app_state WHERE key = 'backup_cron_archive_job_before_003';
    SELECT value INTO v_old2 FROM public.app_state WHERE key = 'backup_cron_delete97_job_before_003';
    IF v_old1 IS NULL OR v_old2 IS NULL THEN
        RAISE EXCEPTION 'No saved original cron commands found in app_state; restore the jobs by hand from your notes.';
    END IF;

    SELECT jobid INTO v_id1 FROM cron.job
     WHERE command ~* 'insert\s+into\s+(public\.)?archive' AND command ~* '90\s*days?';
    SELECT jobid INTO v_id2 FROM cron.job
     WHERE command ~* 'delete\s+from\s+(public\.)?novels' AND command ~* '97\s*days?';

    IF v_id1 IS NULL OR v_id2 IS NULL THEN
        RAISE EXCEPTION 'Could not find the two cron jobs to restore; restore them by hand from the saved commands in app_state.';
    END IF;

    PERFORM cron.alter_job(job_id := v_id1, command := v_old1);
    PERFORM cron.alter_job(job_id := v_id2, command := v_old2);
END $$;

DROP TRIGGER IF EXISTS trg_enforce_subscription_limits ON public.user_subscriptions;
DROP TRIGGER IF EXISTS trg_drop_unseen_novel           ON public.user_subscriptions;

DROP FUNCTION IF EXISTS public.subscribe_to_novel(uuid, uuid, text);
DROP FUNCTION IF EXISTS public.enforce_subscription_limits();
DROP FUNCTION IF EXISTS public.drop_unseen_novel_without_followers();
DROP FUNCTION IF EXISTS public.get_subscription_limits(uuid);
DROP FUNCTION IF EXISTS public._state_int(text, int);

DROP TABLE IF EXISTS public.user_caps;

DELETE FROM public.app_state WHERE key IN
    ('default_subscription_cap', 'default_unseen_cap',
     'backup_cron_archive_job_before_003', 'backup_cron_delete97_job_before_003');

NOTIFY pgrst, 'reload schema';
