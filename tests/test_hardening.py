"""The hardening bundle: SA-007 (privacy note, no stored names), SA-008 (slug characters), SA-009 (off-site chapter
links), SA-010 and SA-019 (nothing secret in logs), SA-015 (sign-up and deletion edges), SA-016 (limits and file
hygiene), SA-017 (public docs say nothing false or exploitable).

Real local servers and real log handlers are used where behaviour matters (page fetching, the health server,
logging); fakes stand in for Supabase and Telegram."""

import html as html_lib
import io
import json
import logging
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
import requests

import main
from src import bot, botadmin, database, fetching, health, novel_links, parsing, safelog
from src.ratelimiter import TokenBucketLimiter

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "site_parse_rules.json").read_text(encoding="utf-8"))
ASURA = "https://asurascans.com/"
HIVE = "https://hivetoons.org/"

BOT_TOKEN = "123456789:AAH-fake_Token_for_testing-abcdefghijk"
UUID = "3f2a9c1e-7b4d-4e2a-9c1e-7b4d4e2a9c1e"
JWT = "eyJhbGciOiJIUzI1NiIs.eyJyb2xlIjoic2VydmljZSIsImlhdCI6MTcw.c2lnbmF0dXJlX3BhcnRfaGVyZV8xMjM0"
SB_KEY = "sb_secret_AbCdEfGhIjKlMnOpQrStUvWx"


# =============================================================================== SA-010 / SA-019: safelog

@pytest.mark.parametrize("secret", [
    BOT_TOKEN, f"bot{BOT_TOKEN}", f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", JWT, SB_KEY, UUID,
    "tg5551234567@scrollping.invalid", "5551234567", "https://xyz.supabase.co/rest/v1/users?id=eq.1",
])
def test_redact_masks_every_kind_of_secret(secret):
    masked = safelog.redact(f"failed for {secret} at step 3")
    assert secret not in masked
    assert "AAH-fake" not in masked and "eyJhbGci" not in masked and "5551234567" not in masked and "AbCdEfGh" not in masked
    assert masked.startswith("failed for ") and masked.endswith(" at step 3")


def test_redact_keeps_ordinary_numbers_and_words():
    text = "attempt 3 of 5 failed with status 429 after 12.5 seconds on page 40"
    assert safelog.redact(text) == text


def test_redact_never_raises_on_odd_input():
    class Weird:
        def __str__(self):
            raise RuntimeError("no")
    assert safelog.redact(Weird()) == "<unprintable>"
    assert safelog.redact(None) == "None"


def test_safe_error_is_the_class_plus_a_short_masked_message():
    error = RuntimeError(f"insert failed for user {UUID}\n  token {BOT_TOKEN}")
    text = safelog.safe_error(error)
    assert text.startswith("RuntimeError: insert failed for user <id> token <bot-token>")
    assert UUID not in text and BOT_TOKEN not in text and "\n" not in text


def test_safe_error_cuts_long_messages_and_handles_no_message():
    assert len(safelog.safe_error(ValueError("x" * 500))) <= len("ValueError: ") + safelog.MAX_MESSAGE
    assert safelog.safe_error(KeyError()) == "KeyError"
    assert safelog.safe_error(ValueError("")) == "ValueError"


def test_safe_error_survives_an_error_that_cannot_be_printed():
    class Bad(Exception):
        def __str__(self):
            raise RuntimeError("no")
    assert safelog.safe_error(Bad()) == "Bad"


def raise_and_catch(message):
    try:
        raise RuntimeError(message)
    except RuntimeError as error:
        return error


def test_log_failure_says_what_and_where_but_not_why(capsys, monkeypatch):
    monkeypatch.delenv(safelog.DEBUG_ENV, raising=False)
    safelog.log_failure("site", raise_and_catch(f"secret {BOT_TOKEN}"))
    out = capsys.readouterr().out
    assert out.startswith("site: RuntimeError at ") and "test_hardening.py:" in out and "in raise_and_catch" in out
    assert BOT_TOKEN not in out and "secret" not in out and "Traceback" not in out


def test_log_failure_prints_a_masked_traceback_only_in_debug_mode(capsys, monkeypatch):
    monkeypatch.setenv(safelog.DEBUG_ENV, "1")
    safelog.log_failure("site", raise_and_catch(f"boom {BOT_TOKEN} {UUID}"))
    out = capsys.readouterr().out
    assert "Traceback" in out and "boom <bot-token> <id>" in out
    assert BOT_TOKEN not in out and UUID not in out


@pytest.mark.parametrize("value, on", [("1", True), ("true", True), ("YES", True), ("0", False), ("", False), ("no", False)])
def test_debug_switch(monkeypatch, value, on):
    monkeypatch.setenv(safelog.DEBUG_ENV, value)
    assert safelog.debug_enabled() is on


