"""SA-002 and SA-005 on the database side.

SA-002: PostgREST returns at most 1,000 rows per request, so a plain select silently stops there. The novel,
recipient and tier reads now go page by page (keyset paging on `id`), all or nothing, and a failed novel read is
reported as None instead of looking like an empty site.

SA-005: a queue batch that fails is split in half until the bad rows are found, so one bad row no longer holds back
a whole batch, and a record with an impossible chapter number is never sent at all.

A scripted fake client stands in for the network (same idea as tests/test_scraper_database.py).
"""

import json
from pathlib import Path

import pytest

import main
from src import database

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
RULES = json.loads((ROOT / "site_parse_rules.json").read_text(encoding="utf-8"))
HIVE_URL = "https://hivetoons.org/"


class Result:
    def __init__(self, data):
        self.data = data


class Call:
    def __init__(self, name):
        self.name, self.ops = name, []

    def op(self, op_name):
        return [(a, k) for n, a, k in self.ops if n == op_name]


class FakeQuery:
    def __init__(self, client, name):
        self.client, self.call = client, Call(name)

    def __getattr__(self, op_name):
        def method(*args, **kwargs):
            self.call.ops.append((op_name, args, kwargs))
            return self
        return method

    def execute(self):
        self.client.calls.append(self.call)
        assert self.client.responses, f"unexpected extra database call on {self.call.name}"
        response = self.client.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return Result(response)


class FakeSupabase:
    def __init__(self, responses=()):
        self.responses, self.calls = list(responses), []

    def table(self, name):
        return FakeQuery(self, name)


class Boom(Exception):
    pass


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)

    def install(*responses):
        client = FakeSupabase(responses)
        monkeypatch.setattr(database, "supabase", client)
        return client
    return install


def novels(count, start=0):
    return [{"id": f"id-{i:05d}", "novel_name": f"n{i}", "latest_chap": 1} for i in range(start, start + count)]


# =============================================================================== SA-002: fetch_novels

def test_a_short_first_page_is_the_whole_site_in_one_call(db):
    rows = novels(3)
    client = db(rows)
    assert database.fetch_novels("w1") == rows
    call = client.calls[0]
    assert call.name == "novels" and call.op("select")[0][0] == ("*",)
    assert call.op("order")[0][0] == ("id",)
    assert call.op("limit")[0][0] == (database.PAGE_SIZE,)
    assert call.op("gt") == []                                       # no cursor on the first page
    assert len(client.calls) == 1


def test_more_than_one_page_is_read_in_full_and_in_order(db):
    page_1, page_2 = novels(500), novels(120, start=500)
    client = db(page_1, page_2)
    result = database.fetch_novels("w1")
    assert len(result) == 620 and [n["id"] for n in result] == [f"id-{i:05d}" for i in range(620)]
    assert client.calls[1].op("gt")[0][0] == ("id", "id-00499")      # continues after the last id of page 1


def test_a_full_last_page_costs_one_extra_empty_call_and_nothing_is_lost(db):
    client = db(novels(500), [])
    assert len(database.fetch_novels("w1")) == 500
    assert len(client.calls) == 2


def test_nothing_tracked_is_an_empty_list_not_none(db):
    db([])
    assert database.fetch_novels("w1") == []


def test_a_transient_failure_on_a_page_is_retried(db):
    client = db(novels(500), Boom("blip"), novels(5, start=500))
    assert len(database.fetch_novels("w1")) == 505
    assert len(client.calls) == 3


def test_a_page_that_keeps_failing_gives_none_not_a_half_list(db):
    db(novels(500), Boom("x"), Boom("x"))                            # 2 attempts per page for novels
    assert database.fetch_novels("w1") is None


def test_a_first_page_that_keeps_failing_is_none_too(db):
    db(Boom("x"), Boom("x"))
    assert database.fetch_novels("w1") is None


def test_a_full_page_without_ids_cannot_be_continued_so_it_fails(db):
    db([{"novel_name": f"n{i}"} for i in range(500)])
    assert database.fetch_novels("w1") is None


def test_the_runaway_guard_stops_an_endless_read(db, monkeypatch):
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    monkeypatch.setattr(database, "MAX_PAGES", 3)
    db(novels(2), novels(2, 2), novels(2, 4))
    assert database.fetch_novels("w1") is None


def test_the_page_size_stays_below_the_api_row_limit():
    assert database.PAGE_SIZE <= 500 < 1000


