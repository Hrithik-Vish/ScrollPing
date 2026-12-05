"""SA-003, database side and scraper side.

The rules themselves live in the database (migration 005, tested in docs/migrations/005_registration_controls_tests.sql).
These tests cover the thin Python layer around them: how register_user asks and reacts, the tri-state sending switch,
the admin helper functions, the dispatch pause, and the extra digest lines. A scripted fake client stands in for Supabase.
"""

import datetime as dt
from pathlib import Path

import pytest

import main
from src import admin, database

pytestmark = pytest.mark.live_admin_state          # these tests use the real sending_paused_state / get_user_counts

ROOT = Path(__file__).resolve().parent.parent


class Result:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count


class Call:
    def __init__(self, name, params=None):
        self.name, self.params, self.ops = name, params, []

    def op(self, op_name):
        return [a for n, a, k in self.ops if n == op_name]


class FakeQuery:
    def __init__(self, client, name, params=None):
        self.client, self.call = client, Call(name, params)

    def __getattr__(self, op_name):
        def method(*args, **kwargs):
            self.call.ops.append((op_name, args, kwargs))
            return self
        return method

    def execute(self):
        self.client.calls.append(self.call)
        assert self.client.responses, f"unexpected extra database call: {self.call.name}"
        response = self.client.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, Result) else Result(response)


class FakeSupabase:
    def __init__(self, responses=()):
        self.responses, self.calls = list(responses), []

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params=None):
        return FakeQuery(self, "rpc:" + name, params)


class Boom(Exception):
    pass


class ApiError(Exception):
    """Looks like a PostgREST error: the database's own message is in .message."""
    def __init__(self, message):
        super().__init__(message)
        self.message = message


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)

    def install(*responses):
        client = FakeSupabase(responses)
        monkeypatch.setattr(database, "supabase", client)
        return client
    return install


# =============================================================================== registration_check

@pytest.mark.parametrize("answer", ["allowed", "banned", "cooldown", "closed", "invite_required", "full"])
def test_registration_check_passes_every_known_answer_through(db, answer):
    client = db(answer)
    assert database.registration_check(555, "code-1") == answer
    assert client.calls[0].name == "rpc:registration_check"
    assert client.calls[0].params == {"p_telegram_user_id": 555, "p_code": "code-1"}


def test_registration_check_sends_a_null_code_when_there_is_none(db):
    client = db("allowed")
    database.registration_check(555)
    assert client.calls[0].params["p_code"] is None


@pytest.mark.parametrize("bad", [None, "", "maybe", 5, ["allowed"]])
def test_an_unexpected_answer_is_none_never_allowed(db, bad):
    db(bad)
    assert database.registration_check(555) is None


def test_a_failed_check_is_none(db):
    db(Boom("down"))
    assert database.registration_check(555) is None


# =============================================================================== register_user

@pytest.fixture
def users(monkeypatch):
    state = {"existing": None, "created": [], "answer": "allowed", "create_error": None, "checks": []}

    def get_user(telegram_id):
        return state["existing"]

    def create_user(telegram_id, username):
        if state["create_error"]:
            raise state["create_error"]
        state["created"].append((telegram_id, username))
        return {"id": "u-new", "username": username, "telegram_user_id": telegram_id, "status": "active"}

    def registration_check(telegram_id, code=None):
        state["checks"].append((telegram_id, code))
        return state["answer"]

    monkeypatch.setattr(database, "get_user", get_user)
    monkeypatch.setattr(database, "create_user", create_user)
    monkeypatch.setattr(database, "registration_check", registration_check)
    return state


def test_an_existing_user_is_returned_without_any_check(users):
    users["existing"] = {"id": "u1", "status": "active"}
    result = database.register_user(7, "h")
    assert result.status == "exists" and result.user["id"] == "u1"
    assert users["checks"] == [] and users["created"] == []


def test_a_new_allowed_user_is_created_after_the_check(users):
    result = database.register_user(7, "h", "invite-1")
    assert result.status == "created" and result.user["telegram_user_id"] == 7
    assert users["checks"] == [(7, "invite-1")] and users["created"] == [(7, "h")]


@pytest.mark.parametrize("answer", ["banned", "cooldown", "closed", "invite_required", "full"])
def test_a_refused_person_costs_nothing_no_auth_user_is_created(users, answer):
    users["answer"] = answer
    result = database.register_user(7, "h")
    assert result.status == answer and result.user is None
    assert users["created"] == []