def test_log_failure_without_a_traceback_does_not_crash(capsys):
    safelog.log_failure("x", RuntimeError("never raised"))
    assert capsys.readouterr().out.startswith("x: RuntimeError")


def make_logger(name):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger(name)
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    return logger, handler, stream


def test_the_log_filter_masks_message_arguments_and_traceback():
    logger, handler, stream = make_logger("hardening-test-1")
    handler.addFilter(safelog.RedactingFilter())
    logger.error("request to https://api.telegram.org/bot%s/getMe failed for %s", BOT_TOKEN, UUID)
    try:
        raise RuntimeError(f"HTTP 401 for bot{BOT_TOKEN}")
    except RuntimeError:
        logger.exception("unhandled error")
    out = stream.getvalue()
    assert BOT_TOKEN not in out and "AAH-fake" not in out and UUID not in out
    assert "<url>" in out and "<id>" in out and "Traceback" in out and "RuntimeError: HTTP 401" in out


def test_without_the_filter_the_same_log_would_leak():
    logger, handler, stream = make_logger("hardening-test-2")
    logger.error("token %s", BOT_TOKEN)
    assert BOT_TOKEN in stream.getvalue()                 # proves the filter test above is not vacuous


def test_install_redaction_covers_every_handler_and_is_idempotent():
    logger, handler, stream = make_logger("hardening-test-3")
    safelog.install_redaction(logger)
    safelog.install_redaction(logger)
    assert sum(isinstance(f, safelog.RedactingFilter) for f in handler.filters) == 1
    logger.warning("key %s", SB_KEY)
    assert SB_KEY not in stream.getvalue()


def test_the_bot_installs_redaction_when_it_configures_logging():
    import inspect
    assert "safelog.install_redaction()" in inspect.getsource(bot.configure_logging)


def test_a_failing_database_call_prints_no_ids_or_secrets(monkeypatch, capsys):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)

    def failing():
        raise RuntimeError(f"duplicate key (user_id)=({UUID}) for {BOT_TOKEN} at https://x.supabase.co/rest/v1/q")
    with pytest.raises(RuntimeError):
        database._retry("reading things", failing, attempts=2)
    out = capsys.readouterr().out
    assert "attempt 1 failed" in out and "all 2 attempts failed" in out
    assert UUID not in out and BOT_TOKEN not in out and "supabase.co" not in out


def test_main_retry_prints_no_secrets(monkeypatch, capsys):
    monkeypatch.setattr(main.time, "sleep", lambda seconds: None)

    def failing(*args):
        raise RuntimeError(f"connection to https://x.y/{BOT_TOKEN} reset for {UUID}")
    main.retry(failing, 2)
    out = capsys.readouterr().out
    assert "Retrying" in out and BOT_TOKEN not in out and UUID not in out and "https://" not in out
    assert "<function" not in out


