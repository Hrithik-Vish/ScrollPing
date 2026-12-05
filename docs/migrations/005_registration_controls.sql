-- =====================================================================================
-- 005: registration controls (SA-003) and the settings the admin commands change.
--   * settings in app_state: registration_mode, max_users, invite_code, sending_paused,
--     reregister_cooldown_hours (every one is changed with /admin, no deploy needed)
--   * banned_telegram_ids: Telegram ids that can never register
--   * recent_deletions: the Telegram id of an account that was just deleted, for a cooldown
--     (kept for reregister_cooldown_hours + 1 hour, then purged by pg_cron)
--   * registration_check(): the answer the bot asks BEFORE it creates anything for a new Telegram id
--   * BEFORE INSERT trigger on users: the same ban / cooldown / closed / full rules for EVERY insert path,
--     under one lock, so two simultaneous /start can never take the last slot
--   * AFTER DELETE trigger on users: records the deletion for the cooldown
--   * ban_telegram_user(), unban_telegram_user(), forgive_deletion(), user_counts()
--
-- Safe to run more than once. Run the whole file in the Supabase SQL editor. If the editor reports an
-- error, nothing from that run should be kept; fix the cause and run it again.
--
-- ORDER OF OPERATIONS
--   1. 003 and 004 must already be applied (this file uses public._state_int from 003).
--   2. Run this file BEFORE deploying the code that calls registration_check (the new /start fails until
--      the function exists). The old code keeps working: mode 'open', cap 100.
--   3. Run grant_test.sql: an empty result means pass.
--   4. Add ADMIN_TELEGRAM_USER_IDS to the BOT service in Render (it is only set on the scraper today),
--      then deploy. Without it /admin answers like an unknown command.
--
-- PRIVACY: banned_telegram_ids keeps a Telegram id on purpose (so a banned person cannot come back).
-- recent_deletions keeps the id of a deleted account for about a day. Say both in the privacy note.
--
-- IF pg_cron DOES NOT HAVE cron.schedule(name, schedule, command) in your version (old pg_cron), schedule
-- the purge by hand with the command from section 7.
-- =====================================================================================

-- 1. Settings -----------------------------------------------------------------------------
INSERT INTO public.app_state (key, value) VALUES
    ('registration_mode',         'open'),    -- open | invite | closed   (anything else counts as closed)
    ('max_users',                 '100'),     -- registrations stop at this many users
    ('invite_code',               ''),        -- used only in invite mode; empty means nobody can register
    ('sending_paused',            'false'),   -- anything except 'false' pauses sending (kill switch)
    ('reregister_cooldown_hours', '24')       -- wait after deleting an account before registering again
ON CONFLICT (key) DO NOTHING;

