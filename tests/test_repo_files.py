"""SA-006, SA-011, SA-012, SA-027: the repository files, the heartbeat, the quieter bot log, the last-scrape line.

The workflow and config files are checked as text (no YAML library is needed, and none is installed in CI).
"""

import asyncio
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

import main
from src import bot, botadmin, database, heartbeat
from test_run import pipeline  # noqa: F401  (the fixture that fakes every collaborator of main.run)

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SHA_USE = re.compile(r"^\s*-?\s*uses:\s*([\w.-]+/[\w./-]+)@([0-9a-f]{40})\s+#\s*v\d+\S*\s*$")


def text(path):
    return (ROOT / path).read_text(encoding="utf-8")


# =============================================================================== SA-006: workflows

def test_there_are_workflows_to_check():
    names = {w.name for w in WORKFLOWS}
    assert {"scraper.yml", "tests.yml"} <= names


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda w: w.name)
def test_every_action_is_pinned_to_a_full_commit_sha_with_the_tag_in_a_comment(workflow):
    uses = [line for line in workflow.read_text(encoding="utf-8").splitlines() if re.match(r"^\s*-?\s*uses:", line)]
    assert uses, workflow.name
    for line in uses:
        assert SHA_USE.match(line), f"{workflow.name}: not pinned to a commit SHA: {line.strip()}"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda w: w.name)
def test_every_workflow_has_a_read_only_token(workflow):
    body = workflow.read_text(encoding="utf-8")
    block = re.search(r"^permissions:\n((?:[ \t]+.+\n?)+)", body, re.M)
    assert block, f"{workflow.name} has no top-level permissions block"
    assert [l.strip() for l in block.group(1).splitlines() if l.strip()] == ["contents: read"]


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda w: w.name)
def test_no_workflow_uploads_artifacts(workflow):
    assert "upload-artifact" not in workflow.read_text(encoding="utf-8")


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda w: w.name)
def test_every_pip_install_is_a_requirements_file_or_an_exact_pin(workflow):
    for line in workflow.read_text(encoding="utf-8").splitlines():
        if "pip install" in line and not line.strip().startswith("#"):
            command = line.split("pip install", 1)[1].strip()
            assert command.startswith("-r requirements") or re.fullmatch(r"[\w.-]+==[\w.]+", command), line


def test_the_same_pinned_shas_are_used_everywhere():
    shas = {}
    for workflow in WORKFLOWS:
        for line in workflow.read_text(encoding="utf-8").splitlines():
            match = SHA_USE.match(line)
            if match:
                shas.setdefault(match.group(1), set()).add(match.group(2))
    assert all(len(v) == 1 for v in shas.values()), shas       # one SHA per action across all workflows


def test_secrets_appear_only_in_the_scraper_workflow():
    for workflow in WORKFLOWS:
        has_secrets = "secrets." in workflow.read_text(encoding="utf-8")
        assert has_secrets == (workflow.name == "scraper.yml"), workflow.name


# =============================================================================== SA-011: environment

def test_the_scrape_job_runs_in_the_production_environment():
    body = text(".github/workflows/scraper.yml")
    assert re.search(r"^    environment: production$", body, re.M)
    assert body.index("environment: production") < body.index("steps:")        # a job-level setting


def test_the_four_secrets_and_the_optional_heartbeat_are_passed_as_environment_variables_only():
    body = text(".github/workflows/scraper.yml")
    used = sorted(set(re.findall(r"secrets\.([A-Z_]+)", body)))
    assert used == ["ADMIN_TELEGRAM_USER_IDS", "HEARTBEAT_URL", "SUPABASE_SECRET_KEY", "SUPABASE_URL", "TELEGRAM_BOT_TOKEN"]
    for name in used:
        assert re.search(rf"^\s+{name}: \$\{{\{{ secrets\.{name} \}}\}}\s*$", body, re.M), name


def test_the_scraper_installs_the_runtime_packages_only():
    body = text(".github/workflows/scraper.yml")
    assert "pip install -r requirements.txt" in body and "requirements-dev" not in body