def test_a_check_that_could_not_be_read_registers_nobody(users):
    users["answer"] = None
    result = database.register_user(7, "h")
    assert result.status == "error" and users["created"] == []


@pytest.mark.parametrize("message, status", [
    ("registration_full", "full"), ("registration_banned", "banned"),
    ("registration_cooldown", "cooldown"), ("registration_closed", "closed"),
])
def test_the_trigger_catches_a_race_that_got_past_the_check(users, message, status):
    users["create_error"] = ApiError(message)
    result = database.register_user(7, "h")
    assert result.status == status and result.user is None


def test_any_other_creation_error_still_raises(users):
    users["create_error"] = ApiError("connection reset")
    with pytest.raises(ApiError):
        database.register_user(7, "h")


def test_the_trigger_message_is_matched_after_trimming(users):
    users["create_error"] = ApiError("  registration_full ")
    assert database.register_user(7, "h").status == "full"


# =============================================================================== the sending switch

@pytest.mark.parametrize("stored, expected", [
    (None, False), ("false", False), ("FALSE", False), (" false ", False),
    ("true", True), ("TRUE", True), ("maybe", True), ("", True), ("0", True), ("off", True),
])
def test_sending_paused_state_pauses_on_anything_except_false(monkeypatch, stored, expected):
    monkeypatch.setattr(database, "get_app_state", lambda key: stored)
    assert database.sending_paused_state() is expected


def test_sending_paused_state_is_none_when_it_cannot_be_read(monkeypatch):
    def broken(key):
        raise Boom("down")
    monkeypatch.setattr(database, "get_app_state", broken)
    assert database.sending_paused_state() is None


def test_the_switch_key_is_the_one_the_migration_seeds():
    assert database.SENDING_PAUSED_KEY == "sending_paused"
    assert "('sending_paused'" in (ROOT / "docs/migrations/005_registration_controls.sql").read_text(encoding="utf-8")


# =============================================================================== counts, bans, admin helpers

def test_get_user_counts_returns_the_row(db):
    row = {"total_users": 3, "active_users": 2, "paused_users": 1, "banned_ids": 0, "max_users": 100,
           "registration_mode": "open", "sending_paused": False}
    client = db([row])
    assert database.get_user_counts() == row
    assert client.calls[0].name == "rpc:user_counts"


def test_get_user_counts_is_none_on_failure_or_empty(db):
    db(Boom("x"))
    assert database.get_user_counts() is None
    db([])
    assert database.get_user_counts() is None


def test_fetch_banned_ids_is_a_set_of_ints_and_pages_on_the_id_itself(db, monkeypatch):
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    client = db([{"telegram_user_id": 5}, {"telegram_user_id": 9}], [{"telegram_user_id": 12}])
    assert database.fetch_banned_ids() == {5, 9, 12}
    assert client.calls[0].op("order")[0] == ("telegram_user_id",)
    assert client.calls[1].op("gt")[0] == ("telegram_user_id", 9)


def test_fetch_banned_ids_is_none_when_a_page_fails(db):
    db(Boom("x"), Boom("x"))
    assert database.fetch_banned_ids() is None


def test_list_banned_is_newest_first_and_limited(db):
    client = db([{"telegram_user_id": 5, "reason": "spam", "banned_at": "2026-12-02T00:00:00Z"}])
    assert database.list_banned(20)[0]["telegram_user_id"] == 5
    assert client.calls[0].op("order")[0] == ("banned_at",) and client.calls[0].op("limit")[0] == (20,)


def test_list_banned_is_none_on_failure(db):
    db(Boom("x"))
    assert database.list_banned() is None


@pytest.fixture
def deleted(monkeypatch):
    calls = []
    monkeypatch.setattr(database, "delete_user_account", lambda user_id: calls.append(user_id) or True)
    return calls


def test_ban_user_with_an_account_bans_then_deletes_it(db, deleted):
    client = db("user-uuid-1")
    assert database.ban_user(555, "spam") == {"ok": True, "removed": True}
    assert client.calls[0].params == {"p_telegram_user_id": 555, "p_reason": "spam"}
    assert deleted == ["user-uuid-1"]