def test_no_raw_exception_prints_or_tracebacks_remain_in_scraper_code():
    pattern = re.compile(r"print_exc\(|format_exc\(|\{e\}|\{exc\}|\{error\}|\{err\}|str\(e\)\[")
    for name in ("main.py", "src/database.py", "src/telegramMessenger.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not pattern.search(text), name


def test_a_crash_in_one_site_prints_no_message_and_no_traceback(monkeypatch, capsys):
    monkeypatch.delenv(safelog.DEBUG_ENV, raising=False)
    safelog.log_failure("site", raise_and_catch(f"{UUID} {BOT_TOKEN}"))
    captured = capsys.readouterr()
    assert UUID not in captured.out + captured.err and BOT_TOKEN not in captured.out + captured.err


# =============================================================================== SA-008: slug characters

UNSAFE = ["%0A", "%0D", "%09", "%00", "%0B", "%0C", "%1F", "%7F", "%C2%A0", "%E2%80%A8", "%20", "%0D%0A"]


@pytest.mark.parametrize("encoded", UNSAFE)
@pytest.mark.parametrize("site", [HIVE, ASURA])
def test_a_decoded_control_or_whitespace_character_in_the_slug_is_refused(site, encoded):
    for link in (f"{site}series/lookism{encoded}", f"{site}series/lookism{encoded}/chapter-1",
                 f"{site}series/look{encoded}ism"):
        result = novel_links.parse_novel_link(link, RULES)
        assert result["ok"] is False, link


def test_a_trailing_newline_cannot_hide_behind_dollar():
    assert novel_links.SLUG_RE.match("lookism\n") is None
    assert novel_links.RELAXED_SLUG_RE.match("lookism\n") is None
    assert novel_links.SLUG_RE.match("lookism") and novel_links.RELAXED_SLUG_RE.match("look-ism")
    assert novel_links.slug_tier("lookism\n") is None or novel_links.slug_tier("lookism\n") == "bad"


def test_a_hash_suffix_with_a_trailing_newline_is_not_stripped_into_a_good_slug():
    result = novel_links.parse_novel_link(f"{ASURA}comics/nano-machine-ab39de10%0A", RULES)
    assert result["ok"] is False


def test_a_normal_link_still_works():
    result = novel_links.parse_novel_link(f"{HIVE}series/lookism", RULES)
    assert result == {"ok": True, "site_key": HIVE, "slug": "lookism"}


@pytest.mark.parametrize("char", ["\n", "\r", "\t", "\x00", "\x0b", "\x0c", "\x1f", "\x7f", "\xa0", "\u2028", " "])
def test_has_unsafe_chars(char):
    assert novel_links.has_unsafe_chars(f"a{char}b") is True
    assert novel_links.has_unsafe_chars("a-b_9!:'") is False


def test_the_page_side_refuses_a_slug_with_a_control_character_inside_but_tolerates_edge_whitespace():
    rules = RULES[HIVE]
    assert parsing._normalise_slug("lookism%0A", rules) == "lookism"            # edges are trimmed, as before
    assert parsing._normalise_slug("look%0Aism", rules) == ""
    assert parsing._normalise_slug("look%00ism", rules) == ""
    assert parsing._normalise_slug("Look-ISM", rules) == "look-ism"


# =============================================================================== SA-009: same-site check

@pytest.mark.parametrize("url", [
    "https://asurascans.com/comics/x/chapter/1", "http://asurascans.com/comics/x/chapter/1",
    "https://www.asurascans.com/comics/x/chapter/1", "https://ASURASCANS.com/x", "https://asurascans.com:443/x",
    "https://asurascans.com/x?a=1#frag",
])
def test_same_site_url_accepts_the_sites_own_urls(url):
    assert parsing.same_site_url(url, ASURA) is True


@pytest.mark.parametrize("url", [
    "https://evil.com/comics/x/chapter/1", "https://asurascans.com.evil.com/x", "https://evilasurascans.com/x",
    "//evil.com/x", "https://asurascans.com@evil.com/x", "https://user:pw@asurascans.com/x",
    "https://evil.com\\@asurascans.com/x", "https://evil.com\\.asurascans.com/x", "https://asurascans.com\\evil.com",
    "https://asurascans.com/x y", "https://asurascans.com/x\n", "https://asurascans.com/\x00", "https://asurascans.com/x\xa0",
    "javascript:alert(1)", "file:///etc/passwd", "ftp://asurascans.com/x", "data:text/html,x", "/relative/path",
    "https://asurascans.com:8080/x", "https://[::1/x", "", None, 5, "https://",
])
def test_same_site_url_refuses_everything_else(url):
    assert parsing.same_site_url(url, ASURA) is False


def test_the_sites_own_port_is_allowed_but_no_other():
    assert parsing.same_site_url("http://127.0.0.1:8000/x", "http://127.0.0.1:8000/") is True
    assert parsing.same_site_url("http://127.0.0.1:9000/x", "http://127.0.0.1:8000/") is False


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
    attr = html_lib.escape(json.dumps(props), quote=True)
    return (f'<html><body><astro-island component-url="/_astro/LatestUpdates.AbC123.js" props="{attr}">'
            f"</astro-island></body></html>")


HOSTILE_URLS = [
    "https://evil.com/comics/x", "//evil.com/comics/x", "https://asurascans.com@evil.com/x",
    "https://evil.com\\@asurascans.com/x", "javascript:alert(1)", "https://asurascans.com.evil.com/x",
]


@pytest.mark.parametrize("public_url", HOSTILE_URLS)
def test_an_asura_entry_pointing_off_site_is_dropped_and_counted(public_url):
    page = island_page([make_entry(), make_entry(comic_slug="bad", comic_public_url=public_url)])
    result = parsing.parse_page(page, RULES[ASURA])
    assert [i["slug"] for i in result["items"]] == ["some-comic"]
    assert all(parsing.same_site_url(i["href"], ASURA) for i in result["items"])
    assert result["diagnostics"]["offsite_urls"] == 1
    assert parsing.classify_site(result["diagnostics"], True, None) == "degraded"


def test_hostile_urls_cannot_make_a_healthy_island_look_malformed_and_never_reach_items():
    entries = [make_entry()] + [make_entry(comic_slug=f"bad{i}", comic_public_url=u) for i, u in enumerate(HOSTILE_URLS)]
    result = parsing.parse_page(island_page(entries), RULES[ASURA])
    assert len(result["items"]) == 1 and result["diagnostics"]["offsite_urls"] == len(HOSTILE_URLS)
    assert result["diagnostics"]["lock"] == "ok"


def test_a_clean_island_has_no_offsite_key():
    result = parsing.parse_page(island_page([make_entry()]), RULES[ASURA])
    assert "offsite_urls" not in result["diagnostics"]
    assert result["items"][0]["href"].startswith("https://asurascans.com/comics/some-comic")


def test_a_page_where_every_link_is_off_site_is_failed_and_says_why():
    result = parsing.parse_page(island_page([make_entry(comic_public_url="https://evil.com/x")]), RULES[ASURA])
    assert result["items"] == []
    assert parsing.classify_site(result["diagnostics"], True, None) == "failed"
    assert main._status_error("failed", {"items": 0, "offsite_urls": 2}) == "no chapter items found (2 chapter link(s) pointing off-site)"
    assert main._status_error("failed", {"items": 0, "invalid_chapters": 1, "offsite_urls": 2}) == (
        "no chapter items found (1 chapter number(s) out of range; 2 chapter link(s) pointing off-site)")
    assert main._status_error("degraded", {"items": 3, "titles": 3, "lock": "ok", "offsite_urls": 2}) == (
        "2 chapter link(s) pointing off-site")


# =============================================================================== SA-016 g: page fetching limits

PORT = {}


class PageHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path
        try:
            if path == "/ok":
                body = "<html>h\u00e9llo \u2713</html>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/declared-huge":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(50 * 1024 * 1024))
                self.end_headers()
                self.wfile.write(b"x" * 10)
            elif path == "/streamed-huge":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                for _ in range(40):
                    self.wfile.write(b"x" * 65536)
            elif path == "/slow":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                for _ in range(40):
                    self.wfile.write(b"x" * 100)
                    self.wfile.flush()
                    time.sleep(0.1)
            elif path == "/same":
                self._redirect("/ok")
            elif path == "/loop":
                self._redirect("/loop")
            elif path == "/other-host":
                self._redirect(f"http://localhost:{PORT['p']}/ok")
            elif path == "/file":
                self._redirect("file:///etc/passwd")
            elif path == "/protocol-relative":
                self._redirect(f"//localhost:{PORT['p']}/ok")
            elif path == "/missing":
                self.send_response(404)
                self.end_headers()
            elif path == "/busy":
                self.send_response(503)
                self.end_headers()
            else:
                self.send_response(500)
                self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture(scope="module")