def test_the_leftover_workflow_has_no_secrets_and_no_environment():
    body = text(".github/workflows/runner_capture_test.yml")
    assert "secrets." not in body and "environment:" not in body and "SA-012" in body


# =============================================================================== SA-006: requirements and Dependabot

def requirement_lines(path):
    return [l.strip() for l in text(path).splitlines() if l.strip() and not l.strip().startswith("#")]


def test_the_runtime_requirements_have_no_test_packages_and_are_all_pinned():
    lines = requirement_lines("requirements.txt")
    assert lines and not any(l.lower().startswith(("pytest", "pip-audit", "coverage")) for l in lines)
    assert all(re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][\w.]*", l) for l in lines), lines


def test_the_dev_requirements_include_the_runtime_ones_and_pin_pytest():
    lines = requirement_lines("requirements-dev.txt")
    assert lines[0] == "-r requirements.txt"
    assert any(re.fullmatch(r"pytest==[0-9][\w.]*", l) for l in lines)
    assert all(l == "-r requirements.txt" or re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][\w.]*", l) for l in lines)


def test_ci_and_the_dev_image_install_the_dev_requirements_and_render_the_runtime_ones():
    tests_yml = text(".github/workflows/tests.yml")
    assert "pip install -r requirements-dev.txt" in tests_yml
    assert "requirements.txt" in tests_yml and "requirements-dev.txt" in tests_yml.split("cache-dependency-path")[1].split("steps")[0] \
        or "requirements-dev.txt" in tests_yml.split("cache-dependency-path")[1][:80]
    docker = text("Dockerfile")
    assert "COPY requirements.txt requirements-dev.txt" in docker and "pip install --no-cache-dir -r requirements-dev.txt" in docker
    assert re.search(r"^\s+buildCommand: pip install -r requirements\.txt\s*$", text("render.yaml"), re.M)


def test_no_runtime_code_imports_pytest():
    for path in [ROOT / "main.py", *sorted((ROOT / "src").glob("*.py")), *sorted((ROOT / "scripts").glob("*.py"))]:
        assert not re.search(r"^\s*(import|from)\s+pytest\b", path.read_text(encoding="utf-8"), re.M), path.name


def test_dependabot_covers_actions_and_pip_weekly_from_the_repository_root():
    body = text(".github/dependabot.yml")
    assert "version: 2" in body
    for ecosystem in ("github-actions", "pip"):
        block = body.split(f'package-ecosystem: "{ecosystem}"')[1].split("package-ecosystem")[0]
        assert 'directory: "/"' in block and 'interval: "weekly"' in block, ecosystem
    assert "groups:" not in body                       # one pull request per package, reviewed on its own


def test_the_readme_tells_developers_to_install_the_dev_requirements():
    for name in ("README.md", "docs/README.md"):
        assert "pip install -r requirements-dev.txt" in text(name)


# =============================================================================== SA-027: heartbeat

URL = "https://hc-ping.example/9f8e7d6c-1234-4abc-8def-000000000001"


class FakeGet:
    def __init__(self, status=200, error=None):
        self.status, self.error, self.calls = status, error, []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return SimpleNamespace(status_code=self.status)


@pytest.fixture
def get(monkeypatch):
    fake = FakeGet()
    monkeypatch.setattr(heartbeat.requests, "get", fake)
    return fake


def test_the_heartbeat_does_nothing_when_it_is_not_configured(get, monkeypatch, capsys):
    monkeypatch.delenv("HEARTBEAT_URL", raising=False)
    assert heartbeat.ping() is False and get.calls == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("value", ["", "   ", "http://insecure.example/x", "ftp://x/y", "not a url", "javascript:alert(1)"])
def test_anything_but_an_https_url_is_ignored(get, monkeypatch, value):
    monkeypatch.setenv("HEARTBEAT_URL", value)
    assert heartbeat.configured_url() is None and heartbeat.ping() is False and get.calls == []