def test_ban_user_without_an_account_only_bans(db, deleted):
    db(None)
    assert database.ban_user(555) == {"ok": True, "removed": False}
    assert deleted == []


def test_ban_user_reports_a_failed_ban_and_deletes_nothing(db, deleted):
    db(Boom("down"))
    assert database.ban_user(555) == {"ok": False, "removed": False}
    assert deleted == []


def test_ban_user_keeps_the_ban_when_the_account_cannot_be_deleted(db, monkeypatch):
    db("user-uuid-1")

    def broken(user_id):
        raise Boom("auth down")
    monkeypatch.setattr(database, "delete_user_account", broken)
    assert database.ban_user(555) == {"ok": True, "removed": False}


@pytest.mark.parametrize("function, rpc", [(database.unban_user, "unban_telegram_user"),
                                           (database.forgive_user, "forgive_deletion")])
def test_unban_and_forgive_are_true_false_or_none(db, function, rpc):
    client = db(True)
    assert function(555) is True and client.calls[0].name == "rpc:" + rpc
    db(False)
    assert function(555) is False
    db(Boom("x"))
    assert function(555) is None


def test_remove_user_deletes_by_telegram_id(monkeypatch, deleted):
    monkeypatch.setattr(database, "get_user", lambda telegram_id: {"id": "u-9"})
    assert database.remove_user(555) == "removed" and deleted == ["u-9"]


def test_remove_user_not_found_and_error(monkeypatch, deleted):
    monkeypatch.setattr(database, "get_user", lambda telegram_id: None)
    assert database.remove_user(555) == "not_found" and deleted == []

    def broken(telegram_id):
        raise Boom("x")
    monkeypatch.setattr(database, "get_user", broken)
    assert database.remove_user(555) == "error"


def test_user_overview_for_a_registered_banned_user(db, monkeypatch):
    monkeypatch.setattr(database, "get_user", lambda telegram_id: {"id": "u-9", "status": "paused"})
    db([{"telegram_user_id": 555}], Result([{"id": "s1"}], count=7))
    assert database.user_overview(555) == {"registered": True, "status": "paused", "follows": 7, "banned": True}


def test_user_overview_for_an_unknown_id(db, monkeypatch):
    monkeypatch.setattr(database, "get_user", lambda telegram_id: None)
    db([])
    assert database.user_overview(555) == {"registered": False, "status": None, "follows": None, "banned": False}


def test_user_overview_counts_rows_when_the_api_gives_no_count(db, monkeypatch):
    monkeypatch.setattr(database, "get_user", lambda telegram_id: {"id": "u-9", "status": "active"})
    db([], Result([{"id": "s1"}]))
    assert database.user_overview(555)["follows"] == 1


def test_user_overview_is_none_on_failure(db, monkeypatch):
    monkeypatch.setattr(database, "get_user", lambda telegram_id: {"id": "u-9", "status": "active"})
    db(Boom("x"))
    assert database.user_overview(555) is None


def test_the_invite_code_pattern_matches_what_a_deep_link_can_carry():
    good = ["abcd", "spring-2027", "A_b-9", "x" * 64]
    bad = ["abc", "x" * 65, "has space", "a/b", "ünï-code", "a.b", "", "a&b=c"]
    assert all(database.INVITE_CODE_PATTERN.match(c) for c in good)
    assert not any(database.INVITE_CODE_PATTERN.match(c) for c in bad)


def test_read_admin_settings_and_invite_code(monkeypatch):
    monkeypatch.setattr(database, "get_app_state", lambda key: " sesame ")
    assert database.read_admin_settings() == {"invite_code_set": True}
    assert database.get_invite_code() == "sesame"
    monkeypatch.setattr(database, "get_app_state", lambda key: "")
    assert database.read_admin_settings() == {"invite_code_set": False} and database.get_invite_code() == ""

    def broken(key):
        raise Boom("x")
    monkeypatch.setattr(database, "get_app_state", broken)
    assert database.read_admin_settings() is None and database.get_invite_code() is None


# =============================================================================== dispatch pause (scraper side)

class DispatchSpy:
    def __init__(self, monkeypatch):
        self.claims = 0
        monkeypatch.setattr(main.database, "claim_due", self._claim)

    def _claim(self, limit):
        self.claims += 1
        return []


