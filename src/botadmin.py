"""botadmin.py - the /admin command and the guards that protect the bot (SA-003, SA-004).

What lives here:
  * the /admin command for the people in ADMIN_TELEGRAM_USER_IDS. It is NOT in the Telegram command menu: an admin
    sends /admin and gets the list of admin commands in plain words. Everyone else gets the normal "I do not know
    that command" answer, so the command is invisible to them.
  * BannedCache: the ban list, kept in memory and refreshed about once a minute, so banned people are dropped
    before they cost a database call.
  * the numbers for the global limiter (a second token bucket behind the per-user one) and the backlog alarm.

Nothing here talks to Telegram's servers directly except through the objects it is handed (the update, the
context, the application), so every part is testable with fakes.
"""

import asyncio
import html
import logging
import time

from src import database

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- guards

# The global limiter: every update that passed its sender's own bucket spends one token here. Over the limit an
# update is dropped silently (a reply per user would cost a Telegram call each, which is exactly what an attack
# wants). Admins skip this bucket, so they can always act.
GLOBAL_BURST = 20
GLOBAL_REFILL_PER_SECOND = 5.0

BAN_CACHE_SECONDS = 60.0
BAN_CACHE_RETRY_SECONDS = 15.0

# The backlog alarm: PTB handles one update at a time, so a deep update queue means the bot is falling behind.
BACKLOG_ALARM_DEPTH = 50
BACKLOG_CHECK_SECONDS = 30
BACKLOG_ALARM_COOLDOWN_SECONDS = 1800