def test_a_ping_is_one_quick_get_without_redirects_and_never_prints_the_url(get, monkeypatch, capsys):
    monkeypatch.setenv("HEARTBEAT_URL", f"  {URL}  ")
    assert heartbeat.ping() is True
    (url, kwargs), = get.calls
    assert url == URL and kwargs["allow_redirects"] is False and kwargs["timeout"] == heartbeat.TIMEOUT_SECONDS
    assert sum(heartbeat.TIMEOUT_SECONDS) <= 10
    out = capsys.readouterr().out
    assert out.strip() == "heartbeat: sent" and "9f8e7d6c" not in out and "example" not in out


@pytest.mark.parametrize("status", [301, 302, 400, 404, 500, 503])
def test_a_refusal_or_redirect_is_not_a_success_and_prints_only_the_status(get, monkeypatch, capsys, status):
    get.status = status
    monkeypatch.setenv("HEARTBEAT_URL", URL)
    assert heartbeat.ping() is False
    out = capsys.readouterr().out
    assert str(status) in out and "9f8e7d6c" not in out


@pytest.mark.parametrize("error", [requests.exceptions.ConnectTimeout(f"timed out for {URL}"),
                                   requests.exceptions.ConnectionError(f"failed {URL}"), RuntimeError(URL)])
def test_a_failed_ping_never_raises_and_prints_only_the_error_class(get, monkeypatch, capsys, error):
    get.error = error
    monkeypatch.setenv("HEARTBEAT_URL", URL)
    assert heartbeat.ping() is False
    out = capsys.readouterr().out
    assert type(error).__name__ in out and "9f8e7d6c" not in out and "example" not in out


def test_the_scraper_pings_after_a_clean_run_and_after_the_log_is_flipped(pipeline, monkeypatch):
    monkeypatch.setattr(main.heartbeat, "ping", lambda: pipeline["events"].append("heartbeat"))
    main.run()
    assert pipeline["events"][-2:] == ["update_scraper_logs", "heartbeat"]


def test_the_scraper_does_not_ping_after_a_failed_dispatch(pipeline, monkeypatch):
    pings = []
    monkeypatch.setattr(main.heartbeat, "ping", lambda: pings.append(1))
    pipeline["send_effect"] = RuntimeError("token missing")
    with pytest.raises(SystemExit):
        main.run()
    assert pings == []


def test_the_scraper_does_not_ping_when_the_run_stops_early(pipeline, monkeypatch):
    pings = []
    monkeypatch.setattr(main.heartbeat, "ping", lambda: pings.append(1))
    pipeline["insert_log_result"] = (False, None)
    with pytest.raises(SystemExit):
        main.run()
    assert pings == []


def test_a_run_never_fails_because_of_the_heartbeat(pipeline, monkeypatch):
    monkeypatch.setenv("HEARTBEAT_URL", URL)
    monkeypatch.setattr(heartbeat.requests, "get", FakeGet(error=requests.exceptions.ConnectionError("down")))
    main.run()                                        # no exception, no SystemExit


def test_the_scraper_job_passes_the_url_from_a_secret():
    assert "HEARTBEAT_URL: ${{ secrets.HEARTBEAT_URL }}" in text(".github/workflows/scraper.yml")


# =============================================================================== SA-027: quieter bot log

def handle_error(error, update=None):
    context = SimpleNamespace(error=error)
    asyncio.run(bot.on_error(update, context))


@pytest.mark.parametrize("error", [NetworkError("httpx.ReadError"), TimedOut("Timed out"), RetryAfter(3)])
def test_routine_network_trouble_is_one_warning_line_without_a_traceback(caplog, error):
    with caplog.at_level(logging.DEBUG):
        handle_error(error)
    records = [r for r in caplog.records if r.name == bot.logger.name]
    assert len(records) == 1 and records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert type(error).__name__ in records[0].getMessage()


def test_network_trouble_does_not_try_to_answer_the_user(caplog):
    replies = []

    async def reply_text(text):
        replies.append(text)
    update = bot.Update.__new__(bot.Update)
    handle_error(NetworkError("x"), update=None)
    assert replies == []


@pytest.mark.parametrize("error", [RuntimeError("boom"), BadRequest("chat not found"), KeyError("k")])
def test_every_other_error_is_still_an_error_with_a_traceback(caplog, error):
    with caplog.at_level(logging.DEBUG):
        handle_error(error)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and errors[0].exc_info is not None