def page_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
    PORT["p"] = server.server_address[1]
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(autouse=False)
def direct(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")


def test_a_normal_page_is_read_and_decoded(page_server, direct):
    assert fetching.fetch_html(page_server + "/ok") == "<html>h\u00e9llo \u2713</html>"


def test_a_page_that_declares_itself_too_big_is_not_read(page_server, direct, monkeypatch, capsys):
    assert fetching.fetch_html(page_server + "/declared-huge") == ""
    assert "larger than the allowed size" in capsys.readouterr().out


def test_a_page_that_streams_past_the_cap_is_cut_off(page_server, direct, monkeypatch, capsys):
    monkeypatch.setattr(fetching, "MAX_PAGE_BYTES", 300_000)
    assert fetching.fetch_html(page_server + "/streamed-huge") == ""
    assert "stopped reading" in capsys.readouterr().out


def test_a_slow_trickle_hits_the_total_deadline_and_is_retryable(page_server, direct, monkeypatch):
    monkeypatch.setattr(fetching, "FETCH_DEADLINE_SECONDS", 0.4)
    started = time.monotonic()
    with pytest.raises(requests.exceptions.Timeout):
        fetching.fetch_html(page_server + "/slow")
    assert time.monotonic() - started < 3                 # not the 4 s the server would have taken


def test_a_redirect_within_the_same_host_is_followed(page_server, direct):
    assert "llo" in fetching.fetch_html(page_server + "/same")


@pytest.mark.parametrize("path", ["/other-host", "/protocol-relative", "/file"])
def test_a_redirect_to_another_host_or_scheme_is_refused(page_server, direct, capsys, path):
    assert fetching.fetch_html(page_server + path) == ""
    assert "redirected to another site" in capsys.readouterr().out


def test_a_redirect_loop_gives_up_after_the_limit(page_server, direct, capsys):
    assert fetching.fetch_html(page_server + "/loop") == ""
    assert f"more than {fetching.MAX_REDIRECTS} redirects" in capsys.readouterr().out


def test_permanent_errors_return_nothing_and_temporary_ones_raise(page_server, direct):
    assert fetching.fetch_html(page_server + "/missing") == ""
    with pytest.raises(requests.exceptions.HTTPError):
        fetching.fetch_html(page_server + "/busy")


def test_the_limits_are_what_the_design_says():
    assert fetching.MAX_PAGE_BYTES == 5 * 1024 * 1024 and fetching.FETCH_DEADLINE_SECONDS == 45
    assert fetching.MAX_REDIRECTS == 3


# =============================================================================== SA-016 d: health server

def test_the_health_handler_has_an_idle_timeout():
    handler = health.make_handler(health.BotStatus())
    assert handler.timeout == 10


def test_a_silent_connection_is_closed_by_the_server_instead_of_held_open(monkeypatch):
    handler = health.make_handler(health.BotStatus())
    monkeypatch.setattr(handler, "timeout", 0.3)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        client = socket.create_connection(server.server_address, timeout=3)
        client.settimeout(3)
        started = time.monotonic()
        assert client.recv(10) == b""                       # the server hung up on the idle client
        assert time.monotonic() - started < 2
        client.close()
    finally:
        server.shutdown()


# =============================================================================== SA-016 e: rate limiter bound

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_the_limiter_defaults():
    limiter = TokenBucketLimiter()
    assert limiter.max_tracked == 20000 and limiter.purge_interval == 30.0


def test_the_purge_runs_at_most_once_per_interval_not_on_every_new_sender():
    clock = Clock()
    limiter = TokenBucketLimiter(capacity=1, refill_per_second=1, clock=clock, max_tracked=100, purge_interval=30.0)
    purges = []
    original = limiter._purge
    limiter._purge = lambda now: (purges.append(now), original(now))[1]
    for key in range(50):
        limiter.check(key)
    assert len(purges) == 1                                  # not 50
    clock.now += 31
    limiter.check("later")
    assert len(purges) == 2


def test_at_the_cap_a_new_sender_is_dropped_silently_and_not_remembered():
    clock = Clock()
    limiter = TokenBucketLimiter(capacity=5, refill_per_second=0.001, clock=clock, max_tracked=3, purge_interval=30.0)
    for key in (1, 2, 3):
        assert limiter.check(key) == "allow"
    assert limiter.check(4) == "drop"
    assert 4 not in limiter._state and len(limiter._state) == 3


def test_a_known_sender_is_still_served_at_the_cap():
    limiter = TokenBucketLimiter(capacity=5, refill_per_second=0.001, clock=Clock(), max_tracked=2, purge_interval=30.0)
    limiter.check(1)
    limiter.check(2)
    assert limiter.check(1) == "allow"


def test_space_frees_up_after_senders_recover():
    clock = Clock()
    limiter = TokenBucketLimiter(capacity=1, refill_per_second=1, clock=clock, max_tracked=2, purge_interval=30.0)
    limiter.check(1)
    limiter.check(2)
    assert limiter.check(3) == "drop"
    clock.now += 40                                          # both are full again and the purge is due
    assert limiter.check(3) == "allow"


def test_protected_senders_are_always_admitted_at_the_cap():
    limiter = TokenBucketLimiter(capacity=5, refill_per_second=0.001, clock=Clock(), max_tracked=1,
                                 purge_interval=30.0, protected=[999])
    assert limiter.check(1) == "allow"
    assert limiter.check(2) == "drop"
    assert limiter.check(999) == "allow"


def test_a_limited_sender_is_never_reset_by_the_purge():
    clock = Clock()
    limiter = TokenBucketLimiter(capacity=1, refill_per_second=0.001, warn_cooldown=0, clock=clock, max_tracked=10, purge_interval=1)
    assert limiter.check("a") == "allow"
    assert limiter.check("a") != "allow"                     # now limited
    clock.now += 5
    for key in range(5):
        limiter.check(key)                                   # triggers purges
    assert limiter.check("a") != "allow"


def test_build_application_protects_the_admins_in_the_limiter(monkeypatch):
    monkeypatch.setenv("ADMIN_TELEGRAM_USER_IDS", "11, 22")
    application = bot.build_application("123:ABC", RULES)
    assert application.bot_data["limiter"]._protected == frozenset({11, 22})


# =============================================================================== SA-016 f: per-user state

def test_a_finished_add_drops_the_remembered_user_dict():
    dropped = []
    context = SimpleNamespace(application=SimpleNamespace(drop_user_data=dropped.append), user_data={})
    bot.forget_user_data(context, 42)
    assert dropped == [42]


def test_forgetting_user_data_is_harmless_without_the_ptb_method():
    bot.forget_user_data(SimpleNamespace(application=SimpleNamespace(), user_data={}), 42)


# =============================================================================== SA-015: sign-up and deletion edges

class AuthError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code, self.message = code, message


class Result:
    def __init__(self, data=None, count=None):
        self.data, self.count = data, count


class Boom(Exception):
    pass


class FakeAdminAuth:
    def __init__(self, world):
        self.world = world

    def create_user(self, attrs):
        self.world.calls.append(("create_user", attrs["email"]))
        if self.world.create_error:
            raise self.world.create_error
        return SimpleNamespace(user=SimpleNamespace(id="auth-new"))

    def list_users(self, page=1, per_page=50):
        self.world.calls.append(("list_users", page, per_page))
        return self.world.pages.get(page, [])

    def delete_user(self, user_id):
        self.world.calls.append(("delete_user", user_id))
        if self.world.delete_errors:
            raise self.world.delete_errors.pop(0)


class FakeQuery:
    def __init__(self, world, name):
        self.world, self.name, self.ops = world, name, []

    def __getattr__(self, op):
        def method(*args, **kwargs):
            self.ops.append((op, args, kwargs))
            return self
        return method

    def execute(self):
        self.world.table_calls.append((self.name, self.ops))
        if self.world.insert_error and any(op == "insert" for op, _, _ in self.ops):
            raise self.world.insert_error
        response = self.world.responses.pop(0) if self.world.responses else Result([])
        if isinstance(response, Exception):
            raise response
        return response


class World:
    def __init__(self):
        self.calls, self.table_calls = [], []
        self.create_error = self.insert_error = None
        self.delete_errors, self.pages, self.responses = [], {}, []
        self.auth = SimpleNamespace(admin=FakeAdminAuth(self))

    def table(self, name):
        return FakeQuery(self, name)


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(database, "supabase", w)
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(database, "get_user", lambda telegram_id: None)
    return w


def inserted_row(world):
    for name, ops in world.table_calls:
        for op, args, _ in ops:
            if op == "insert":
                return args[0]
    return None


def auth_user(uid, email):
    return SimpleNamespace(id=uid, email=email)


def test_a_fresh_signup_creates_the_auth_user_and_the_row(world):
    world.responses = [Result([{"id": "auth-new", "telegram_user_id": 42}])]
    user = database.create_user(42, "tg42")
    assert user["id"] == "auth-new" and inserted_row(world)["id"] == "auth-new"
    assert [c[0] for c in world.calls] == ["create_user"]


def test_a_leftover_auth_user_is_reused_instead_of_failing_forever(world, capsys):
    world.create_error = AuthError("A user with this email address has already been registered", "email_exists")
    world.pages = {1: [auth_user("someone", "other@x.com"), auth_user("orphan-1", "TG42@scrollping.invalid")]}
    world.responses = [Result([{"id": "orphan-1", "telegram_user_id": 42}])]
    user = database.create_user(42, "tg42")
    assert user["id"] == "orphan-1" and inserted_row(world)["id"] == "orphan-1"
    assert ("delete_user", "orphan-1") not in world.calls
    assert "reusing a leftover auth user" in capsys.readouterr().out


def test_the_leftover_is_found_on_a_later_page(world, monkeypatch):
    monkeypatch.setattr(database, "AUTH_LIST_PAGE_SIZE", 2)
    world.create_error = AuthError("exists", "email_exists")
    world.pages = {1: [auth_user("a", "a@x.com"), auth_user("b", "b@x.com")],
                   2: [auth_user("orphan-9", "tg42@scrollping.invalid")]}
    world.responses = [Result([{"id": "orphan-9"}])]
    assert database.create_user(42, "tg42")["id"] == "orphan-9"
    assert [c[1] for c in world.calls if c[0] == "list_users"] == [1, 2]


def test_a_real_existing_account_is_returned_as_is(world, monkeypatch):
    world.create_error = AuthError("exists", "email_exists")
    world.pages = {1: [auth_user("auth-7", "tg42@scrollping.invalid")]}
    monkeypatch.setattr(database, "get_user", lambda telegram_id: {"id": "auth-7", "telegram_user_id": 42})
    assert database.create_user(42, "tg42")["id"] == "auth-7"
    assert inserted_row(world) is None


def test_email_exists_but_no_auth_user_found_raises_the_original_error(world):
    world.create_error = AuthError("exists", "email_exists")
    world.pages = {1: [auth_user("a", "a@x.com")]}
    with pytest.raises(AuthError):
        database.create_user(42, "tg42")


def test_the_search_for_a_leftover_stops_at_the_page_cap(world, monkeypatch):
    monkeypatch.setattr(database, "AUTH_LIST_PAGE_SIZE", 1)
    monkeypatch.setattr(database, "AUTH_LIST_MAX_PAGES", 2)
    world.create_error = AuthError("exists", "email_exists")
    world.pages = {1: [auth_user("a", "a@x.com")], 2: [auth_user("b", "b@x.com")], 3: [auth_user("o", "tg42@scrollping.invalid")]}
    with pytest.raises(AuthError):
        database.create_user(42, "tg42")
    assert [c[1] for c in world.calls if c[0] == "list_users"] == [1, 2]


def test_any_other_auth_error_is_raised_without_searching(world):
    world.create_error = AuthError("auth down", "unexpected_failure")
    with pytest.raises(AuthError):
        database.create_user(42, "tg42")
    assert not any(c[0] == "list_users" for c in world.calls)


@pytest.mark.parametrize("error, expected", [
    (AuthError("x", "email_exists"), True),
    (AuthError("A user with this email address has already been registered"), True),
    (RuntimeError("Email already registered"), True),
    (AuthError("rate limited", "over_request_rate_limit"), False),
    (RuntimeError("boom"), False),
])
def test_is_email_exists(error, expected):
    assert database._is_email_exists(error) is expected


def test_a_failed_insert_deletes_the_new_auth_user_and_retries_the_cleanup(world):
    world.insert_error = Boom("insert failed")
    world.delete_errors = [Boom("net"), Boom("net")]                  # fails twice, the third try works
    with pytest.raises(Boom, match="insert failed"):
        database.create_user(42, "tg42")
    assert [c for c in world.calls if c[0] == "delete_user"] == [("delete_user", "auth-new")] * 3


def test_when_cleanup_never_works_the_error_is_still_the_inserts_and_the_message_is_safe(world, capsys):
    world.insert_error = Boom("insert failed")
    world.delete_errors = [Boom(f"x {UUID}")] * 3
    with pytest.raises(Boom, match="insert failed"):
        database.create_user(42, "tg42")
    out = capsys.readouterr().out
    assert "could not delete the orphan auth user" in out and UUID not in out and "auth-new" not in out


def test_a_failed_insert_on_a_reused_auth_user_does_not_delete_it(world):
    world.create_error = AuthError("exists", "email_exists")
    world.pages = {1: [auth_user("orphan-1", "tg42@scrollping.invalid")]}
    world.insert_error = Boom("insert failed")
    with pytest.raises(Boom):
        database.create_user(42, "tg42")
    assert not any(c[0] == "delete_user" for c in world.calls)


def test_a_unique_violation_returns_the_existing_user(world, monkeypatch):
    world.insert_error = Boom("duplicate key value violates unique constraint 23505")
    state = {"n": 0}

    def get_user(telegram_id):
        state["n"] += 1
        return {"id": "auth-1"} if state["n"] >= 1 else None
    monkeypatch.setattr(database, "get_user", get_user)
    monkeypatch.setattr(database, "_is_unique_violation", lambda e: True)
    assert database.create_user(42, "tg42")["id"] == "auth-1"


# ---- verified deletion

def clean_counts(n=len(database.USER_DATA_TABLES)):
    return [Result([], count=0) for _ in range(n)]


def test_a_clean_deletion_is_verified_against_every_table(world):
    world.responses = clean_counts()
    assert database.delete_user_account("u-1") is True
    assert ("delete_user", "u-1") in world.calls
    checked = [(name, ops) for name, ops in world.table_calls]
    assert [name for name, _ in checked] == [t for t, _ in database.USER_DATA_TABLES]
    for (name, ops), (table, column) in zip(checked, database.USER_DATA_TABLES):
        assert ("eq", (column, "u-1"), {}) in ops


def test_the_tables_checked_are_the_tables_that_reference_users():
    names = {t for t, _ in database.USER_DATA_TABLES}
    assert names == {"users", "user_subscriptions", "user_site_tiers", "pending_notifications"}
    sql = (ROOT / "docs/migrations/schema_checks.sql").read_text(encoding="utf-8")
    for name in names - {"users"}:
        assert name in sql


def test_rows_left_after_deletion_raise_and_name_only_the_tables(world, capsys):
    world.responses = [Result([], count=0), Result([{"id": "s1"}], count=2), Result([], count=0), Result([], count=1)]
    with pytest.raises(RuntimeError, match="not fully deleted"):
        database.delete_user_account("u-1")
    out = capsys.readouterr().out
    assert "2 table(s)" in out and "user_subscriptions" in out and "pending_notifications" in out
    assert "u-1" not in out


def test_rows_are_counted_from_data_when_the_api_gives_no_count(world):
    world.responses = [Result([], count=0), Result([{"id": "s1"}], count=None), Result([], count=0), Result([], count=0)]
    with pytest.raises(RuntimeError):
        database.delete_user_account("u-1")


def test_a_table_that_cannot_be_read_does_not_fail_a_deleted_account(world):
    world.responses = [Boom("x")] * 4
    assert database.delete_user_account("u-1") is True


def test_the_delete_itself_failing_is_not_swallowed(world):
    world.delete_errors = [Boom("auth down")]
    with pytest.raises(Boom):
        database.delete_user_account("u-1")
    assert world.table_calls == []


# ---- leftover auth accounts

def test_count_orphan_auth_users_counts_only_placeholder_accounts_without_a_row(world):
    world.responses = [Result([{"id": "a"}, {"id": "b"}])]
    world.pages = {1: [auth_user("a", "tg1@scrollping.invalid"), auth_user("c", "tg2@scrollping.invalid"),
                       auth_user("d", "someone@real.com"), auth_user("e", None), auth_user("b", "tg3@scrollping.invalid")]}
    assert database.count_orphan_auth_users() == 1


def test_count_orphan_auth_users_zero_and_failure(world):
    world.responses = [Result([{"id": "a"}])]
    world.pages = {1: [auth_user("a", "tg1@scrollping.invalid")]}
    assert database.count_orphan_auth_users() == 0
    world.responses = [Boom("x"), Boom("x")]
    assert database.count_orphan_auth_users() is None


# ---- schema_checks.sql

def sql_statements_without_comments(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))


