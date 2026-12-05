import os

# database.py raises at import time if these are missing, and `import main` imports database.
# Dummy values are enough: tests never hit the network (everything external is faked).
os.environ.setdefault("SUPABASE_URL", "https://dummy-project.supabase.co")
os.environ.setdefault("SUPABASE_PUBLISHABLE_KEY", "dummy-publishable-key")
os.environ.setdefault("SUPABASE_SECRET_KEY", "dummy-secret-key")
os.environ.setdefault("PTB_TIMEDELTA", "1")
# A real ADMIN_TELEGRAM_USER_IDS in a developer's .env must never make a test send an admin message.
# (load_dotenv does not override a variable that is already set, even to an empty string.)
os.environ.setdefault("ADMIN_TELEGRAM_USER_IDS", "")


import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "live_admin_state: do not replace database.sending_paused_state / get_user_counts with defaults")


@pytest.fixture(autouse=True)
def _no_live_admin_state(request, monkeypatch):
    """main.run() and dispatch_queue() read the sending switch and the user counts from the database. Tests that are not
    about them get the plain defaults (sending on, no counts), so they never reach for a database that is not there.
    The tests that exercise the real functions carry the live_admin_state marker."""
    monkeypatch.delenv("HEARTBEAT_URL", raising=False)       # a local .env must never make a test ping a real monitor
    if request.node.get_closest_marker("live_admin_state"):
        return
    from src import database
    monkeypatch.setattr(database, "sending_paused_state", lambda: False)
    monkeypatch.setattr(database, "get_user_counts", lambda: None)
    monkeypatch.setattr(database, "novel_counts_by_site", lambda: None)