# =============================================================================== SA-002: recipients and tiers

def sub(i, novel="n1", user=None):
    return {"id": f"s-{i:04d}", "novel_id": novel, "user_id": user or f"u{i}", "alert_timing": None,
            "users": {"telegram_user_id": 1000 + i}}


def test_recipients_are_read_across_pages(db, monkeypatch):
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    client = db([sub(1), sub(2)], [sub(3), sub(4)], [sub(5)], [])    # 3 pages of subscriptions, then the tier read
    result = database.fetch_subscribers_with_preferences(["n1"], {"n1": "w1"})
    assert [r["user_id"] for r in result.recipients] == ["u1", "u2", "u3", "u4", "u5"]
    assert result.ok
    assert client.calls[1].op("gt")[0][0] == ("id", "s-0002") and client.calls[2].op("gt")[0][0] == ("id", "s-0004")


def test_a_page_that_fails_holds_back_the_whole_chunk_and_keeps_no_partial_recipients(db, monkeypatch):
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    db([sub(1), sub(2)], *([Boom("x")] * 5))                         # page 2 fails all 5 attempts
    result = database.fetch_subscribers_with_preferences(["n1", "n2"], {"n1": "w1", "n2": "w1"})
    assert result.failed_novel_ids == {"n1", "n2"} and result.recipients == [] and not result.ok


def test_one_failed_chunk_does_not_stop_the_next_chunk(db, monkeypatch):
    ids = [f"n{i}" for i in range(database.CHUNK_SIZE + 1)]           # 2 chunks: 100 novels, then 1
    db(*([Boom("x")] * 5), [sub(1, novel=ids[-1])], [])
    result = database.fetch_subscribers_with_preferences(ids, {n: "w1" for n in ids})
    assert result.failed_novel_ids == set(ids[:database.CHUNK_SIZE])
    assert [r["novel_id"] for r in result.recipients] == [ids[-1]]


def test_tiers_are_read_across_pages(db, monkeypatch):
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    tier = lambda i, user: {"id": f"t-{i}", "user_id": user, "web_id": "w1", "tier": "member"}
    client = db([sub(1)], [tier(1, "u1"), tier(2, "ux")], [tier(3, "uy")])
    result = database.fetch_subscribers_with_preferences(["n1"], {"n1": "w1"})
    assert result.tiers == {("u1", "w1"): "member", ("ux", "w1"): "member", ("uy", "w1"): "member"}
    assert client.calls[2].op("gt")[0][0] == ("id", "t-2")


def test_a_tier_page_that_fails_holds_back_that_users_novels(db):
    db([sub(1)], *([Boom("x")] * 3))
    result = database.fetch_subscribers_with_preferences(["n1"], {"n1": "w1"})
    assert result.failed_novel_ids == {"n1"} and result.recipients == []


# =============================================================================== SA-002: main.py with a failed read

@pytest.fixture
def site(monkeypatch):
    page = (FIXTURES / "hive_latest.html").read_text(encoding="utf-8")
    state = {"html": page, "novels": None}
    monkeypatch.setattr(main.fetching, "fetch_html", lambda url: state["html"])
    monkeypatch.setattr(main.database, "fetch_novels", lambda site_id: state["novels"])
    return state


def test_a_failed_novel_read_marks_the_site_degraded_instead_of_silently_ok(site, capsys):
    result = main.process_website("w-hive", HIVE_URL, RULES)
    assert result["status"] == "degraded" and result["error"] == "could not read the tracked novels"
    assert result["rows"] == [] and result["title_updates"] == []
    assert "could not read the tracked novels" in capsys.readouterr().out


def test_a_failed_novel_read_keeps_an_earlier_reason_too(site):
    site["html"] = '<a href="/series/lookism/chapter-5">x</a>'       # no titles on this page: already degraded
    result = main.process_website("w-hive", HIVE_URL, RULES)
    assert result["status"] == "degraded"
    assert result["error"] == "no titles found; could not read the tracked novels"


def test_an_empty_list_is_still_a_healthy_site_with_nothing_tracked(site):
    site["novels"] = []
    result = main.process_website("w-hive", HIVE_URL, RULES)
    assert (result["status"], result["error"], result["rows"]) == ("ok", None, [])


# =============================================================================== SA-005: queue inserts

def record(i, chapter=10.0, novel="n1", url=None):
    return {"user_id": f"u{i}", "novel_id": novel, "chapter": chapter, "chapter_url": url or f"https://x/{i}"}