def test_schema_checks_is_read_only():
    code = sql_statements_without_comments("docs/migrations/schema_checks.sql").lower()
    for word in ("insert ", "update ", "delete ", "drop ", "alter ", "truncate ", "create ", "grant ", "revoke "):
        assert word not in code, word
    assert code.strip().startswith("select")


# =============================================================================== SA-007: privacy note and no stored names

def welcome_text(monkeypatch):
    class Message:
        replies = []

        async def reply_text(self, text, reply_markup=None):
            self.replies.append(text)
    message = Message()
    message.replies = []
    update = SimpleNamespace(effective_user=SimpleNamespace(id=7, username="hrithik", first_name="Hrithik"),
                             effective_message=message)
    context = SimpleNamespace(args=[], application=SimpleNamespace(bot_data={"rules": RULES}))
    monkeypatch.setattr(bot.database, "register_user",
                        lambda tid, name, code=None: database.Registration("created", {"id": "u", "status": "active"}))
    import asyncio
    asyncio.run(bot.cmd_start(update, context))
    return message.replies[0], update


def test_the_welcome_and_help_carry_the_privacy_note(monkeypatch):
    text, _ = welcome_text(monkeypatch)
    assert bot.privacy_note() in text
    help_message = SimpleNamespace(replies=[])

    async def reply_text(text, reply_markup=None):
        help_message.replies.append(text)
    help_message.reply_text = reply_text
    import asyncio
    update = SimpleNamespace(effective_user=SimpleNamespace(id=7), effective_message=help_message)
    asyncio.run(bot.cmd_help(update, SimpleNamespace(application=SimpleNamespace(bot_data={"rules": RULES}))))
    assert bot.privacy_note() in help_message.replies[0]