-- 2. Tables -------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.banned_telegram_ids (
    telegram_user_id bigint PRIMARY KEY,
    reason           text CHECK (reason IS NULL OR length(reason) <= 200),
    banned_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.recent_deletions (
    telegram_user_id bigint PRIMARY KEY,
    deleted_at       timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.banned_telegram_ids ENABLE ROW LEVEL SECURITY;      -- on, with NO policies
ALTER TABLE public.recent_deletions    ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.banned_telegram_ids, public.recent_deletions FROM anon, authenticated;
GRANT ALL ON TABLE public.banned_telegram_ids, public.recent_deletions TO service_role;

-- 3. Helper -------------------------------------------------------------------------------
-- Reads a text setting from app_state; a missing row gives p_fallback.
CREATE OR REPLACE FUNCTION public._state_text(p_key text, p_fallback text)
RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT COALESCE((SELECT a.value FROM public.app_state a WHERE a.key = p_key), p_fallback);
$$;

-- 4. The question the bot asks before it creates anything ----------------------------------------
-- Returns one of: 'allowed', 'banned', 'cooldown', 'closed', 'invite_required', 'full'.
-- Checked in that order. A mode that is missing or not one of open / invite / closed counts as closed,
-- and a max_users that is not a whole number falls back to 100: a typo never opens registration up.
CREATE OR REPLACE FUNCTION public.registration_check(p_telegram_user_id bigint, p_code text DEFAULT NULL)
RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_mode  text;
    v_code  text;
    v_hours int;
BEGIN
    IF EXISTS (SELECT 1 FROM public.banned_telegram_ids b WHERE b.telegram_user_id = p_telegram_user_id) THEN
        RETURN 'banned';
    END IF;

    v_hours := public._state_int('reregister_cooldown_hours', 24);
    IF EXISTS (SELECT 1 FROM public.recent_deletions d
                WHERE d.telegram_user_id = p_telegram_user_id
                  AND d.deleted_at > now() - make_interval(hours => v_hours)) THEN
        RETURN 'cooldown';
    END IF;

    v_mode := lower(btrim(public._state_text('registration_mode', 'closed')));
    IF v_mode = 'invite' THEN
        v_code := btrim(public._state_text('invite_code', ''));
        IF v_code = '' THEN
            RETURN 'closed';
        END IF;
        IF p_code IS NULL OR p_code <> v_code THEN
            RETURN 'invite_required';
        END IF;
    ELSIF v_mode <> 'open' THEN
        RETURN 'closed';
    END IF;

    IF (SELECT count(*) FROM public.users) >= public._state_int('max_users', 100) THEN
        RETURN 'full';
    END IF;
    RETURN 'allowed';
END;
$$;

-- 5. Safety net: the same hard rules for EVERY way a users row can be inserted -----------------------
-- (The invite code itself is checked by registration_check only: the code arrives in the /start message,
-- and only the bot, with the secret key, can insert users.)
CREATE OR REPLACE FUNCTION public.enforce_registration_rules()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_mode  text;
    v_hours int;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('registration', 7002));

    IF EXISTS (SELECT 1 FROM public.banned_telegram_ids b WHERE b.telegram_user_id = NEW.telegram_user_id) THEN
        RAISE EXCEPTION 'registration_banned' USING ERRCODE = 'P0001';
    END IF;

    v_hours := public._state_int('reregister_cooldown_hours', 24);
    IF EXISTS (SELECT 1 FROM public.recent_deletions d
                WHERE d.telegram_user_id = NEW.telegram_user_id
                  AND d.deleted_at > now() - make_interval(hours => v_hours)) THEN
        RAISE EXCEPTION 'registration_cooldown' USING ERRCODE = 'P0001';
    END IF;

    v_mode := lower(btrim(public._state_text('registration_mode', 'closed')));
    IF v_mode NOT IN ('open', 'invite')
       OR (v_mode = 'invite' AND btrim(public._state_text('invite_code', '')) = '') THEN
        RAISE EXCEPTION 'registration_closed' USING ERRCODE = 'P0001';
    END IF;

    IF (SELECT count(*) FROM public.users) >= public._state_int('max_users', 100) THEN
        RAISE EXCEPTION 'registration_full' USING ERRCODE = 'P0001';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_enforce_registration_rules ON public.users;
CREATE TRIGGER trg_enforce_registration_rules
    BEFORE INSERT ON public.users
    FOR EACH ROW EXECUTE FUNCTION public.enforce_registration_rules();

-- Every deleted account (self-delete, admin removal, ban, cascade from the auth user) starts the cooldown.
CREATE OR REPLACE FUNCTION public.record_account_deletion()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
BEGIN
    IF OLD.telegram_user_id IS NOT NULL THEN
        INSERT INTO public.recent_deletions (telegram_user_id, deleted_at)
        VALUES (OLD.telegram_user_id, now())
        ON CONFLICT (telegram_user_id) DO UPDATE SET deleted_at = excluded.deleted_at;
    END IF;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_record_account_deletion ON public.users;
CREATE TRIGGER trg_record_account_deletion
    AFTER DELETE ON public.users
    FOR EACH ROW EXECUTE FUNCTION public.record_account_deletion();

-- 6. Admin actions --------------------------------------------------------------------------
-- Adds the id to the ban list (or updates its reason) and returns the user's id if an account exists, so the
-- caller can delete the account (deleting the auth user is done through the admin API, not from here).
CREATE OR REPLACE FUNCTION public.ban_telegram_user(p_telegram_user_id bigint, p_reason text DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_user uuid;
BEGIN
    INSERT INTO public.banned_telegram_ids (telegram_user_id, reason)
    VALUES (p_telegram_user_id, left(p_reason, 200))
    ON CONFLICT (telegram_user_id) DO UPDATE
        SET reason = COALESCE(excluded.reason, public.banned_telegram_ids.reason);

    SELECT u.id INTO v_user FROM public.users u WHERE u.telegram_user_id = p_telegram_user_id;
    RETURN v_user;
END;
$$;

CREATE OR REPLACE FUNCTION public.unban_telegram_user(p_telegram_user_id bigint)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_rows int;
BEGIN
    DELETE FROM public.banned_telegram_ids WHERE telegram_user_id = p_telegram_user_id;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows > 0;
END;
$$;

-- Clears the waiting time after a self-deletion (admin: /admin forgive).
CREATE OR REPLACE FUNCTION public.forgive_deletion(p_telegram_user_id bigint)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    v_rows int;
BEGIN
    DELETE FROM public.recent_deletions WHERE telegram_user_id = p_telegram_user_id;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows > 0;
END;
$$;

-- Counts only, for /admin status and the daily digest.
CREATE OR REPLACE FUNCTION public.user_counts()
RETURNS TABLE (total_users int, active_users int, paused_users int, banned_ids int,
               max_users int, registration_mode text, sending_paused boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT (SELECT count(*) FROM public.users)::int,
           (SELECT count(*) FROM public.users u WHERE u.status = 'active')::int,
           (SELECT count(*) FROM public.users u WHERE u.status <> 'active')::int,
           (SELECT count(*) FROM public.banned_telegram_ids)::int,
           public._state_int('max_users', 100),
           lower(btrim(public._state_text('registration_mode', 'closed'))),
           (lower(btrim(public._state_text('sending_paused', 'false'))) <> 'false');
$$;

-- 7. pg_cron: forget old deletions -------------------------------------------------------------
-- Hourly. Keeps a row for the cooldown plus one hour, so the cooldown is never cut short by the purge.
SELECT cron.schedule('purge-recent-deletions', '17 * * * *', $job$
    DELETE FROM public.recent_deletions
     WHERE deleted_at < now() - make_interval(hours => public._state_int('reregister_cooldown_hours', 24) + 1)
$job$);

-- 8. Permissions: the secret key (service_role) only ---------------------------------------------
REVOKE ALL ON FUNCTION public._state_text(text, text)                    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.registration_check(bigint, text)           FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.enforce_registration_rules()               FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.record_account_deletion()                  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.ban_telegram_user(bigint, text)            FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.unban_telegram_user(bigint)                FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.forgive_deletion(bigint)                   FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.user_counts()                              FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public._state_text(text, text)                 TO service_role;
GRANT EXECUTE ON FUNCTION public.registration_check(bigint, text)        TO service_role;
GRANT EXECUTE ON FUNCTION public.ban_telegram_user(bigint, text)         TO service_role;
GRANT EXECUTE ON FUNCTION public.unban_telegram_user(bigint)             TO service_role;
GRANT EXECUTE ON FUNCTION public.forgive_deletion(bigint)                TO service_role;
GRANT EXECUTE ON FUNCTION public.user_counts()                           TO service_role;

-- 9. Make the API see the new functions now
NOTIFY pgrst, 'reload schema';
