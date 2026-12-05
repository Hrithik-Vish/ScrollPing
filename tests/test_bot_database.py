"""Bot-side database.py functions, run against a scripted fake Supabase client.

FakeSupabase.responses is a queue: each .execute() pops the next entry (rows, or an Exception
to raise). Every call chain is logged, so tests can check exactly what was sent.
"""

from types import SimpleNamespace

import pytest
from postgrest.exceptions import APIError

from src import database


class Result:
    def __init__(self, data):
        self.data = data


class FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.ops = []

    def __getattr__(self, name):                 # select / insert / update / delete / eq / in_ ...
        def method(*args, **kwargs):
            self.ops.append((name, args, kwargs))
            return self
        return method

    def execute(self):
        self.client.log.append((self.table, self.ops))
        response = self.client.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return Result(response)

    def op(self, name):
        return [(args, kwargs) for n, args, kwargs in self.ops if n == name]


class FakeRpc:
    """client.rpc(name, params).execute(). params is required, exactly as in the installed library."""

    def __init__(self, client, name, params):
        self.client = client
        self.name = name
        self.params = params

    def execute(self):
        self.client.log.append(("rpc:" + self.name, self.params))
        response = self.client.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return Result(response)


class FakeAdmin:
    def __init__(self, client):
        self.client = client

    def create_user(self, attributes):
        self.client.auth_calls.append(("create_user", attributes))
        if self.client.create_error:
            raise self.client.create_error
        return SimpleNamespace(user=SimpleNamespace(id="auth-1"))

    def delete_user(self, user_id):
        self.client.auth_calls.append(("delete_user", user_id))
        if self.client.delete_error:
            raise self.client.delete_error


class FakeSupabase:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.log = []
        self.auth_calls = []
        self.create_error = None
        self.delete_error = None
        self.auth = SimpleNamespace(admin=FakeAdmin(self))

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params):
        return FakeRpc(self, name, params)


class UniqueViolation(Exception):
    code = "23505"


@pytest.fixture
def fake(monkeypatch):
    def install(*responses):
        client = FakeSupabase(responses)
        monkeypatch.setattr(database, "supabase", client)
        return client
    return install


def sent(client, index):
    """(table, ops) of the index-th database call."""
    return client.log[index]


def ops_of(client, index, name):
    table, ops = client.log[index]
    return [(a, k) for n, a, k in ops if n == name]


# ------------------------------------------------------------------ get_user / create_user

def test_get_user_returns_row_or_none(fake):
    fake([{"id": "u1", "username": "h", "telegram_user_id": 5, "status": "active"}], [])
    assert database.get_user(5)["id"] == "u1"
    assert database.get_user(6) is None


def test_get_user_lets_database_errors_propagate(fake):
    fake(RuntimeError("db down"))
    with pytest.raises(RuntimeError):
        database.get_user(5)


def test_create_user_makes_auth_user_with_placeholder_email_then_users_row(fake):
    client = fake([{"id": "auth-1", "username": "hrithik", "telegram_user_id": 42, "status": "active"}])

    row = database.create_user(42, "hrithik")

    assert client.auth_calls == [("create_user", {"email": "tg42@scrollping.invalid", "email_confirm": True})]
    table, ops = sent(client, 0)
    assert table == "users"
    assert ops_of(client, 0, "insert")[0][0][0] == {"id": "auth-1", "username": "hrithik", "telegram_user_id": 42}
    assert row["id"] == "auth-1"


def test_create_user_deletes_the_auth_user_if_the_users_insert_fails(fake):
    client = fake(RuntimeError("insert failed"))

    with pytest.raises(RuntimeError):
        database.create_user(42, "h")

    assert ("delete_user", "auth-1") in client.auth_calls


def test_create_user_returns_existing_row_on_a_unique_violation(fake):
    existing = {"id": "u-old", "username": "h", "telegram_user_id": 42, "status": "active"}
    client = fake(UniqueViolation("duplicate key"), [existing])

    assert database.create_user(42, "h") == existing
    assert ("delete_user", "auth-1") in client.auth_calls


def test_create_user_still_raises_if_cleanup_also_fails(fake, monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)       # the cleanup is retried 3 times (SA-015)
    client = fake(RuntimeError("insert failed"))
    client.delete_error = RuntimeError("cleanup failed")

    with pytest.raises(RuntimeError, match="insert failed"):
        database.create_user(42, "h")


def test_create_user_propagates_auth_failure_without_touching_users(fake):
    client = fake()
    client.create_error = RuntimeError("auth down")

    with pytest.raises(RuntimeError):
        database.create_user(42, "h")
    assert client.log == []


# ------------------------------------------------------------------ status / delete