def test_the_privacy_note_says_what_is_stored_what_is_not_and_who_to_ask():
    note = bot.privacy_note()
    for must in ("Telegram id", "novels you follow", "do not store your name", "/stop deletes everything",
                 "about a day", "banned", bot.CONTACT_EMAIL):
        assert must in note, must
    assert len(note) < 1000


def test_the_new_user_is_stored_under_a_label_not_a_name(monkeypatch):
    _, update = welcome_text(monkeypatch)
    assert bot.display_name(update.effective_user) == "tg7"


def test_the_contact_address_is_set_in_one_place_and_matches_the_public_note():
    source = (ROOT / "src/bot.py").read_text(encoding="utf-8")
    assert len(re.findall(r"^CONTACT_EMAIL = ", source, re.M)) == 1
    assert "PLACEHOLDER" in source.split("CONTACT_EMAIL = ")[0][-300:]
    privacy = (ROOT / "docs/privacy.md").read_text(encoding="utf-8")
    assert bot.CONTACT_EMAIL in privacy, "docs/privacy.md must show the same address as src/bot.py"


def test_the_public_privacy_text_matches_the_in_bot_claims():
    privacy = (ROOT / "docs/privacy.md").read_text(encoding="utf-8")
    for must in ("Telegram id", "novels you follow", "/stop", "about a day", "banned"):
        assert must in privacy, must