class BannedCache:
    """The banned Telegram ids, refreshed at most every BAN_CACHE_SECONDS. A failed refresh keeps the previous list
    and is retried sooner. Failing open is fine here: a banned person's account is deleted when they are banned and
    the database refuses their registration anyway, so a stale list only costs a few spare replies."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._ids = frozenset()
        self._next_refresh = 0.0

    def is_stale(self):
        return self._clock() >= self._next_refresh

    def apply(self, loaded):
        """loaded: a set of ids, or None when the read failed."""
        now = self._clock()
        if loaded is None:
            self._next_refresh = now + BAN_CACHE_RETRY_SECONDS
            return
        self._ids = frozenset(loaded)
        self._next_refresh = now + BAN_CACHE_SECONDS

    def contains(self, user_id):
        return user_id in self._ids

    def add(self, user_id):
        self._ids = self._ids | {user_id}

    def discard(self, user_id):
        self._ids = self._ids - {user_id}

    def __len__(self):
        return len(self._ids)


def backlog_alarm_due(depth, last_alert_at, now):
    """True when the update queue is deep and no alarm went out in the last BACKLOG_ALARM_COOLDOWN_SECONDS."""
    if depth < BACKLOG_ALARM_DEPTH:
        return False
    return last_alert_at is None or now - last_alert_at >= BACKLOG_ALARM_COOLDOWN_SECONDS


def backlog_message(depth):
    return (f"\u26A0\uFE0F ScrollPing bot backlog: {depth} updates are waiting. "
            "The bot is falling behind. /admin status shows the live number.")


async def backlog_check_once(application, state, clock=time.monotonic):
    """One look at the queue. state is a dict that remembers when the last alarm went out. Returns True when an
    alarm was sent to at least one admin."""
    admin_ids = application.bot_data.get("admin_ids") or ()
    if not admin_ids:
        return False
    depth = application.update_queue.qsize()
    now = clock()
    if not backlog_alarm_due(depth, state.get("last_alert_at"), now):
        return False
    state["last_alert_at"] = now
    sent = False
    for admin_id in admin_ids:
        try:
            await application.bot.send_message(admin_id, backlog_message(depth))
            sent = True
        except Exception:
            logger.warning("could not send the backlog alarm to an admin", exc_info=True)
    return sent


async def backlog_watch(application, sleep=asyncio.sleep, clock=time.monotonic):
    """Runs for as long as the bot does: every BACKLOG_CHECK_SECONDS, alarm the admins if the queue is deep."""
    state = {}
    while True:
        await sleep(BACKLOG_CHECK_SECONDS)
        try:
            await backlog_check_once(application, state, clock)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("backlog check failed", exc_info=True)


# ---------------------------------------------------------------- the /admin command

def esc(value):
    return html.escape(str(value), quote=False)


# Plain words on purpose. < and > are written as &lt; and &gt; because the bot sends HTML.
ADMIN_HELP = (
    "<b>Admin commands</b> (only you can see these)\n\n"
    "/admin status - how many users, whether sending is paused, who can register, how busy the bot is\n"
    "/admin pause - stop sending alerts to everyone. Scraping goes on. Alerts that wait more than a day are dropped\n"
    "/admin resume - start sending alerts again\n"
    "/admin mode open|invite|closed - who may register: anyone, only people with the invite link, or nobody\n"
    "/admin cap &lt;number&gt; - the most users allowed. New people are refused when it is reached\n"
    "/admin invite &lt;code&gt; - set the invite code (4 to 64 letters, numbers, - or _) and get the invite link\n"
    "/admin invite off - remove the invite code\n"
    "/admin invite - show the current invite link\n"
    "/admin ban &lt;telegram id&gt; [reason] - delete that person's account and never let them register again\n"
    "/admin unban &lt;telegram id&gt; - let them register again\n"
    "/admin banned - the last 20 banned ids\n"
    "/admin remove &lt;telegram id&gt; - delete that person's account and data (they can sign up again after the waiting time)\n"
    "/admin forgive &lt;telegram id&gt; - cancel the waiting time after someone deleted their own account\n"
    "/admin user &lt;telegram id&gt; - is this person registered, active or paused, and how many novels they follow"
)

ADMIN_TEXT = {
    "unknown": "I do not know that admin command. Send /admin to see the list.",
    "need_id": "Please give a Telegram id, a whole number. Example: /admin {command} 123456789",
    "is_admin": "That id belongs to an admin, so I will not do that.",
    "db_failed": "I could not reach the database just now. Nothing was changed. Try again in a moment.",
    "paused": "\u23F8 Sending is PAUSED. Scraping goes on and alerts keep queueing. Alerts that wait more than a day are dropped. /admin resume starts sending again.",
    "resumed": "\u25B6\uFE0F Sending is ON again.",
    "mode_set": "Registration is now: {mode}.",
    "mode_usage": "Use /admin mode open, /admin mode invite or /admin mode closed.",
    "mode_invite_no_code": "\n\nNo invite code is set yet, so nobody can register in invite mode. Set one with /admin invite &lt;code&gt;.",
    "cap_set": "The user limit is now {cap}.",
    "cap_usage": "Use /admin cap followed by a whole number from 0 to {limit}. Example: /admin cap 100",
    "invite_set": "Invite code set.\nInvite link: {link}\n\nIt only works while registration is in invite mode (/admin mode invite).",
    "invite_off": "Invite code removed. In invite mode nobody can register until you set a new one.",
    "invite_none": "No invite code is set. Use /admin invite &lt;code&gt;.",
    "invite_show": "Invite link: {link}\nRegistration mode: {mode}",
    "invite_bad": "The code must be 4 to 64 letters, numbers, - or _ (no spaces). Example: /admin invite spring-2027",
    "banned_ok": "Banned {id}. Account deleted: {removed}.",
    "banned_partial": "Banned {id}, but I could not delete the account. Run /admin remove {id} to finish.",
    "banned_failed": "I could not ban that id. Nothing was changed.",
    "unbanned": "Unbanned {id}. They can register again.",
    "not_banned": "{id} was not banned.",
    "banned_none": "Nobody is banned.",
    "removed": "Deleted the account and data of {id}. They can sign up again after the waiting time (/admin forgive {id} cancels it).",
    "not_found": "{id} has no account.",
    "forgiven": "The waiting time for {id} is cleared.",
    "not_waiting": "{id} was not waiting.",
}


def is_admin(update, context):
    user = update.effective_user
    admin_ids = context.application.bot_data.get("admin_ids") or ()
    return user is not None and user.id in admin_ids


def parse_telegram_id(text):
    """A Telegram user id from text: a whole positive number, or None."""
    text = (text or "").strip()
    if not text.isascii() or not text.isdigit():
        return None
    number = int(text)
    return number if 0 < number < 2 ** 63 else None


def invite_link(bot_username, code):
    return f"https://t.me/{bot_username}?start={code}"


def _reply(update, text):
    return update.effective_message.reply_text(text)


async def handle_admin(update, context, run_db):
    """The /admin command. The caller has already checked is_admin; run_db runs a blocking function off the
    event loop. Replies with plain words; nothing here ever puts titles, names or messages in a reply."""
    args = [a for a in (context.args or [])]
    if not args or args[0].lower() == "help":
        await _reply(update, ADMIN_HELP)
        return

    command = args[0].lower()
    rest = args[1:]
    handler = _COMMANDS.get(command)
    if handler is None:
        await _reply(update, ADMIN_TEXT["unknown"])
        return
    logger.info("admin command: %s", command)
    await handler(update, context, rest, run_db)


# ---- one function per subcommand

async def _status(update, context, rest, run_db):
    counts = await run_db(database.get_user_counts)
    if counts is None:
        await _reply(update, ADMIN_TEXT["db_failed"])
        return
    settings = await run_db(database.read_admin_settings)
    orphans = await run_db(database.count_orphan_auth_users)
    scrape_age = await run_db(database.last_scrape_age_minutes)
    code_set = "unknown" if settings is None else ("set" if settings["invite_code_set"] else "not set")
    backlog = context.application.update_queue.qsize() if hasattr(context.application, "update_queue") else "?"
    paused = bool(counts.get("sending_paused"))
    lines = [
        "<b>Status</b>",
        f"Users: {esc(counts.get('total_users'))} ({esc(counts.get('active_users'))} active, "
        f"{esc(counts.get('paused_users'))} paused), limit {esc(counts.get('max_users'))}",
        f"Registration: {esc(counts.get('registration_mode'))} (invite code {code_set})",
        "Sending alerts: " + ("\u23F8 PAUSED" if paused else "on"),
        f"Banned ids: {esc(counts.get('banned_ids'))}",
        "Leftover sign-up accounts: " + ("unknown" if orphans is None else
                                         f"{orphans}" + (" (reused when that person sends /start)" if orphans else "")),
        f"Bot backlog: {esc(backlog)} waiting",
        scrape_line(scrape_age),
    ]
    await _reply(update, "\n".join(lines))


SCRAPE_STALE_MINUTES = 180            # no site checked for 3 hours: something is wrong with the scraper


def scrape_line(age_minutes):
    """The /admin status line about the last scraper run."""
    if age_minutes is None:
        return "Last scrape: unknown (no site checked yet, or the database could not be read)"
    if age_minutes < 120:
        text = f"{age_minutes} min ago"
    else:
        text = f"{age_minutes // 60} h {age_minutes % 60} min ago"
    warning = " \u26A0\uFE0F more than 3 hours: check the scraper" if age_minutes > SCRAPE_STALE_MINUTES else ""
    return f"Last scrape: {text}{warning}"


async def _pause(update, context, rest, run_db):
    ok = await run_db(database.set_app_state, database.SENDING_PAUSED_KEY, "true")
    await _reply(update, ADMIN_TEXT["paused"] if ok else ADMIN_TEXT["db_failed"])


async def _resume(update, context, rest, run_db):
    ok = await run_db(database.set_app_state, database.SENDING_PAUSED_KEY, "false")
    await _reply(update, ADMIN_TEXT["resumed"] if ok else ADMIN_TEXT["db_failed"])


async def _mode(update, context, rest, run_db):
    mode = rest[0].lower() if rest else ""
    if mode not in database.REGISTRATION_MODES:
        await _reply(update, ADMIN_TEXT["mode_usage"])
        return
    ok = await run_db(database.set_app_state, "registration_mode", mode)
    if not ok:
        await _reply(update, ADMIN_TEXT["db_failed"])
        return
    text = ADMIN_TEXT["mode_set"].format(mode=mode)
    if mode == "invite":
        code = await run_db(database.get_invite_code)
        if code == "":
            text += ADMIN_TEXT["mode_invite_no_code"]
    await _reply(update, text)


async def _cap(update, context, rest, run_db):
    raw = rest[0] if rest else ""
    if not raw.isascii() or not raw.isdigit() or int(raw) > database.MAX_USERS_LIMIT:
        await _reply(update, ADMIN_TEXT["cap_usage"].format(limit=database.MAX_USERS_LIMIT))
        return
    cap = int(raw)
    ok = await run_db(database.set_app_state, "max_users", str(cap))
    await _reply(update, ADMIN_TEXT["cap_set"].format(cap=cap) if ok else ADMIN_TEXT["db_failed"])


async def _invite(update, context, rest, run_db):
    username = getattr(context.bot, "username", None) or "the_bot"
    if not rest:
        code = await run_db(database.get_invite_code)
        if code is None:
            await _reply(update, ADMIN_TEXT["db_failed"])
        elif code == "":
            await _reply(update, ADMIN_TEXT["invite_none"])
        else:
            counts = await run_db(database.get_user_counts)
            mode = (counts or {}).get("registration_mode", "unknown")
            await _reply(update, ADMIN_TEXT["invite_show"].format(link=esc(invite_link(username, code)), mode=esc(mode)))
        return

    value = rest[0]
    if value.lower() == "off":
        ok = await run_db(database.set_app_state, "invite_code", "")
        await _reply(update, ADMIN_TEXT["invite_off"] if ok else ADMIN_TEXT["db_failed"])
        return
    if not database.INVITE_CODE_PATTERN.match(value):
        await _reply(update, ADMIN_TEXT["invite_bad"])
        return
    ok = await run_db(database.set_app_state, "invite_code", value)
    if not ok:
        await _reply(update, ADMIN_TEXT["db_failed"])
        return
    await _reply(update, ADMIN_TEXT["invite_set"].format(link=esc(invite_link(username, value))))


def _target(update, context, rest, command):
    """(telegram id, None) for a usable target, or (None, reply text)."""
    target = parse_telegram_id(rest[0] if rest else "")
    if target is None:
        return None, ADMIN_TEXT["need_id"].format(command=command)
    return target, None


def _target_not_admin(update, context, rest, command):
    target, problem = _target(update, context, rest, command)
    if problem:
        return None, problem
    if target in (context.application.bot_data.get("admin_ids") or ()):
        return None, ADMIN_TEXT["is_admin"]
    return target, None


async def _ban(update, context, rest, run_db):
    target, problem = _target_not_admin(update, context, rest, "ban")
    if problem:
        await _reply(update, problem)
        return
    reason = " ".join(rest[1:]).strip()[:200] or None
    result = await run_db(database.ban_user, target, reason)
    if not result["ok"]:
        await _reply(update, ADMIN_TEXT["banned_failed"])
        return
    cache = context.application.bot_data.get("banned")
    if cache is not None:
        cache.add(target)
    if result["removed"]:
        await _reply(update, ADMIN_TEXT["banned_ok"].format(id=target, removed="yes"))
    else:
        # either they had no account, or the account could not be deleted: ask which
        user = await run_db(database.user_overview, target)
        if user and user.get("registered"):
            await _reply(update, ADMIN_TEXT["banned_partial"].format(id=target))
        else:
            await _reply(update, ADMIN_TEXT["banned_ok"].format(id=target, removed="no account"))


async def _unban(update, context, rest, run_db):
    target, problem = _target(update, context, rest, "unban")
    if problem:
        await _reply(update, problem)
        return
    result = await run_db(database.unban_user, target)
    if result is None:
        await _reply(update, ADMIN_TEXT["db_failed"])
        return
    cache = context.application.bot_data.get("banned")
    if cache is not None:
        cache.discard(target)
    await _reply(update, ADMIN_TEXT["unbanned" if result else "not_banned"].format(id=target))


async def _banned(update, context, rest, run_db):
    rows = await run_db(database.list_banned, 20)
    if rows is None:
        await _reply(update, ADMIN_TEXT["db_failed"])
        return
    if not rows:
        await _reply(update, ADMIN_TEXT["banned_none"])
        return
    lines = ["<b>Banned ids</b> (newest first)"]
    for row in rows:
        reason = f" - {esc(row['reason'])}" if row.get("reason") else ""
        lines.append(f"{esc(row['telegram_user_id'])}{reason}")
    await _reply(update, "\n".join(lines))


async def _remove(update, context, rest, run_db):
    target, problem = _target_not_admin(update, context, rest, "remove")
    if problem:
        await _reply(update, problem)
        return
    result = await run_db(database.remove_user, target)
    if result == "error":
        await _reply(update, ADMIN_TEXT["db_failed"])
    elif result == "not_found":
        await _reply(update, ADMIN_TEXT["not_found"].format(id=target))
    else:
        await _reply(update, ADMIN_TEXT["removed"].format(id=target))


async def _forgive(update, context, rest, run_db):
    target, problem = _target(update, context, rest, "forgive")
    if problem:
        await _reply(update, problem)
        return
    result = await run_db(database.forgive_user, target)
    if result is None:
        await _reply(update, ADMIN_TEXT["db_failed"])
    else:
        await _reply(update, ADMIN_TEXT["forgiven" if result else "not_waiting"].format(id=target))


async def _user(update, context, rest, run_db):
    target, problem = _target(update, context, rest, "user")
    if problem:
        await _reply(update, problem)
        return
    info = await run_db(database.user_overview, target)
    if info is None:
        await _reply(update, ADMIN_TEXT["db_failed"])
        return
    if info["registered"]:
        text = f"{esc(target)}: registered, {esc(info.get('status') or 'unknown')}, follows {esc(info.get('follows'))} novel(s)"
    else:
        text = f"{esc(target)}: not registered"
    if info["banned"]:
        text += ", BANNED"
    await _reply(update, text)


_COMMANDS = {
    "status": _status,
    "pause": _pause,
    "resume": _resume,
    "mode": _mode,
    "cap": _cap,
    "invite": _invite,
    "ban": _ban,
    "unban": _unban,
    "banned": _banned,
    "remove": _remove,
    "forgive": _forgive,
    "user": _user,
}
