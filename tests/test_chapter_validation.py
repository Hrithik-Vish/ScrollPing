"""SA-005: a chapter number the database cannot hold must never reach it.

The chapter columns are numeric(7,2). One hostile or garbled number on a listing page (a huge integer, 1e999,
NaN, a negative, a date in a link) used to fail a whole batch write, or crash a parser. Now every parser
validates the number, drops the item, counts it, and the site is marked degraded so the daily digest shows it.
"""

import html as html_lib
import json
import math
from pathlib import Path

import pytest

import main
from src import parsing

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
RULES = json.loads((ROOT / "site_parse_rules.json").read_text(encoding="utf-8"))

ASURA = "https://asurascans.com/"
HIVE = "https://hivetoons.org/"
MGEKO = "https://www.mgeko.cc/jumbo/manga/"


# --------------------------------------------------------------------------- the validator itself

@pytest.mark.parametrize("value, expected", [
    (0, 0.0), (1, 1.0), (12.5, 12.5), ("26", 26.0), (" 7 ", 7.0), ("12.50", 12.5),
    (99999, 99999.0), (99999.0, 99999.0), ("99999", 99999.0),
])
def test_valid_chapter_accepts_real_numbers(value, expected):
    assert parsing.valid_chapter(value) == expected


@pytest.mark.parametrize("value", [
    True, False, None, "", "abc", "1.2.3", [], {},
    float("inf"), float("-inf"), float("nan"), "1e999", "inf", "nan",
    -1, -0.01, "-5",
    99999.01, 100000, 10 ** 12, 1e10, "100000", "9" * 400,
])
def test_valid_chapter_rejects_everything_the_database_cannot_hold(value):
    assert parsing.valid_chapter(value) is None


def test_the_limit_is_below_the_column_maximum():
    assert parsing.MAX_CHAPTER == 99999 and parsing.MAX_CHAPTER < 99999.99      # numeric(7,2) tops out at 99,999.99
    assert math.isfinite(parsing.MAX_CHAPTER)


# --------------------------------------------------------------------------- link sites (hive, vortex, kun)

def hive_page(*hrefs):
    return "".join(f'<a href="{h}">x</a>' for h in hrefs)


def test_a_chapter_link_with_an_impossible_number_is_dropped_and_counted():
    page = hive_page("/series/good-novel/chapter-12", "/series/bad-novel/chapter-99999999999")
    result = parsing.parse_page(page, RULES[HIVE])
    assert [(i["slug"], i["chapter"]) for i in result["items"]] == [("good-novel", 12.0)]
    assert result["diagnostics"]["invalid_chapters"] == 1


def test_a_four_hundred_digit_chapter_number_does_not_crash_the_parser():
    page = hive_page("/series/good-novel/chapter-3", "/series/bad-novel/chapter-" + "9" * 400)
    result = parsing.parse_page(page, RULES[HIVE])
    assert [i["slug"] for i in result["items"]] == ["good-novel"]
    assert result["diagnostics"]["invalid_chapters"] == 1


def test_the_same_bad_link_shown_in_two_page_sections_counts_once():
    bad = "/series/bad-novel/chapter-100000"
    result = parsing.parse_page(hive_page("/series/good-novel/chapter-1", bad, bad), RULES[HIVE])
    assert result["diagnostics"]["invalid_chapters"] == 1


def test_the_limit_itself_is_allowed():
    result = parsing.parse_page(hive_page("/series/x-novel/chapter-99999"), RULES[HIVE])
    assert result["items"][0]["chapter"] == 99999.0
    assert "invalid_chapters" not in result["diagnostics"]


def test_a_clean_page_has_no_invalid_chapters_key():
    result = parsing.parse_page(hive_page("/series/x-novel/chapter-5"), RULES[HIVE])
    assert "invalid_chapters" not in result["diagnostics"]            # the key only appears when there were some


# --------------------------------------------------------------------------- mgeko (list blocks)

def mgeko_block(slug, chapter_text):
    return (f'<li class="novel-item"><a class="list-body" href="/manga/{slug}/"></a>'
            f'<h4 class="novel-title">{slug}</h4><h5 class="chapter-title">{chapter_text}</h5></li>')


def test_mgeko_blocks_with_impossible_chapters_are_dropped_and_counted():
    page = mgeko_block("good-novel", "Chapter 74-5") + mgeko_block("bad-one", "Chapter 99999999") \
        + mgeko_block("bad-two", "Chapter 123456-5")
    result = parsing.parse_page(page, RULES[MGEKO])
    assert [(i["slug"], i["chapter"]) for i in result["items"]] == [("good-novel", 74.5)]
    assert result["diagnostics"]["invalid_chapters"] == 2


def test_mgeko_text_without_a_number_is_still_a_none_chapter_not_an_invalid_one():
    result = parsing.parse_page(mgeko_block("x-novel", "Prologue"), RULES[MGEKO])
    assert result["items"][0]["chapter"] is None
    assert "invalid_chapters" not in result["diagnostics"]


# --------------------------------------------------------------------------- asura (island data)

def make_entry(**overrides):
    entry = {
        "comic_name": "Some Comic", "comic_slug": "some-comic", "comic_public_url": "/comics/some-comic-f212c582",
        "number": 10, "is_premium": False,
        "published_at": "2026-11-09T12:00:00.000000Z", "early_access_until": "2026-11-09T18:00:00.000000Z",
    }
    entry.update(overrides)
    return entry


def astro_wrap(value):
    if isinstance(value, dict):
        return [0, {k: astro_wrap(v) for k, v in value.items()}]
    if isinstance(value, list):
        return [1, [astro_wrap(v) for v in value]]
    return [0, value]


