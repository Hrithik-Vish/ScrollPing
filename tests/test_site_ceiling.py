"""SA-001 (global ceiling per site): the digest warns when a site's novel table grows close to the limit.

The per-user never-seen limit already bounds junk structurally (max users x limit per user); this is the tripwire
for anything unexpected. Counts only: no titles, no ids.
"""

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from src import admin, database

pytestmark = pytest.mark.live_admin_state          # these tests use the real novel_counts_by_site

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "site_parse_rules.json").read_text(encoding="utf-8"))
NOW = dt.datetime(2026, 12, 5, 18, 5, tzinfo=dt.timezone.utc)
HIVE, ASURA = "https://hivetoons.org/", "https://asurascans.com/"
CEILING = admin.NOVEL_CEILING_PER_SITE


def counts(**by_site):
    return [{"web_domain_name": site, "count": n} for site, n in by_site.items()]


def lines(novel_counts):
    return admin.novel_ceiling_lines(novel_counts, RULES)


# ---------------------------------------------------------------- the warning lines

def test_the_limits_are_what_the_design_says():
    assert CEILING == 5000 and admin.NOVEL_WARN_FRACTION == 0.8


def test_sites_far_below_the_limit_give_no_line():
    assert lines(counts(**{HIVE: 12, ASURA: 3999})) == []


def test_a_site_at_eighty_percent_gets_a_warning_with_the_numbers():
    out = lines(counts(**{HIVE: 4000}))
    assert len(out) == 1
    assert "4,000 of 5,000 novels (80%)" in out[0] and "close to the limit" in out[0]
    assert admin.site_label(HIVE, RULES) in out[0]


def test_a_site_over_the_limit_says_so():
    out = lines(counts(**{ASURA: 5200}))
    assert "5,200 of 5,000 novels (104%)" in out[0] and "over the limit" in out[0]


def test_exactly_the_limit_counts_as_over():
    assert "over the limit" in lines(counts(**{ASURA: CEILING}))[0]


def test_only_the_sites_that_need_it_are_listed_in_a_stable_order():
    out = lines(counts(**{ASURA: 4500, HIVE: 100, "https://vortexscans.org/": 4100}))
    assert len(out) == 2
    labels = [admin.site_label(s, RULES) for s in (ASURA, "https://vortexscans.org/")]
    assert out[0].find(min(labels, key=str.casefold)) != -1


@pytest.mark.parametrize("bad", [None, [], [{"web_domain_name": HIVE, "count": None}], [{"web_domain_name": HIVE, "count": "9999"}],
                                 [{"web_domain_name": HIVE}], [{"web_domain_name": HIVE, "count": 4.5e9}]])
def test_missing_or_odd_counts_give_no_line_and_no_crash(bad):
    assert lines(bad) == []


def test_the_site_name_is_escaped():
    out = admin.novel_ceiling_lines([{"web_domain_name": "<b>x</b>", "count": 4500}], RULES)
    assert "<b>x</b>" not in out[0].replace("<b>", "", 1).replace("</b>", "", 1)


# ---------------------------------------------------------------- inside the digest

def test_the_digest_is_unchanged_without_counts_or_when_all_sites_are_fine():
    plain = admin.build_digest([], None, NOW, RULES)
    assert admin.build_digest([], None, NOW, RULES, novel_counts=None) == plain
    assert admin.build_digest([], None, NOW, RULES, novel_counts=counts(**{HIVE: 10})) == plain


def test_the_digest_ends_with_the_ceiling_warning():
    text = admin.build_digest([], None, NOW, RULES, user_counts={"total_users": 1, "active_users": 1, "paused_users": 0,
                                                                 "banned_ids": 0, "max_users": 100, "registration_mode": "open",
                                                                 "sending_paused": False},
                              novel_counts=counts(**{HIVE: 4300}))
    last = text.splitlines()[-1]
    assert "4,300 of 5,000" in last and text.index("Users:") < text.index("4,300")


# ---------------------------------------------------------------- reading the counts

class Result:
    def __init__(self, data=None, count=None):
        self.data, self.count = data, count


class CountFake:
    def __init__(self, responses):
        self.responses, self.seen = list(responses), []

    def table(self, name):
        self.seen.append(("table", name))
        return self

    def __getattr__(self, op):
        def method(*args, **kwargs):
            self.seen.append((op, args, kwargs))
            return self
        return method

    def execute(self):
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def counting(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)

    def install(sites, responses):
        monkeypatch.setattr(database, "fetch_websites", lambda: sites)
        fake = CountFake(responses)
        monkeypatch.setattr(database, "supabase", fake)
        return fake
    return install


SITES = [{"id": "w1", "web_domain_name": HIVE}, {"id": "w2", "web_domain_name": ASURA}]


def test_one_light_exact_count_per_site(counting):
    fake = counting(SITES, [Result([], count=4100), Result([{"id": 1}], count=12)])
    assert database.novel_counts_by_site() == [{"web_domain_name": HIVE, "count": 4100}, {"web_domain_name": ASURA, "count": 12}]
    selects = [s for s in fake.seen if s[0] == "select"]
    assert all(s[1] == ("id",) and s[2] == {"count": "exact"} for s in selects) and len(selects) == 2
    assert [s[1] for s in fake.seen if s[0] == "eq"] == [("web_id", "w1"), ("web_id", "w2")]


def test_a_site_that_cannot_be_counted_is_left_out_not_guessed(counting):
    counting(SITES, [RuntimeError("down"), RuntimeError("down"), Result([], count=7)])
    assert database.novel_counts_by_site() == [{"web_domain_name": ASURA, "count": 7}]


def test_the_count_falls_back_to_the_rows_when_the_api_gives_none(counting):
    counting(SITES[:1], [Result([{"id": 1}], count=None)])
    assert database.novel_counts_by_site() == [{"web_domain_name": HIVE, "count": 1}]


@pytest.mark.parametrize("sites", [[], None])
def test_no_sites_is_none(counting, sites):
    counting(sites, [])
    assert database.novel_counts_by_site() is None


def test_an_unreadable_site_list_is_none(monkeypatch):
    def broken():
        raise RuntimeError("x")
    monkeypatch.setattr(database, "fetch_websites", broken)
    assert database.novel_counts_by_site() is None


# ---------------------------------------------------------------- wired into the daily run

def test_run_admin_tasks_hands_the_counts_to_the_digest(monkeypatch):
    seen = {}
    monkeypatch.setenv("ADMIN_TELEGRAM_USER_IDS", "1")
    for name, value in (("fetch_site_alerts", lambda: []), ("get_app_state", lambda key: None),
                        ("fetch_site_health_rows", lambda: []), ("queue_stats", lambda: None),
                        ("get_user_counts", lambda: None), ("set_app_state", lambda key, value: True),
                        ("novel_counts_by_site", lambda: counts(**{HIVE: 4600}))):
        monkeypatch.setattr(main.database, name, value)
    monkeypatch.setattr(main.telegramMessenger, "send_admin", lambda ids, text: seen.setdefault("text", text) and {"delivered": 1})
    main.run_admin_tasks(RULES, NOW)
    assert "4,600 of 5,000" in seen["text"]