@pytest.mark.parametrize("status", ["active", "paused"])
def test_set_user_status_updates_only_that_user(fake, status):
    client = fake([{"id": "u1"}])
    assert database.set_user_status("u1", status) is True
    assert ops_of(client, 0, "update")[0][0][0] == {"status": status}
    assert ops_of(client, 0, "eq")[0][0] == ("id", "u1")


def test_set_user_status_rejects_unknown_values_without_a_query(fake):
    client = fake()
    with pytest.raises(ValueError):
        database.set_user_status("u1", "banned")
    assert client.log == []


def test_set_user_status_false_when_no_row_matched(fake):
    fake([])
    assert database.set_user_status("missing", "paused") is False


def test_delete_user_account_deletes_the_auth_user(fake):
    client = fake()
    assert database.delete_user_account("u1") is True
    assert client.auth_calls == [("delete_user", "u1")]


# ------------------------------------------------------------------ websites

def test_get_or_create_website_returns_existing_id(fake):
    client = fake([{"id": "w1"}])
    assert database.get_or_create_website("https://hivetoons.org/") == "w1"
    assert len(client.log) == 1


def test_get_or_create_website_recreates_a_missing_row(fake):
    client = fake([], [{"id": "w9"}])
    assert database.get_or_create_website("https://hivetoons.org/") == "w9"
    assert ops_of(client, 1, "insert")[0][0][0] == {"web_domain_name": "https://hivetoons.org/"}


def test_get_or_create_website_survives_a_race(fake):
    fake([], UniqueViolation("duplicate key"), [{"id": "w2"}])
    assert database.get_or_create_website("https://hivetoons.org/") == "w2"


# ------------------------------------------------------------------ subscribe_user_to_novel

def database_error(message, code="P0001"):
    """An error the way the installed client raises it for a RAISE EXCEPTION in the database."""
    return APIError({"message": message, "code": code, "hint": None, "details": None})


def test_subscribe_is_one_database_function_call_after_resolving_the_website(fake):
    client = fake([{"id": "w1"}], "added")

    assert database.subscribe_user_to_novel("u1", "https://hivetoons.org/", "some-novel") == "added"

    assert [name for name, _ in client.log] == ["websites", "rpc:subscribe_to_novel"]
    assert client.log[1][1] == {"p_user_id": "u1", "p_web_id": "w1", "p_slug": "some-novel"}


def test_subscribe_creates_the_website_row_when_it_is_missing(fake):
    client = fake([], [{"id": "w2"}], "added")           # no website, insert, then the follow call

    assert database.subscribe_user_to_novel("u1", "k", "some-novel") == "added"
    assert client.log[-1][1]["p_web_id"] == "w2"


@pytest.mark.parametrize("code", ["added", "already_subscribed", "limit_reached", "unseen_limit_reached"])
def test_subscribe_returns_each_of_the_four_codes(fake, code):
    fake([{"id": "w1"}], code)
    assert database.subscribe_user_to_novel("u1", "k", "x") == code


def test_subscribe_no_longer_takes_a_limit_argument(fake):
    fake([{"id": "w1"}], "added")
    with pytest.raises(TypeError):
        database.subscribe_user_to_novel("u1", "k", "x", 20)


@pytest.mark.parametrize("error, expected", [
    (database_error("subscription_limit_reached"), "limit_reached"),
    (database_error("unseen_limit_reached"), "unseen_limit_reached"),
    (Exception("subscription_limit_reached"), "limit_reached"),       # a plain exception with the exact text
    (Exception("  unseen_limit_reached "), "unseen_limit_reached"),
])
def test_subscribe_maps_the_triggers_refusal_to_the_same_codes(fake, error, expected):
    fake([{"id": "w1"}], error)
    assert database.subscribe_user_to_novel("u1", "k", "x") == expected


@pytest.mark.parametrize("error", [
    database_error("invalid_slug"),
    database_error("subscription_limit_reached_somehow_else"),          # exact text only, no look-alikes
    database_error("permission denied for function subscribe_to_novel", code="42501"),
    RuntimeError("db down"),
    Exception("the words subscription_limit_reached appear inside a longer message"),
])
def test_subscribe_raises_every_other_database_error(fake, error):
    fake([{"id": "w1"}], error)
    with pytest.raises(type(error)):
        database.subscribe_user_to_novel("u1", "k", "x")


@pytest.mark.parametrize("answer", ["weird", "", None, ["added"], {"result": "added"}, 1])
def test_subscribe_raises_on_an_answer_that_is_not_one_of_the_four_codes(fake, answer):
    fake([{"id": "w1"}], answer)
    with pytest.raises(RuntimeError):
        database.subscribe_user_to_novel("u1", "k", "x")