def test_a_paused_switch_stops_the_dispatch_before_anything_is_claimed(monkeypatch, capsys):
    spy = DispatchSpy(monkeypatch)
    monkeypatch.setattr(main.database, "sending_paused_state", lambda: True)
    total = main.dispatch_queue(delivery=object())
    assert spy.claims == 0 and set(total.values()) == {0}
    assert "paused by the admin switch" in capsys.readouterr().out


def test_an_unreadable_switch_also_sends_nothing(monkeypatch, capsys):
    spy = DispatchSpy(monkeypatch)
    monkeypatch.setattr(main.database, "sending_paused_state", lambda: None)
    main.dispatch_queue(delivery=object())
    assert spy.claims == 0
    assert "could not read the pause switch" in capsys.readouterr().out


def test_with_sending_on_the_dispatch_claims_as_before(monkeypatch):
    spy = DispatchSpy(monkeypatch)
    monkeypatch.setattr(main.database, "sending_paused_state", lambda: False)
    main.dispatch_queue(delivery=object())
    assert spy.claims == 1


# =============================================================================== digest

NOW = dt.datetime(2026, 12, 2, 18, 5, tzinfo=dt.timezone.utc)
COUNTS = {"total_users": 12, "active_users": 11, "paused_users": 1, "banned_ids": 3, "max_users": 100,
          "registration_mode": "invite", "sending_paused": False}


def test_the_digest_is_unchanged_without_user_counts():
    assert admin.build_digest([], None, NOW) == admin.build_digest([], None, NOW, None, user_counts=None)
    assert "Users:" not in admin.build_digest([], None, NOW)


def test_the_digest_shows_a_users_line_with_counts_only():
    text = admin.build_digest([], None, NOW, None, user_counts=COUNTS)
    assert "Users: 12 (11 active, 1 paused)" in text
    assert "limit 100" in text and "registration invite" in text and "banned ids 3" in text
    assert "PAUSED" not in text


def test_a_paused_switch_is_the_first_thing_in_the_digest():
    text = admin.build_digest([], None, NOW, None, user_counts=dict(COUNTS, sending_paused=True))
    lines = text.splitlines()
    assert "daily digest" in lines[0] and "Sending is PAUSED" in lines[2]
    assert "/admin resume" in lines[2]


def test_the_digest_escapes_what_it_prints():
    text = admin.build_digest([], None, NOW, None, user_counts=dict(COUNTS, registration_mode="<b>"))
    assert "&lt;b&gt;" in text and "registration <b>" not in text


def test_run_admin_tasks_passes_the_counts_to_the_digest(monkeypatch):
    seen = {}
    monkeypatch.setenv("ADMIN_TELEGRAM_USER_IDS", "1")
    monkeypatch.setattr(main.database, "fetch_site_alerts", lambda: [])
    monkeypatch.setattr(main.database, "get_app_state", lambda key: None)
    monkeypatch.setattr(main.database, "fetch_site_health_rows", lambda: [])
    monkeypatch.setattr(main.database, "queue_stats", lambda: None)
    monkeypatch.setattr(main.database, "get_user_counts", lambda: COUNTS)
    monkeypatch.setattr(main.database, "novel_counts_by_site", lambda: None)
    monkeypatch.setattr(main.database, "set_app_state", lambda key, value: True)

    def fake_send(ids, text):
        seen["text"] = text
        return {"delivered": 1}
    monkeypatch.setattr(main.telegramMessenger, "send_admin", fake_send)
    main.run_admin_tasks({}, NOW)
    assert "Users: 12" in seen["text"]


# =============================================================================== deployment files

def test_render_yaml_gives_the_bot_the_admin_ids_variable():
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "key: ADMIN_TELEGRAM_USER_IDS" in text


def test_the_grant_test_and_rollback_cover_the_new_objects():
    migration = (ROOT / "docs/migrations/005_registration_controls.sql").read_text(encoding="utf-8")
    rollback = (ROOT / "docs/migrations/005_registration_controls_rollback.sql").read_text(encoding="utf-8")
    for name in ("banned_telegram_ids", "recent_deletions", "registration_check", "ban_telegram_user",
                 "unban_telegram_user", "forgive_deletion", "user_counts", "_state_text",
                 "enforce_registration_rules", "record_account_deletion", "purge-recent-deletions"):
        assert name in migration and name in rollback, name