# =============================================================================== SA-016 / SA-017: files and public docs

def test_the_dev_image_does_not_run_as_root():
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^USER\s+(?!root)\S+", docker, re.M)
    assert "useradd" in docker
    assert docker.index("pip install") < docker.index("USER ")          # packages are installed as root, then drop


def test_gitignore_blocks_every_env_file_except_the_example():
    lines = [l.strip() for l in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]
    assert ".env" in lines and ".env.*" in lines and "!.env.example" in lines
    assert lines.index(".env.*") < lines.index("!.env.example")


def public_docs():
    files = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
    return {f.name if f.parent.name == "docs" else "README.md (root)": f.read_text(encoding="utf-8") for f in files}


def test_no_public_doc_still_says_the_follow_cap_lives_only_in_code():
    for name, text in public_docs().items():
        assert "not by a database trigger" not in text, name
        assert "checked in code" not in text.lower() or "trigger" in text.lower(), name


def test_the_public_docs_do_not_list_open_security_items():
    banned_phrases = ("open item", "squat", "not yet protected", "anyone can insert", "no rate limit", "unauthenticated write")
    for name, text in public_docs().items():
        lowered = text.lower()
        for phrase in banned_phrases:
            assert phrase not in lowered, (name, phrase)


def test_the_schema_doc_describes_the_fixed_state_of_access():
    text = public_docs()["schema.md"]
    assert "Access control" in text
    assert "closed to `anon` and `authenticated`" in text or "closed to anon and authenticated" in text
    assert "junk rows" not in text


def test_the_public_docs_name_the_new_hardening_modules():
    docs = "\n".join(public_docs().values())
    for name in ("safelog", "SCROLLPING_DEBUG", "schema_checks.sql", "same_site_url"):
        assert name in docs, name