def test_subscribe_does_not_swallow_a_failure_to_find_the_website(fake):
    client = fake(RuntimeError("db down"))
    with pytest.raises(RuntimeError):
        database.subscribe_user_to_novel("u1", "k", "x")
    assert client.log[0][0] == "websites"                # the follow call was never made


# ------------------------------------------------------------------ get_subscription_limits

def test_limits_are_read_from_the_database_function(fake):
    client = fake([{"total_cap": 30, "unseen_cap": 4}])
    assert database.get_subscription_limits("u1") == (30, 4)
    assert client.log == [("rpc:get_subscription_limits", {"p_user_id": "u1"})]


def test_limits_accept_a_single_object_answer_and_numeric_strings(fake):
    fake({"total_cap": "1000", "unseen_cap": 1000})
    assert database.get_subscription_limits("u1") == (1000, 1000)


def test_a_limit_of_zero_is_a_real_limit_not_a_failure(fake):
    fake([{"total_cap": 0, "unseen_cap": 0}])
    assert database.get_subscription_limits("u1") == (0, 0)


@pytest.mark.parametrize("answer", [
    RuntimeError("db down"),
    database_error("permission denied for function get_subscription_limits", code="42501"),
    [], None,
    [{"total_cap": 30}], [{"unseen_cap": 4}],
    [{"total_cap": None, "unseen_cap": 4}], [{"total_cap": "many", "unseen_cap": 4}],
    [{"total_cap": -1, "unseen_cap": 4}], [{"total_cap": 30, "unseen_cap": -5}],
])
def test_limits_fall_back_to_the_defaults_and_never_raise(fake, answer):
    fake(answer)
    assert database.get_subscription_limits("u1") == (database.DEFAULT_SUBSCRIPTION_CAP, database.DEFAULT_UNSEEN_CAP)


def test_the_default_limits_match_the_documented_numbers():
    assert (database.DEFAULT_SUBSCRIPTION_CAP, database.DEFAULT_UNSEEN_CAP) == (50, 10)


def test_the_old_follow_helpers_are_gone():
    assert not hasattr(database, "_find_novel") and not hasattr(database, "_create_novel")


# ------------------------------------------------------------------ list / remove / status

def test_list_subscriptions_flattens_and_sorts_by_name(fake):
    client = fake([
        {"id": "s2", "reading_status": "reading", "alert_timing": "early",
         "novels": {"novel_name": "zeta", "display_title": "Zeta Title", "latest_chap": 5, "web_id": "w-hive",
                    "websites": {"web_domain_name": "https://hivetoons.org/"}}},
        {"id": "s1", "reading_status": "left", "alert_timing": None,
         "novels": {"novel_name": "alpha", "display_title": None, "latest_chap": -1, "web_id": "w-vortex",
                    "websites": {"web_domain_name": "https://vortexscans.org/"}}},
    ])

    assert database.list_subscriptions("u1") == [
        {"id": "s1", "reading_status": "left", "alert_timing": None, "novel_name": "alpha", "display_title": None,
         "latest_chap": -1, "web_id": "w-vortex", "web_domain_name": "https://vortexscans.org/"},
        {"id": "s2", "reading_status": "reading", "alert_timing": "early", "novel_name": "zeta",
         "display_title": "Zeta Title", "latest_chap": 5, "web_id": "w-hive", "web_domain_name": "https://hivetoons.org/"},
    ]
    select = ops_of(client, 0, "select")[0][0][0]
    assert "alert_timing" in select and "display_title" in select and "web_id" in select and "web_domain_name" in select


def test_list_subscriptions_tolerates_missing_nested_data(fake):
    fake([{"id": "s1", "reading_status": "reading", "novels": None}])
    row = database.list_subscriptions("u1")[0]
    assert row["novel_name"] == "?" and row["web_domain_name"] is None


def test_list_subscriptions_empty(fake):
    fake([])
    assert database.list_subscriptions("u1") == []


def test_remove_subscription_filters_on_subscription_and_owner(fake):
    client = fake([{"id": "s1"}])
    assert database.remove_subscription("u1", "s1") is True
    eq_args = [a for a, k in ops_of(client, 0, "eq")]
    assert ("id", "s1") in eq_args and ("user_id", "u1") in eq_args
    assert ops_of(client, 0, "delete")


def test_remove_subscription_false_when_nothing_matched(fake):
    fake([])
    assert database.remove_subscription("u1", "someone-elses") is False