def island_page(entries):
    props = {"chapters": [1, [astro_wrap(e) for e in entries]], "other": [0, "x"]}
    attr = html_lib.escape(json.dumps(props), quote=True)      # json.dumps writes Infinity / NaN for those floats
    return (f'<html><body><astro-island component-url="/_astro/LatestUpdates.AbC123.js" props="{attr}">'
            f"</astro-island></body></html>")


def bad_entries():
    return [
        make_entry(comic_slug="huge", comic_public_url="/comics/huge-aaaaaaaa", number=10 ** 12),
        make_entry(comic_slug="text-inf", comic_public_url="/comics/text-inf-aaaaaaaa", number="1e999"),
        make_entry(comic_slug="nan", comic_public_url="/comics/nan-aaaaaaaa", number=float("nan")),
        make_entry(comic_slug="neg", comic_public_url="/comics/neg-aaaaaaaa", number=-5),
        make_entry(comic_slug="bool", comic_public_url="/comics/bool-aaaaaaaa", number=True),
    ]


def test_asura_island_drops_impossible_numbers_and_counts_them():
    result = parsing.parse_page(island_page([make_entry()] + bad_entries()), RULES[ASURA])
    assert [(i["slug"], i["chapter"]) for i in result["items"]] == [("some-comic", 10.0)]
    assert result["diagnostics"]["invalid_chapters"] == 5
    assert result["diagnostics"]["lock"] == "ok"                     # the island itself is still trusted
    assert result["diagnostics"]["skipped_entries"] == 0              # counted apart from unusable entries


def test_hostile_entries_cannot_make_a_healthy_island_look_malformed():
    # 1 good entry and 5 hostile ones: "skipped" would have been > half and thrown the island away
    result = parsing.parse_page(island_page([make_entry()] + bad_entries()), RULES[ASURA])
    assert result["diagnostics"]["lock"] == "ok" and len(result["items"]) == 1


def test_asura_island_where_every_number_is_bad_falls_back_to_links_and_has_no_items():
    result = parsing.parse_page(island_page(bad_entries()), RULES[ASURA])
    assert result["items"] == []
    assert parsing.classify_site(result["diagnostics"], True, None) == "failed"


def test_the_island_reader_reports_the_invalid_count_itself():
    island = parsing.parse_astro_island(island_page([make_entry()] + bad_entries()), RULES[ASURA])
    assert island["invalid_chapters"] == 5 and len(island["items"]) == 1


# --------------------------------------------------------------------------- status (degraded, as decided)

def test_invalid_chapters_make_a_site_degraded_not_failed_when_other_items_are_fine():
    diag = {"items": 20, "titles": 18, "lock": "ok", "invalid_chapters": 2}
    assert parsing.classify_site(diag, True, None) == "degraded"


def test_zero_invalid_chapters_is_still_ok():
    assert parsing.classify_site({"items": 20, "titles": 18, "lock": "ok", "invalid_chapters": 0}, True, None) == "ok"


def test_a_page_with_only_invalid_items_is_failed_because_there_is_nothing_to_track():
    assert parsing.classify_site({"items": 0, "titles": 0, "lock": "n/a", "invalid_chapters": 4}, True, None) == "failed"


def test_status_error_names_the_count_without_urls_or_names():
    degraded = main._status_error("degraded", {"items": 5, "titles": 5, "lock": "ok", "invalid_chapters": 3})
    assert degraded == "3 chapter number(s) out of range"
    both = main._status_error("degraded", {"items": 5, "titles": 0, "lock": "ok", "invalid_chapters": 1})
    assert both == "no titles found; 1 chapter number(s) out of range"
    failed = main._status_error("failed", {"items": 0, "titles": 0, "lock": "n/a", "invalid_chapters": 2})
    assert failed == "no chapter items found (2 chapter number(s) out of range)"
    assert main._status_error("failed", {"items": 0}) == "no chapter items found"      # unchanged when none


# --------------------------------------------------------------------------- through process_website

HIVE_URL = HIVE


@pytest.fixture
def site(monkeypatch):
    page = (FIXTURES / "hive_latest.html").read_text(encoding="utf-8")
    state = {"html": page, "novels": []}
    monkeypatch.setattr(main.fetching, "fetch_html", lambda url: state["html"])
    monkeypatch.setattr(main.database, "fetch_novels", lambda site_id: state["novels"])
    return state


def test_process_website_marks_the_site_degraded_but_still_compares_the_good_items(site):
    site["html"] += '<a href="/series/lookism/chapter-99999999999">x</a>'
    site["novels"] = [{"id": "n1", "novel_name": "lookism", "latest_chap": 1, "chapter_url": "old",
                       "display_title": "Lookism", "web_id": "w"}]
    result = main.process_website("w", HIVE_URL, RULES)
    assert result["status"] == "degraded" and result["error"] == "1 chapter number(s) out of range"
    assert [r["novel_name"] for r in result["rows"]] == ["lookism"]
    assert result["rows"][0]["latest_chap"] == 632                    # the real chapter, never the hostile number


def test_a_hostile_number_cannot_become_a_novels_latest_chapter(site):
    site["html"] = '<a href="/series/lookism/chapter-99999999999">x</a><a href="/series/lookism/chapter-7">x</a>'
    site["novels"] = [{"id": "n1", "novel_name": "lookism", "latest_chap": 1, "chapter_url": "old",
                       "display_title": "Lookism", "web_id": "w"}]
    result = main.process_website("w", HIVE_URL, RULES)
    assert [r["latest_chap"] for r in result["rows"]] == [7]