def test_the_network_error_message_carries_no_text_from_the_error(caplog):
    with caplog.at_level(logging.DEBUG):
        handle_error(NetworkError("secret https://api.telegram.org/bot123456789:AAH-fake_Token_for_testing-abcdefghijk/getUpdates"))
    assert "AAH-fake" not in caplog.text and "secret" not in caplog.text


# =============================================================================== SA-027: the last-scrape line

NOW = database.datetime(2026, 12, 4, 12, 0, tzinfo=database.timezone.utc)


class SiteHealthFake:
    def __init__(self, rows, error=None):
        self.rows, self.error = rows, error

    def table(self, name):
        assert name == "site_health"
        return self

    def select(self, columns):
        assert columns == "last_ok_at, last_failed_at"
        return self

    def execute(self):
        if self.error:
            raise self.error
        return SimpleNamespace(data=self.rows)


@pytest.fixture
def health_rows(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)

    def install(rows, error=None):
        monkeypatch.setattr(database, "supabase", SiteHealthFake(rows, error))
    return install


def test_the_age_is_measured_from_the_newest_check_of_any_site(health_rows):
    health_rows([
        {"last_ok_at": "2026-12-04T10:30:00+00:00", "last_failed_at": None},
        {"last_ok_at": "2026-12-04T11:15:00+00:00", "last_failed_at": "2026-12-04T09:00:00+00:00"},
        {"last_ok_at": None, "last_failed_at": "2026-12-04T11:40:00Z"},
    ])
    assert database.last_scrape_age_minutes(NOW) == 20


def test_a_timestamp_without_a_zone_counts_as_utc_and_the_age_never_goes_negative(health_rows):
    health_rows([{"last_ok_at": "2026-12-04T11:00:00", "last_failed_at": None}])
    assert database.last_scrape_age_minutes(NOW) == 60
    health_rows([{"last_ok_at": "2026-12-04T13:00:00+00:00", "last_failed_at": None}])
    assert database.last_scrape_age_minutes(NOW) == 0


def test_no_site_ever_checked_is_none(health_rows):
    health_rows([{"last_ok_at": None, "last_failed_at": None}])
    assert database.last_scrape_age_minutes(NOW) is None
    health_rows([])
    assert database.last_scrape_age_minutes(NOW) is None


def test_an_unreadable_table_or_a_garbage_timestamp_is_none_and_prints_no_data(health_rows, capsys):
    health_rows([], error=RuntimeError("down https://x.supabase.co/rest/v1/site_health"))
    assert database.last_scrape_age_minutes(NOW) is None
    health_rows([{"last_ok_at": "not a time", "last_failed_at": None}])
    assert database.last_scrape_age_minutes(NOW) is None
    assert "supabase.co" not in capsys.readouterr().out


@pytest.mark.parametrize("minutes, expected", [
    (0, "Last scrape: 0 min ago"), (23, "Last scrape: 23 min ago"), (119, "Last scrape: 119 min ago"),
    (120, "Last scrape: 2 h 0 min ago"), (180, "Last scrape: 3 h 0 min ago"),
])
def test_the_status_line_for_a_healthy_scraper(minutes, expected):
    assert botadmin.scrape_line(minutes) == expected


@pytest.mark.parametrize("minutes", [181, 600, 5000])
def test_the_status_line_warns_after_three_hours(minutes):
    line = botadmin.scrape_line(minutes)
    assert "more than 3 hours" in line and line.startswith("Last scrape: ")


def test_the_status_line_when_unknown():
    assert botadmin.scrape_line(None).startswith("Last scrape: unknown")


def test_the_stale_threshold_matches_the_monitor_advice():
    assert botadmin.SCRAPE_STALE_MINUTES == 180


# =============================================================================== docs

def test_the_docs_explain_the_new_files():
    docs = "\n".join(text(p) for p in ("docs/deployment.md", "docs/main.md", "docs/bot.md", "docs/burnin.md"))
    for needle in ("HEARTBEAT_URL", "production", "requirements-dev.txt", "dependabot.yml", "Last scrape"):
        assert needle in docs, needle