@pytest.mark.parametrize("status", ["reading", "completed", "left", "on hiatus"])
def test_set_subscription_status_updates_with_ownership_filter(fake, status):
    client = fake([{"id": "s1"}])
    assert database.set_subscription_status("u1", "s1", status) is True
    assert ops_of(client, 0, "update")[0][0][0] == {"reading_status": status}
    eq_args = [a for a, k in ops_of(client, 0, "eq")]
    assert ("id", "s1") in eq_args and ("user_id", "u1") in eq_args


def test_set_subscription_status_rejects_unknown_values_without_a_query(fake):
    client = fake()
    with pytest.raises(ValueError):
        database.set_subscription_status("u1", "s1", "dropped")
    assert client.log == []


def test_set_subscription_status_false_when_nothing_matched(fake):
    fake([])
    assert database.set_subscription_status("u1", "nope", "left") is False


# ------------------------------------------------------------------ novel summary, tiers, alert timing

def test_get_novel_summary_looks_up_the_novel_on_its_site(fake):
    client = fake([{"id": "w1"}], [{"id": "n1", "web_id": "w1", "novel_name": "x", "display_title": "X Title"}])
    assert database.get_novel_summary("https://asurascans.com/", "x") == {
        "id": "n1", "web_id": "w1", "novel_name": "x", "display_title": "X Title"}
    eq_args = [a for a, k in ops_of(client, 1, "eq")]
    assert ("web_id", "w1") in eq_args and ("novel_name", "x") in eq_args


def test_get_novel_summary_returns_none_when_unknown(fake):
    fake([{"id": "w1"}], [])
    assert database.get_novel_summary("https://asurascans.com/", "nope") is None


def test_get_website_domain(fake):
    client = fake([{"web_domain_name": "https://asurascans.com/"}], [])
    assert database.get_website_domain("w1") == "https://asurascans.com/"
    assert database.get_website_domain("missing") is None
    assert client.log[0][0] == "websites" and ops_of(client, 0, "eq")[0][0] == ("id", "w1")


def test_get_user_tier_returns_the_tier_or_none_and_filters_on_both_ids(fake):
    client = fake([{"tier": "member"}], [])
    assert database.get_user_tier("u1", "w1") == "member"
    assert database.get_user_tier("u1", "w2") is None
    eq_args = [a for a, k in ops_of(client, 0, "eq")]
    assert ("user_id", "u1") in eq_args and ("web_id", "w1") in eq_args
    assert client.log[0][0] == "user_site_tiers"


def test_list_user_tiers_maps_site_to_tier(fake):
    client = fake([{"web_id": "w1", "tier": "member"}, {"web_id": "w2", "tier": "standard"}], [])
    assert database.list_user_tiers("u1") == {"w1": "member", "w2": "standard"}
    assert database.list_user_tiers("u2") == {}
    assert ops_of(client, 0, "eq")[0][0] == ("user_id", "u1")


@pytest.mark.parametrize("tier", ["standard", "member"])
def test_set_user_tier_upserts_on_the_user_site_pair(fake, tier):
    client = fake([{"user_id": "u1"}])
    assert database.set_user_tier("u1", "w1", tier) is True
    args, kwargs = ops_of(client, 0, "upsert")[0]
    assert args[0] == {"user_id": "u1", "web_id": "w1", "tier": tier}
    assert kwargs == {"on_conflict": "user_id,web_id"}
    assert client.log[0][0] == "user_site_tiers"


@pytest.mark.parametrize("bad", ["admin", "", None, "MEMBER"])
def test_set_user_tier_rejects_unknown_tiers_before_any_call(fake, bad):
    client = fake()
    with pytest.raises(ValueError):
        database.set_user_tier("u1", "w1", bad)
    assert client.log == []


@pytest.mark.parametrize("timing", ["early", "when_free", None])
def test_set_alert_timing_updates_only_the_users_own_subscription(fake, timing):
    client = fake([{"id": "s1"}])
    assert database.set_alert_timing("u1", "s1", timing) is True
    assert ops_of(client, 0, "update")[0][0][0] == {"alert_timing": timing}
    eq_args = [a for a, k in ops_of(client, 0, "eq")]
    assert ("id", "s1") in eq_args and ("user_id", "u1") in eq_args


def test_set_alert_timing_on_someone_elses_subscription_changes_nothing(fake):
    fake([])
    assert database.set_alert_timing("u1", "someone-elses", "early") is False


@pytest.mark.parametrize("bad", ["sometimes", "", "EARLY"])
def test_set_alert_timing_rejects_unknown_values_before_any_call(fake, bad):
    client = fake()
    with pytest.raises(ValueError):
        database.set_alert_timing("u1", "s1", bad)
    assert client.log == []


def test_the_new_bot_functions_propagate_database_errors(fake):
    fake(RuntimeError("db down"))
    with pytest.raises(RuntimeError):
        database.get_user_tier("u1", "w1")