class ContentFake:
    """Accepts a batch unless it holds a row whose chapter_url is 'BAD' (like a database rejecting one row)."""

    def __init__(self):
        self.calls = []

    def table(self, name):
        assert name == "pending_notifications"
        fake = self

        class Query:
            def upsert(self, batch, **kwargs):
                self.batch = batch
                return self

            def execute(self):
                fake.calls.append(self.batch)
                if any(r["chapter_url"] == "BAD" for r in self.batch):
                    raise Boom("value out of range")
                return Result([{"id": 1}] * len(self.batch))
        return Query()


@pytest.fixture
def content_db(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)
    fake = ContentFake()
    monkeypatch.setattr(database, "supabase", fake)
    return fake


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), -1, 100000, 10 ** 12])
def test_a_record_with_an_impossible_chapter_is_never_sent_and_holds_its_novel_back(db, bad):
    client = db([{"id": 1}])
    result = database.insert_queue_records([record(1, novel="good"), record(2, chapter=bad, novel="bad-novel")])
    assert result == {"attempted": 2, "inserted": 1, "failed": 1, "failed_novel_ids": {"bad-novel"}}
    sent = client.calls[0].op("upsert")[0][0][0]
    assert [r["novel_id"] for r in sent] == ["good"]


def test_only_invalid_records_means_no_database_call_at_all(db):
    client = db()
    result = database.insert_queue_records([record(1, chapter=float("nan"))])
    assert result["failed"] == 1 and result["inserted"] == 0 and client.calls == []


def test_one_bad_row_in_a_full_batch_is_found_and_only_its_novel_is_held_back(content_db):
    rows = [record(i, novel=f"n{i % 50}") for i in range(500)]
    rows[137] = record(137, novel="poisoned", url="BAD")
    result = database.insert_queue_records(rows)
    assert result["inserted"] == 499 and result["failed"] == 1
    assert result["failed_novel_ids"] == {"poisoned"}
    assert len(content_db.calls) <= 30                               # 3 attempts, then about 2 calls per level of splitting


def test_two_bad_rows_in_different_halves_are_both_found(content_db):
    rows = [record(i) for i in range(500)]
    rows[3] = record(3, novel="bad-a", url="BAD")
    rows[480] = record(480, novel="bad-b", url="BAD")
    result = database.insert_queue_records(rows)
    assert result["inserted"] == 498 and result["failed"] == 2 and result["failed_novel_ids"] == {"bad-a", "bad-b"}


def test_every_row_bad_stops_after_a_bounded_number_of_calls(content_db):
    rows = [record(i, novel=f"n{i % 7}", url="BAD") for i in range(500)]
    result = database.insert_queue_records(rows)
    assert result["failed"] == 500 and result["inserted"] == 0 and len(result["failed_novel_ids"]) == 7
    assert len(content_db.calls) <= 3 + database.ISOLATION_GIVE_UP_AFTER + 1


def test_an_outage_does_not_become_a_request_storm(db):
    client = db(*([Boom("down")] * 200))
    result = database.insert_queue_records([record(i) for i in range(500)])
    assert result["failed"] == 500 and result["inserted"] == 0 and result["failed_novel_ids"] == {"n1"}
    assert len(client.calls) <= 3 + database.ISOLATION_GIVE_UP_AFTER + 1


def test_the_call_budget_caps_the_extra_calls_across_batches(content_db, monkeypatch):
    monkeypatch.setattr(database, "ISOLATION_CALL_BUDGET", 4)
    rows = [record(i) for i in range(500)]
    rows[300] = record(300, novel="bad", url="BAD")
    result = database.insert_queue_records(rows)
    assert result["inserted"] + result["failed"] == 500             # every row is accounted for
    assert result["failed"] > 1 and "bad" in result["failed_novel_ids"]   # too little budget: a bigger piece is held back
    assert len(content_db.calls) <= 3 + 4 + 2


def test_a_clean_batch_is_still_one_call(content_db):
    result = database.insert_queue_records([record(i) for i in range(200)])
    assert result["inserted"] == 200 and len(content_db.calls) == 1


def test_every_row_is_accounted_for_whatever_happens(content_db):
    rows = [record(i, url="BAD" if i % 97 == 0 else None) for i in range(1, 1300)]
    result = database.insert_queue_records(rows)
    assert result["attempted"] == 1299
    assert result["inserted"] + result["failed"] == 1299
