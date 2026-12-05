-- =====================================================================================
-- 003: subscription rules.
--   * default limits in app_state, per-user overrides in user_caps
--   * subscribe_to_novel(): the whole "follow this novel" action in ONE transaction
--   * BEFORE INSERT trigger on user_subscriptions: enforces the same limits for every insert path
--   * AFTER DELETE trigger: deletes a never-seen novel (latest_chap = -1) when its last follower goes
--   * pg_cron: the 97-day novel cleanup and the 90-day archive marker skip novels that have followers
--
-- Safe to run more than once. Run the whole file in the Supabase SQL editor. If the editor reports an
-- error, nothing from that run should be kept; fix the cause and run it again.
--
-- ORDER OF OPERATIONS
--   1. Run this file BEFORE deploying the code that calls subscribe_to_novel (the new code fails
--      until the function exists). The old code keeps working: the total limit is the same 50, and
--      the never-seen limit starts at 1000, which the old code never reaches.
--   2. Deploy the code.
--   3. Lower the never-seen limit:
--        UPDATE public.app_state SET value = '10', updated_at = now() WHERE key = 'default_unseen_cap';
--
-- IF THE pg_cron STEP (section 6) ABORTS
--   It looks for exactly one job that inserts into archive for novels older than 90 days and exactly one
--   that deletes from novels older than 97 days. If it cannot find them, it stops with a message and
--   changes nothing. Then:
--     a. select jobid, jobname, schedule, command from cron.job order by jobid;
--     b. copy both original commands somewhere safe and store them in app_state under the keys
--        'backup_cron_archive_job_before_003' and 'backup_cron_delete97_job_before_003';
--     c. change each job with  select cron.alter_job(job_id := <id>, command := $x$ ... $x$);
--        using the two commands from section 6 below;
--     d. if cron.alter_job does not exist in your pg_cron version, use cron.unschedule(<id>) and then
--        cron.schedule('<same name>', '<same schedule>', $x$ ... $x$) instead.
-- =====================================================================================

-- 1. Settings -----------------------------------------------------------------------------
INSERT INTO public.app_state (key, value) VALUES
    ('default_subscription_cap', '50'),     -- later: UPDATE ... SET value = '30'
    ('default_unseen_cap',       '1000')    -- UPDATE to '10' right after the new code is deployed
ON CONFLICT (key) DO NOTHING;

