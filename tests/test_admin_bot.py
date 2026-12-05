"""SA-003 and SA-004, bot side: the /admin command, the ban cache, the global limiter, the backlog alarm, and the
registration refusal messages. Fakes stand in for Telegram and for the database."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import bot, botadmin, database
from src.database import Registration
from src.ratelimiter import TokenBucketLimiter

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "site_parse_rules.json").read_text(encoding="utf-8"))

ADMIN = 111
OTHER_ADMIN = 222
STRANGER = 333


def run(coro):
    return asyncio.run(coro)


async def fake_run_db(function, *args):
    return function(*args)


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, reply_markup=None):
        self.replies.append(text)


def make_update(user_id=ADMIN, chat_type="private"):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, username="someone", first_name="Some"),
        effective_chat=SimpleNamespace(type=chat_type),
        effective_message=FakeMessage(),
        callback_query=None,
    )


class FakeQueue:
    def __init__(self, depth=0):
        self.depth = depth

    def qsize(self):
        return self.depth


class FakeBot:
    username = "ScrollPingBot"

    def __init__(self, fail_for=()):
        self.sent, self.fail_for = [], set(fail_for)

    async def send_message(self, chat_id, text):
        if chat_id in self.fail_for:
            raise RuntimeError("blocked")
        self.sent.append((chat_id, text))


def make_context(args=None, admin_ids=(ADMIN, OTHER_ADMIN), banned=None, depth=0, limiter=None, global_limiter=None):
    bot_data = {"rules": RULES, "limiter": limiter or TokenBucketLimiter(), "admin_ids": frozenset(admin_ids)}
    if banned is not None:
        bot_data["banned"] = banned
    if global_limiter is not None:
        bot_data["global_limiter"] = global_limiter
    return SimpleNamespace(
        args=args or [], user_data={}, error=None, bot=FakeBot(),
        application=SimpleNamespace(bot_data=bot_data, update_queue=FakeQueue(depth), bot=FakeBot()),
    )


def admin(*args, user_id=ADMIN, **context_kwargs):
    """Run /admin with these arguments; returns (replies, context)."""
    update, context = make_update(user_id), make_context(list(args), **context_kwargs)
    run(botadmin.handle_admin(update, context, fake_run_db))
    return update.effective_message.replies, context


@pytest.fixture
def state(monkeypatch):
    """A scripted database for the admin command. Every write is recorded."""
    s = {"writes": [], "write_ok": True, "counts": {
        "total_users": 12, "active_users": 11, "paused_users": 1, "banned_ids": 3, "max_users": 100,
        "registration_mode": "open", "sending_paused": False},
        "invite_code": "", "ban_result": {"ok": True, "removed": True}, "unban": True, "forgive": True,
        "remove": "removed", "banned_rows": [], "overview": {"registered": False, "status": None, "follows": None, "banned": False},
        "orphans": 0, "scrape_age": 23, "calls": []}

    def set_app_state(key, value):
        s["writes"].append((key, value))
        return s["write_ok"]

    def record(name, value):
        def function(*args):
            s["calls"].append((name, args))
            return value() if callable(value) else value
        return function

    monkeypatch.setattr(database, "set_app_state", set_app_state)
    monkeypatch.setattr(database, "get_user_counts", lambda: s["counts"])
    monkeypatch.setattr(database, "read_admin_settings",
                        lambda: None if s["invite_code"] is None else {"invite_code_set": bool(s["invite_code"])})
    monkeypatch.setattr(database, "get_invite_code", lambda: s["invite_code"])
    monkeypatch.setattr(database, "ban_user", record("ban", lambda: s["ban_result"]))
    monkeypatch.setattr(database, "unban_user", record("unban", lambda: s["unban"]))
    monkeypatch.setattr(database, "forgive_user", record("forgive", lambda: s["forgive"]))
    monkeypatch.setattr(database, "remove_user", record("remove", lambda: s["remove"]))
    monkeypatch.setattr(database, "list_banned", lambda limit=20: s["banned_rows"])
    monkeypatch.setattr(database, "user_overview", lambda target: s["overview"])
    monkeypatch.setattr(database, "count_orphan_auth_users", lambda: s["orphans"])
    monkeypatch.setattr(database, "last_scrape_age_minutes", lambda: s["scrape_age"])
    return s


# =============================================================================== who is an admin, small helpers

def test_is_admin_checks_the_configured_ids():
    context = make_context()
    assert botadmin.is_admin(make_update(ADMIN), context) and botadmin.is_admin(make_update(OTHER_ADMIN), context)
    assert not botadmin.is_admin(make_update(STRANGER), context)


def test_nobody_is_admin_when_no_ids_are_configured():
    assert not botadmin.is_admin(make_update(ADMIN), make_context(admin_ids=()))


@pytest.mark.parametrize("text, expected", [
    ("123456789", 123456789), (" 42 ", 42), ("9223372036854775807", 9223372036854775807),
    ("0", None), ("-5", None), ("12.5", None), ("abc", None), ("", None), (None, None),
    ("\u0663\u0664", None), ("1e5", None), ("9223372036854775808", None),
])
def test_parse_telegram_id(text, expected):
    assert botadmin.parse_telegram_id(text) == expected


def test_invite_link_shape():
    assert botadmin.invite_link("ScrollPingBot", "spring-27") == "https://t.me/ScrollPingBot?start=spring-27"


# =============================================================================== /admin is hidden and self-explaining

def test_admin_is_not_in_the_telegram_command_menu():
    assert "admin" not in {name for name, _ in bot.BOT_COMMANDS}
    assert all("admin" not in description.lower() for _, description in bot.BOT_COMMANDS)


def test_a_stranger_gets_exactly_the_unknown_command_answer():
    update, context = make_update(STRANGER), make_context(["status"])
    run(bot.cmd_admin(update, context))
    assert update.effective_message.replies == [bot.MESSAGES["unknown_command"]]


def test_a_stranger_cannot_use_any_subcommand(state):
    for sub in botadmin._COMMANDS:
        update, context = make_update(STRANGER), make_context([sub, "5"])
        run(bot.cmd_admin(update, context))
        assert update.effective_message.replies == [bot.MESSAGES["unknown_command"]], sub
    assert state["writes"] == [] and state["calls"] == []


def test_admin_alone_lists_the_commands_in_plain_words(state):
    replies, _ = admin()
    assert len(replies) == 1 and replies[0] == botadmin.ADMIN_HELP
    assert replies == admin("help")[0]


def test_the_help_mentions_every_subcommand_once_and_stays_in_one_message():
    for name in botadmin._COMMANDS:
        assert f"/admin {name}" in botadmin.ADMIN_HELP, name
    assert len(botadmin.ADMIN_HELP) < 4096


def test_the_help_is_valid_html_for_telegram():
    # < and > are escaped; the only tags are the bold heading
    cleaned = botadmin.ADMIN_HELP.replace("<b>", "").replace("</b>", "")
    assert "<" not in cleaned and ">" not in cleaned


def test_an_unknown_subcommand_points_back_to_the_list(state):
    replies, _ = admin("explode")
    assert replies == [botadmin.ADMIN_TEXT["unknown"]]


def test_subcommands_are_not_case_sensitive(state):
    replies, _ = admin("STATUS")
    assert replies[0].startswith("<b>Status</b>")


def test_the_admin_handler_is_routed_for_an_admin(monkeypatch):
    seen = {}

    async def spy(update, context, run_db):
        seen["called"] = True
    monkeypatch.setattr(botadmin, "handle_admin", spy)
    run(bot.cmd_admin(make_update(ADMIN), make_context(["status"])))
    assert seen == {"called": True}


# =============================================================================== status, pause, resume

def test_status_shows_counts_settings_and_backlog(state):
    replies, _ = admin("status", depth=4)
    text = replies[0]
    assert "Users: 12 (11 active, 1 paused), limit 100" in text
    assert "Registration: open (invite code not set)" in text
    assert "Sending alerts: on" in text and "Banned ids: 3" in text and "Bot backlog: 4 waiting" in text
    assert "Leftover sign-up accounts: 0" in text
    assert "Last scrape: 23 min ago" in text


def test_status_when_paused_and_invite_code_set(state):
    state["counts"] = dict(state["counts"], sending_paused=True, registration_mode="invite")
    state["invite_code"] = "sesame"
    text = admin("status")[0][0]
    assert "PAUSED" in text and "invite code set" in text and "sesame" not in text     # the code itself is never shown


def test_status_says_so_when_the_database_cannot_be_read(state):
    state["counts"] = None
    assert admin("status")[0] == [botadmin.ADMIN_TEXT["db_failed"]]


def test_pause_and_resume_write_the_switch(state):
    assert admin("pause")[0] == [botadmin.ADMIN_TEXT["paused"]]
    assert admin("resume")[0] == [botadmin.ADMIN_TEXT["resumed"]]
    assert state["writes"] == [("sending_paused", "true"), ("sending_paused", "false")]


def test_pause_tells_the_admin_about_the_one_day_limit():
    assert "more than a day" in botadmin.ADMIN_TEXT["paused"]


def test_pause_that_could_not_be_saved_says_nothing_changed(state):
    state["write_ok"] = False
    assert admin("pause")[0] == [botadmin.ADMIN_TEXT["db_failed"]]
    assert "Nothing was changed" in botadmin.ADMIN_TEXT["db_failed"]


# =============================================================================== mode, cap, invite

@pytest.mark.parametrize("mode", ["open", "invite", "closed", "OPEN", "Closed"])
def test_mode_accepts_the_three_modes(state, mode):
    state["invite_code"] = "sesame"
    replies, _ = admin("mode", mode)
    assert state["writes"] == [("registration_mode", mode.lower())]
    assert replies == [botadmin.ADMIN_TEXT["mode_set"].format(mode=mode.lower())]


@pytest.mark.parametrize("args", [[], ["opne"], ["everyone"], [""], ["open;drop"]])
def test_mode_rejects_anything_else_and_writes_nothing(state, args):
    replies, _ = admin("mode", *args)
    assert replies == [botadmin.ADMIN_TEXT["mode_usage"]] and state["writes"] == []


def test_invite_mode_without_a_code_warns_that_nobody_can_register(state):
    state["invite_code"] = ""
    text = admin("mode", "invite")[0][0]
    assert "No invite code is set yet" in text


def test_invite_mode_with_a_code_has_no_warning(state):
    state["invite_code"] = "sesame"
    assert "No invite code" not in admin("mode", "invite")[0][0]


@pytest.mark.parametrize("value, written", [("100", "100"), ("0", "0"), ("99999", "99999"), ("007", "7")])
def test_cap_accepts_whole_numbers_in_range(state, value, written):
    replies, _ = admin("cap", value)
    assert state["writes"] == [("max_users", written)]
    assert replies == [botadmin.ADMIN_TEXT["cap_set"].format(cap=int(value))]


@pytest.mark.parametrize("args", [[], ["abc"], ["-5"], ["12.5"], ["100000"], ["1e3"], ["\u0663"], [" "]])
def test_cap_rejects_anything_else_and_writes_nothing(state, args):
    replies, _ = admin("cap", *args)
    assert replies == [botadmin.ADMIN_TEXT["cap_usage"].format(limit=99999)] and state["writes"] == []


def test_invite_sets_a_code_and_shows_the_link(state):
    replies, _ = admin("invite", "spring-2027")
    assert state["writes"] == [("invite_code", "spring-2027")]
    assert "https://t.me/ScrollPingBot?start=spring-2027" in replies[0]


@pytest.mark.parametrize("value", ["abc", "x" * 65, "has%20space", "a.b", "ünï-code", "a&b", "a/b"])
def test_invite_rejects_a_code_a_deep_link_cannot_carry(state, value):
    replies, _ = admin("invite", value)
    assert replies == [botadmin.ADMIN_TEXT["invite_bad"]] and state["writes"] == []


def test_invite_off_clears_the_code(state):
    replies, _ = admin("invite", "OFF")
    assert state["writes"] == [("invite_code", "")] and replies == [botadmin.ADMIN_TEXT["invite_off"]]


def test_invite_alone_shows_the_current_link_or_says_none(state):
    state["invite_code"] = ""
    assert admin("invite")[0] == [botadmin.ADMIN_TEXT["invite_none"]]
    state["invite_code"] = "sesame"
    text = admin("invite")[0][0]
    assert "https://t.me/ScrollPingBot?start=sesame" in text and "Registration mode: open" in text
    assert state["writes"] == []


def test_invite_alone_when_the_database_fails(state):
    state["invite_code"] = None
    assert admin("invite")[0] == [botadmin.ADMIN_TEXT["db_failed"]]


# =============================================================================== ban, unban, banned, remove, forgive, user

def test_ban_needs_a_telegram_id(state):
    for args in ([], ["abc"], ["-4"], ["1.5"]):
        replies, _ = admin("ban", *args)
        assert replies == [botadmin.ADMIN_TEXT["need_id"].format(command="ban")]
    assert state["calls"] == []


def test_ban_refuses_to_ban_an_admin(state):
    replies, _ = admin("ban", str(OTHER_ADMIN))
    assert replies == [botadmin.ADMIN_TEXT["is_admin"]] and state["calls"] == []


def test_ban_removes_the_account_and_updates_the_cache(state):
    cache = botadmin.BannedCache()
    replies, _ = admin("ban", "555", "spam", "and", "abuse", banned=cache)
    assert state["calls"] == [("ban", (555, "spam and abuse"))]
    assert replies == [botadmin.ADMIN_TEXT["banned_ok"].format(id=555, removed="yes")]
    assert cache.contains(555)


def test_ban_without_a_reason_and_a_long_reason_is_cut(state):
    admin("ban", "555")
    admin("ban", "556", "x" * 500)
    assert state["calls"][0] == ("ban", (555, None))
    assert len(state["calls"][1][1][1]) == 200


def test_ban_of_an_id_with_no_account(state):
    state["ban_result"] = {"ok": True, "removed": False}
    replies, _ = admin("ban", "555")
    assert replies == [botadmin.ADMIN_TEXT["banned_ok"].format(id=555, removed="no account")]


def test_ban_where_the_account_could_not_be_deleted_says_how_to_finish(state):
    state["ban_result"] = {"ok": True, "removed": False}
    state["overview"] = {"registered": True, "status": "active", "follows": 3, "banned": True}
    replies, _ = admin("ban", "555")
    assert replies == [botadmin.ADMIN_TEXT["banned_partial"].format(id=555)]
    assert "/admin remove 555" in replies[0]


def test_ban_that_failed_changes_nothing_and_does_not_touch_the_cache(state):
    state["ban_result"] = {"ok": False, "removed": False}
    cache = botadmin.BannedCache()
    replies, _ = admin("ban", "555", banned=cache)
    assert replies == [botadmin.ADMIN_TEXT["banned_failed"]] and not cache.contains(555)


def test_unban_updates_the_cache(state):
    cache = botadmin.BannedCache()
    cache.add(555)
    replies, _ = admin("unban", "555", banned=cache)
    assert replies == [botadmin.ADMIN_TEXT["unbanned"].format(id=555)] and not cache.contains(555)


def test_unban_of_an_id_that_was_not_banned_and_of_a_failure(state):
    state["unban"] = False
    assert admin("unban", "555")[0] == [botadmin.ADMIN_TEXT["not_banned"].format(id=555)]
    state["unban"] = None
    assert admin("unban", "555")[0] == [botadmin.ADMIN_TEXT["db_failed"]]


def test_unban_needs_an_id(state):
    assert admin("unban")[0] == [botadmin.ADMIN_TEXT["need_id"].format(command="unban")]


def test_banned_lists_ids_with_reasons_and_escapes_them(state):
    state["banned_rows"] = [{"telegram_user_id": 5, "reason": "spam <b>"}, {"telegram_user_id": 6, "reason": None}]
    text = admin("banned")[0][0]
    assert "5 - spam &lt;b&gt;" in text and "\n6" in text and "<b>Banned ids</b>" in text
    assert "spam <b>" not in text


def test_banned_when_empty_or_unreadable(state):
    assert admin("banned")[0] == [botadmin.ADMIN_TEXT["banned_none"]]
    state["banned_rows"] = None
    assert admin("banned")[0] == [botadmin.ADMIN_TEXT["db_failed"]]


@pytest.mark.parametrize("outcome, key", [("removed", "removed"), ("not_found", "not_found"), ("error", "db_failed")])
def test_remove_outcomes(state, outcome, key):
    state["remove"] = outcome
    replies, _ = admin("remove", "555")
    assert replies == [botadmin.ADMIN_TEXT[key].format(id=555)]
    assert state["calls"] == [("remove", (555,))]


def test_remove_refuses_an_admin_and_needs_an_id(state):
    assert admin("remove", str(ADMIN))[0] == [botadmin.ADMIN_TEXT["is_admin"]]
    assert admin("remove")[0] == [botadmin.ADMIN_TEXT["need_id"].format(command="remove")]
    assert state["calls"] == []


def test_forgive_outcomes(state):
    assert admin("forgive", "555")[0] == [botadmin.ADMIN_TEXT["forgiven"].format(id=555)]
    state["forgive"] = False
    assert admin("forgive", "555")[0] == [botadmin.ADMIN_TEXT["not_waiting"].format(id=555)]
    state["forgive"] = None
    assert admin("forgive", "555")[0] == [botadmin.ADMIN_TEXT["db_failed"]]


def test_user_overview_texts(state):
    assert admin("user", "555")[0] == ["555: not registered"]
    state["overview"] = {"registered": True, "status": "paused", "follows": 4, "banned": False}
    assert admin("user", "555")[0] == ["555: registered, paused, follows 4 novel(s)"]
    state["overview"] = {"registered": False, "status": None, "follows": None, "banned": True}
    assert admin("user", "555")[0] == ["555: not registered, BANNED"]
    state["overview"] = None
    assert admin("user", "555")[0] == [botadmin.ADMIN_TEXT["db_failed"]]


def test_replies_never_contain_titles_or_names(state):
    state["overview"] = {"registered": True, "status": "active", "follows": 2, "banned": False}
    text = admin("user", "555")[0][0]
    assert "someone" not in text and "Some" not in text


# =============================================================================== the ban cache

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_the_ban_cache_is_stale_at_first_then_fresh_for_a_minute():
    clock = Clock()
    cache = botadmin.BannedCache(clock=clock)
    assert cache.is_stale() and not cache.contains(5)
    cache.apply({5, 6})
    assert not cache.is_stale() and cache.contains(5) and cache.contains(6) and len(cache) == 2
    clock.now += botadmin.BAN_CACHE_SECONDS - 1
    assert not cache.is_stale()
    clock.now += 2
    assert cache.is_stale()


def test_a_failed_refresh_keeps_the_old_list_and_retries_sooner():
    clock = Clock()
    cache = botadmin.BannedCache(clock=clock)
    cache.apply({5})
    clock.now += botadmin.BAN_CACHE_SECONDS + 1
    cache.apply(None)
    assert cache.contains(5) and not cache.is_stale()
    clock.now += botadmin.BAN_CACHE_RETRY_SECONDS + 1
    assert cache.is_stale()
    assert botadmin.BAN_CACHE_RETRY_SECONDS < botadmin.BAN_CACHE_SECONDS


def test_add_and_discard_take_effect_immediately():
    cache = botadmin.BannedCache()
    cache.add(7)
    assert cache.contains(7)
    cache.discard(7)
    cache.discard(7)
    assert not cache.contains(7)


# =============================================================================== rate_gate: bans and the global limiter

def gate(update, context):
    return run(bot.rate_gate(update, context))


def test_a_banned_user_is_dropped_silently_before_the_limiter(monkeypatch):
    cache = botadmin.BannedCache()
    cache.apply({STRANGER})
    limiter = TokenBucketLimiter()
    context = make_context(banned=cache, limiter=limiter)
    update = make_update(STRANGER)
    with pytest.raises(bot.ApplicationHandlerStop):
        gate(update, context)
    assert update.effective_message.replies == []
    assert limiter._state == {}                                 # no token was spent on a banned person


def test_an_unbanned_user_passes(monkeypatch):
    cache = botadmin.BannedCache()
    cache.apply({999})
    gate(make_update(STRANGER), make_context(banned=cache))


def test_a_stale_ban_list_is_refreshed_from_the_database(monkeypatch):
    monkeypatch.setattr(database, "fetch_banned_ids", lambda: {STRANGER})
    cache = botadmin.BannedCache()
    with pytest.raises(bot.ApplicationHandlerStop):
        gate(make_update(STRANGER), make_context(banned=cache))
    assert cache.contains(STRANGER) and not cache.is_stale()


def test_a_fresh_ban_list_is_not_read_again(monkeypatch):
    calls = []
    monkeypatch.setattr(database, "fetch_banned_ids", lambda: calls.append(1) or set())
    cache = botadmin.BannedCache()
    context = make_context(banned=cache)
    for _ in range(3):
        gate(make_update(STRANGER), context)
    assert calls == [1]


def test_a_failed_ban_list_read_lets_traffic_through_and_retries(monkeypatch):
    monkeypatch.setattr(database, "fetch_banned_ids", lambda: None)
    cache = botadmin.BannedCache()
    gate(make_update(STRANGER), make_context(banned=cache))
    assert not cache.is_stale()


def test_the_gate_still_works_without_the_new_bot_data_keys():
    gate(make_update(STRANGER), make_context())                   # an old-style context: no cache, no global limiter


def test_the_global_limiter_drops_silently_past_its_burst():
    global_limiter = TokenBucketLimiter(capacity=3, refill_per_second=0, warn_cooldown=0)
    passed = dropped = 0
    for sender in range(10):                                        # ten different senders, one update each
        update = make_update(1000 + sender)
        try:
            gate(update, make_context(global_limiter=global_limiter, admin_ids=(ADMIN,)))
            passed += 1
        except bot.ApplicationHandlerStop:
            dropped += 1
        assert update.effective_message.replies == []              # never a reply from the global limiter
    assert (passed, dropped) == (3, 7)


def test_admins_skip_the_global_limiter():
    global_limiter = TokenBucketLimiter(capacity=1, refill_per_second=0, warn_cooldown=0)
    global_limiter.check("global")                                  # burst used up
    gate(make_update(ADMIN, ), make_context(global_limiter=global_limiter, limiter=TokenBucketLimiter()))
    with pytest.raises(bot.ApplicationHandlerStop):
        gate(make_update(STRANGER), make_context(global_limiter=global_limiter))


def test_the_per_user_limiter_still_warns_and_does_not_spend_global_tokens():
    limiter = TokenBucketLimiter(capacity=1, refill_per_second=0, warn_cooldown=0)
    global_limiter = TokenBucketLimiter(capacity=2, refill_per_second=0, warn_cooldown=0)
    context = make_context(limiter=limiter, global_limiter=global_limiter)
    gate(make_update(STRANGER), context)                            # uses the one per-user token and one global token
    second = make_update(STRANGER)
    with pytest.raises(bot.ApplicationHandlerStop):
        gate(second, context)                                       # per-user bucket empty: a normal "slow down" warning
    assert second.effective_message.replies == [bot.MESSAGES["slow_down"]]
    assert global_limiter.check("global") == "allow"                # the flooder's dropped update cost no global token


def test_the_global_limits_are_what_the_design_says():
    assert botadmin.GLOBAL_BURST == 20 and botadmin.GLOBAL_REFILL_PER_SECOND == 5.0


def test_non_private_chats_are_still_dropped_first():
    with pytest.raises(bot.ApplicationHandlerStop):
        gate(make_update(STRANGER, chat_type="group"), make_context())


# =============================================================================== backlog alarm

def test_backlog_alarm_due_logic():
    n = botadmin.BACKLOG_ALARM_DEPTH
    cooldown = botadmin.BACKLOG_ALARM_COOLDOWN_SECONDS
    assert not botadmin.backlog_alarm_due(n - 1, None, 0)
    assert botadmin.backlog_alarm_due(n, None, 0)
    assert not botadmin.backlog_alarm_due(n + 100, 0, cooldown - 1)
    assert botadmin.backlog_alarm_due(n + 100, 0, cooldown)


def application_with(depth, admin_ids=(ADMIN, OTHER_ADMIN), fail_for=()):
    return SimpleNamespace(bot_data={"admin_ids": frozenset(admin_ids)}, update_queue=FakeQueue(depth),
                           bot=FakeBot(fail_for))


def test_a_deep_queue_alerts_every_admin_once_per_cooldown():
    application = application_with(80)
    state, clock = {}, Clock()
    assert run(botadmin.backlog_check_once(application, state, clock)) is True
    assert sorted(chat for chat, _ in application.bot.sent) == [ADMIN, OTHER_ADMIN]
    assert "80 updates are waiting" in application.bot.sent[0][1]
    assert run(botadmin.backlog_check_once(application, state, clock)) is False        # within the cooldown
    clock.now += botadmin.BACKLOG_ALARM_COOLDOWN_SECONDS
    assert run(botadmin.backlog_check_once(application, state, clock)) is True
    assert len(application.bot.sent) == 4


def test_a_shallow_queue_sends_nothing():
    application = application_with(botadmin.BACKLOG_ALARM_DEPTH - 1)
    assert run(botadmin.backlog_check_once(application, {}, Clock())) is False
    assert application.bot.sent == []


def test_no_admins_means_no_alarm():
    application = application_with(500, admin_ids=())
    assert run(botadmin.backlog_check_once(application, {}, Clock())) is False


def test_one_admin_who_cannot_be_reached_does_not_stop_the_others():
    application = application_with(80, fail_for=(ADMIN,))
    assert run(botadmin.backlog_check_once(application, {}, Clock())) is True
    assert [chat for chat, _ in application.bot.sent] == [OTHER_ADMIN]


def test_the_watch_loop_checks_on_a_timer_and_survives_a_failing_check(monkeypatch):
    application = application_with(80)
    sleeps, checks = [], []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 3:
            raise asyncio.CancelledError

    async def flaky_check(app, state, clock):
        checks.append(1)
        if len(checks) == 1:
            raise RuntimeError("boom")
        return False
    monkeypatch.setattr(botadmin, "backlog_check_once", flaky_check)
    with pytest.raises(asyncio.CancelledError):
        run(botadmin.backlog_watch(application, sleep=fake_sleep, clock=Clock()))
    assert sleeps == [botadmin.BACKLOG_CHECK_SECONDS] * 4 and len(checks) == 3


def test_the_backlog_message_has_no_user_data():
    assert botadmin.backlog_message(60) == ("\u26A0\uFE0F ScrollPing bot backlog: 60 updates are waiting. "
                                            "The bot is falling behind. /admin status shows the live number.")


def test_post_init_starts_the_watcher_and_post_shutdown_stops_it(monkeypatch):
    async def scenario():
        application = SimpleNamespace(bot=SimpleNamespace(set_my_commands=_noop, set_my_description=_noop,
                                                          set_my_short_description=_noop),
                                      bot_data={"admin_ids": frozenset()}, update_queue=FakeQueue(0))
        await bot.post_init(application)
        task = application.bot_data.get("backlog_task")
        assert task is not None and not task.done()
        await bot.post_shutdown(application)
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
    run(scenario())


async def _noop(*args, **kwargs):
    return None


def test_application_wires_bans_global_limiter_and_admin_ids_from_the_environment(monkeypatch):
    monkeypatch.setenv("ADMIN_TELEGRAM_USER_IDS", "11, 22")
    application = bot.build_application("123:ABC", RULES)
    data = application.bot_data
    assert data["admin_ids"] == frozenset({11, 22})
    assert isinstance(data["banned"], botadmin.BannedCache)
    assert isinstance(data["global_limiter"], TokenBucketLimiter)
    assert data["global_limiter"].capacity == botadmin.GLOBAL_BURST


def test_no_admin_ids_in_the_environment_means_no_admins(monkeypatch):
    monkeypatch.delenv("ADMIN_TELEGRAM_USER_IDS", raising=False)
    assert bot.build_application("123:ABC", RULES).bot_data["admin_ids"] == frozenset()


# =============================================================================== /start: registration messages

class RegisterSpy:
    def __init__(self, monkeypatch, status, user=None):
        self.calls = []
        monkeypatch.setattr(bot.database, "register_user", self._register)
        self.result = Registration(status, user)

    def _register(self, telegram_id, username, code=None):
        self.calls.append((telegram_id, username, code))
        return self.result


def start(update_args=(), user_id=7):
    update, context = make_update(user_id), make_context(list(update_args))
    run(bot.cmd_start(update, context))
    return update.effective_message.replies


@pytest.mark.parametrize("status, key", [
    ("closed", "reg_closed"), ("banned", "reg_closed"), ("full", "reg_full"),
    ("invite_required", "reg_invite"), ("cooldown", "reg_cooldown"), ("error", "reg_error"),
])
def test_start_tells_a_refused_person_why_without_revealing_a_ban(monkeypatch, status, key):
    RegisterSpy(monkeypatch, status)
    assert start() == [bot.MESSAGES[key]]


def test_a_banned_person_gets_the_same_text_as_a_closed_site():
    assert bot.REGISTRATION_REFUSAL_TEXT["banned"] == bot.REGISTRATION_REFUSAL_TEXT["closed"]


def test_every_refusal_has_a_message():
    for status in database.REGISTRATION_REFUSALS:
        assert bot.REGISTRATION_REFUSAL_TEXT[status] in bot.MESSAGES, status


def test_start_passes_the_invite_code_from_the_link(monkeypatch):
    spy = RegisterSpy(monkeypatch, "created", {"id": "u1", "status": "active"})
    start(["spring-2027"])
    assert len(spy.calls) == 1 and spy.calls[0][0] == 7 and spy.calls[0][2] == "spring-2027"


def test_start_without_a_code_passes_none_and_cuts_a_long_one(monkeypatch):
    spy = RegisterSpy(monkeypatch, "created", {"id": "u1", "status": "active"})
    start()
    start(["x" * 500])
    assert spy.calls[0][2] is None and len(spy.calls[1][2]) == 64


def test_a_new_person_gets_the_welcome(monkeypatch):
    RegisterSpy(monkeypatch, "created", {"id": "u1", "status": "active"})
    assert "ScrollPing" in start()[0]


def test_an_existing_person_never_sees_a_registration_refusal(monkeypatch):
    RegisterSpy(monkeypatch, "exists", {"id": "u1", "status": "active"})
    monkeypatch.setattr(bot.database, "list_subscriptions", lambda user_id: [1, 2, 3])
    text = start()[0]
    assert "3 novels" in text and text not in bot.MESSAGES.values()


def test_a_paused_person_who_sends_start_is_resumed(monkeypatch):
    RegisterSpy(monkeypatch, "exists", {"id": "u1", "status": "paused"})
    changes = []
    monkeypatch.setattr(bot.database, "set_user_status", lambda user_id, status: changes.append((user_id, status)))
    assert start() == [bot.MESSAGES["resumed"]]
    assert changes == [("u1", "active")]
