-- =====================================================================================
-- Rollback of 004: restores Supabase's default open grants on the public schema.
-- Use it only to undo 004 if something unexpected breaks.
--
-- Before 004, the six older tables (archive, novels, scraper_logs, user_subscriptions, users, websites)
-- were open to anon / authenticated, and the newer tables and functions (from 001 and 003) were
-- deliberately closed. This script restores exactly that state: it re-opens everything, then
-- closes the newer objects again. A function or table created by some later migration is left open
-- by this script; revoke it by hand (see the note at the end of 004).
-- =====================================================================================

GRANT ALL ON ALL TABLES    IN SCHEMA public TO anon, authenticated;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO anon, authenticated;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON TABLES    TO anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON SEQUENCES TO anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON FUNCTIONS TO anon, authenticated;

-- Close the newer tables again (migrations 001 and 003); skip any that do not exist
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'public.user_site_tiers', 'public.pending_notifications', 'public.site_health',
        'public.app_state', 'public.user_caps'
    ] LOOP
        IF to_regclass(t) IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON TABLE %s FROM anon, authenticated', t);
        END IF;
    END LOOP;
END $$;

-- Close the newer functions again (migrations 001 and 003); skip any that do not exist
DO $$
DECLARE f text;
BEGIN
    FOREACH f IN ARRAY ARRAY[
        'public.update_novels_batch(jsonb)',
        'public.sync_novel_titles(jsonb)',
        'public.maintain_notification_queue(interval)',
        'public.claim_due_notifications(int)',
        'public.mark_notifications_sent(uuid[])',
        'public.mark_notifications_dead(uuid[], text)',
        'public.release_failed_notifications(uuid[], text)',
        'public.record_site_result(uuid, text, text)',
        'public.queue_stats_24h()',
        'public.cleanup_notification_logs()',
        'public._state_int(text, int)',
        'public.get_subscription_limits(uuid)',
        'public.subscribe_to_novel(uuid, uuid, text)',
        'public.enforce_subscription_limits()',
        'public.drop_unseen_novel_without_followers()'
    ] LOOP
        IF to_regprocedure(f) IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC, anon, authenticated', f);
        END IF;
    END LOOP;
END $$;

NOTIFY pgrst, 'reload schema';