CREATE TABLE IF NOT EXISTS public.user_caps (
    user_id    uuid PRIMARY KEY REFERENCES public.users(id) ON DELETE CASCADE,
    total_cap  integer CHECK (total_cap  IS NULL OR total_cap  BETWEEN 0 AND 10000),
    unseen_cap integer CHECK (unseen_cap IS NULL OR unseen_cap BETWEEN 0 AND 10000),
    note       text,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.user_caps ENABLE ROW LEVEL SECURITY;          -- on, with NO policies
REVOKE ALL ON TABLE public.user_caps FROM anon, authenticated;

-- 2. Helpers ------------------------------------------------------------------------------
-- Reads a whole-number setting from app_state. A missing row or a non-numeric value falls back
-- to p_fallback, so a typo in the settings can never switch a limit off.
CREATE OR REPLACE FUNCTION public._state_int(p_key text, p_fallback int)
RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT COALESCE(
        (SELECT CASE WHEN a.value ~ '^[0-9]{1,5}$' THEN a.value::int END
           FROM public.app_state a WHERE a.key = p_key),
        p_fallback);
$$;

-- The limits that apply to one user: their user_caps override if it has a value, else the default.
CREATE OR REPLACE FUNCTION public.get_subscription_limits(p_user_id uuid)
RETURNS TABLE (total_cap int, unseen_cap int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT
        COALESCE((SELECT c.total_cap  FROM public.user_caps c WHERE c.user_id = p_user_id),
                 public._state_int('default_subscription_cap', 50)),
        COALESCE((SELECT c.unseen_cap FROM public.user_caps c WHERE c.user_id = p_user_id),
                 public._state_int('default_unseen_cap', 10));
$$;

-- 3. The follow action, atomically ---------------------------------------------------------
-- Returns one of: 'added', 'already_subscribed', 'limit_reached', 'unseen_limit_reached'.
-- The per-user advisory lock serialises two adds by the same user. FOR KEY SHARE on the novel row
-- stops a concurrent "last unfollow" from deleting the novel between our look-up and our insert.
CREATE OR REPLACE FUNCTION public.subscribe_to_novel(p_user_id uuid, p_web_id uuid, p_slug text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_novel uuid;
    v_latest numeric;
    v_total_cap int;
    v_unseen_cap int;
    v_total int;
    v_unseen int;
    v_inserted int;
BEGIN
    IF p_slug IS NULL OR length(p_slug) NOT BETWEEN 1 AND 150 THEN
        RAISE EXCEPTION 'invalid_slug' USING ERRCODE = 'P0001';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(p_user_id::text, 7001));

    SELECT n.id, n.latest_chap INTO v_novel, v_latest
      FROM public.novels n
     WHERE n.web_id = p_web_id AND n.novel_name = p_slug
       FOR KEY SHARE;

    IF v_novel IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.user_subscriptions s
         WHERE s.user_id = p_user_id AND s.novel_id = v_novel) THEN
        RETURN 'already_subscribed';
    END IF;

    SELECT l.total_cap, l.unseen_cap INTO v_total_cap, v_unseen_cap
      FROM public.get_subscription_limits(p_user_id) AS l;

    SELECT count(*) INTO v_total
      FROM public.user_subscriptions s WHERE s.user_id = p_user_id;
    IF v_total >= v_total_cap THEN
        RETURN 'limit_reached';
    END IF;

    -- a novel that does not exist yet will be created at -1, so it counts as never-seen
    IF v_novel IS NULL OR v_latest = -1 THEN
        SELECT count(*) INTO v_unseen
          FROM public.user_subscriptions s
          JOIN public.novels n ON n.id = s.novel_id
         WHERE s.user_id = p_user_id AND n.latest_chap = -1;
        IF v_unseen >= v_unseen_cap THEN
            RETURN 'unseen_limit_reached';
        END IF;
    END IF;

    IF v_novel IS NULL THEN
        INSERT INTO public.novels (novel_name, web_id, updated_at)
        VALUES (p_slug, p_web_id, now())
        ON CONFLICT (web_id, novel_name) DO NOTHING
        RETURNING id INTO v_novel;

        IF v_novel IS NULL THEN            -- another user created it a moment ago
            SELECT n.id INTO v_novel
              FROM public.novels n
             WHERE n.web_id = p_web_id AND n.novel_name = p_slug
               FOR KEY SHARE;
            IF v_novel IS NULL THEN
                RAISE EXCEPTION 'novel_vanished' USING ERRCODE = 'P0001';
            END IF;
        END IF;
    END IF;

    INSERT INTO public.user_subscriptions (user_id, novel_id)
    VALUES (p_user_id, v_novel)
    ON CONFLICT (user_id, novel_id) DO NOTHING;
    GET DIAGNOSTICS v_inserted = ROW_COUNT;

    IF v_inserted = 0 THEN
        RETURN 'already_subscribed';
    END IF;
    RETURN 'added';
END;
$$;

-- 4. Safety net: the same limits for EVERY way a subscription row can be inserted -----------------
CREATE OR REPLACE FUNCTION public.enforce_subscription_limits()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_total_cap int;
    v_unseen_cap int;
    v_total int;
    v_unseen int;
    v_target_unseen boolean;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.user_id::text, 7001));   -- same lock as above (re-entrant)

    SELECT l.total_cap, l.unseen_cap INTO v_total_cap, v_unseen_cap
      FROM public.get_subscription_limits(NEW.user_id) AS l;

    SELECT count(*) INTO v_total
      FROM public.user_subscriptions s WHERE s.user_id = NEW.user_id;
    IF v_total >= v_total_cap THEN
        RAISE EXCEPTION 'subscription_limit_reached' USING ERRCODE = 'P0001';
    END IF;

    SELECT (n.latest_chap = -1) INTO v_target_unseen
      FROM public.novels n WHERE n.id = NEW.novel_id;
    IF COALESCE(v_target_unseen, false) THEN
        SELECT count(*) INTO v_unseen
          FROM public.user_subscriptions s
          JOIN public.novels n ON n.id = s.novel_id
         WHERE s.user_id = NEW.user_id AND n.latest_chap = -1;
        IF v_unseen >= v_unseen_cap THEN
            RAISE EXCEPTION 'unseen_limit_reached' USING ERRCODE = 'P0001';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_enforce_subscription_limits ON public.user_subscriptions;
CREATE TRIGGER trg_enforce_subscription_limits
    BEFORE INSERT ON public.user_subscriptions
    FOR EACH ROW EXECUTE FUNCTION public.enforce_subscription_limits();

-- 5. Delete a never-seen novel when its last follower goes -----------------------------------
-- Lock the novel row FIRST (waits for a subscriber that is mid-insert), THEN look again for followers.
-- In READ COMMITTED every statement gets a fresh snapshot, so the second statement sees that subscriber.
CREATE OR REPLACE FUNCTION public.drop_unseen_novel_without_followers()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_locked uuid;
BEGIN
    SELECT n.id INTO v_locked
      FROM public.novels n
     WHERE n.id = OLD.novel_id AND n.latest_chap = -1
       FOR UPDATE;
    IF v_locked IS NULL THEN
        RETURN NULL;     -- novel already gone (cascade), or the scraper has seen it: keep it
    END IF;

    IF NOT EXISTS (SELECT 1 FROM public.user_subscriptions s WHERE s.novel_id = OLD.novel_id) THEN
        DELETE FROM public.novels WHERE id = v_locked;
    END IF;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_drop_unseen_novel ON public.user_subscriptions;
CREATE TRIGGER trg_drop_unseen_novel
    AFTER DELETE ON public.user_subscriptions
    FOR EACH ROW EXECUTE FUNCTION public.drop_unseen_novel_without_followers();

-- 6. pg_cron: stop deleting (and archiving) novels that still have followers -----------------------
-- The jobs are found by what their command does, not by hard-coded ids. The script ABORTS if it does not
-- find exactly one of each (see the header for the manual path). The original commands are saved in
-- app_state first (only the first time) so the rollback can restore them.
DO $$
DECLARE
    v_n1 int; v_id1 bigint; v_old1 text;
    v_n2 int; v_id2 bigint; v_old2 text;
BEGIN
    SELECT count(*), max(jobid), max(command) INTO v_n1, v_id1, v_old1
      FROM cron.job
     WHERE command ~* 'insert\s+into\s+(public\.)?archive' AND command ~* '90\s*days?';

    SELECT count(*), max(jobid), max(command) INTO v_n2, v_id2, v_old2
      FROM cron.job
     WHERE command ~* 'delete\s+from\s+(public\.)?novels' AND command ~* '97\s*days?';

    IF v_n1 <> 1 OR v_n2 <> 1 THEN
        RAISE EXCEPTION 'Could not identify the 90-day archive job (found %) and the 97-day delete job (found %). Change them by hand: see the header comment of this file.', v_n1, v_n2;
    END IF;

    INSERT INTO public.app_state (key, value) VALUES
        ('backup_cron_archive_job_before_003', v_old1),
        ('backup_cron_delete97_job_before_003', v_old2)
    ON CONFLICT (key) DO NOTHING;

    RAISE NOTICE 'old archive job % command: %', v_id1, v_old1;
    RAISE NOTICE 'old 97-day job % command: %', v_id2, v_old2;

    PERFORM cron.alter_job(job_id := v_id1, command := $archive$
        INSERT INTO public.archive (novel_id)
        SELECT n.id FROM public.novels n
         WHERE n.updated_at < now() - interval '90 days'
           AND NOT EXISTS (SELECT 1 FROM public.user_subscriptions s WHERE s.novel_id = n.id)
           AND NOT EXISTS (SELECT 1 FROM public.archive a WHERE a.novel_id = n.id)
    $archive$);

    PERFORM cron.alter_job(job_id := v_id2, command := $delete97$
        DELETE FROM public.novels n
         WHERE n.updated_at < now() - interval '97 days'
           AND NOT EXISTS (SELECT 1 FROM public.user_subscriptions s WHERE s.novel_id = n.id)
    $delete97$);
END $$;

-- 7. Permissions: the secret key (service_role) only ---------------------------------------------
REVOKE ALL ON FUNCTION public._state_int(text, int)                    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.get_subscription_limits(uuid)            FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.subscribe_to_novel(uuid, uuid, text)     FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.enforce_subscription_limits()            FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.drop_unseen_novel_without_followers()    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public._state_int(text, int)                 TO service_role;
GRANT EXECUTE ON FUNCTION public.get_subscription_limits(uuid)         TO service_role;
GRANT EXECUTE ON FUNCTION public.subscribe_to_novel(uuid, uuid, text)  TO service_role;

-- 8. Make the API see the new functions now
NOTIFY pgrst, 'reload schema';
