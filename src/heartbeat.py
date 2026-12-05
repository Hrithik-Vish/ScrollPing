"""heartbeat.py - the dead-man's switch (SA-027).

The failure alerts and the daily digest are sent BY the scraper, so if the scraper stops running altogether (the
cron-job.org job disabled, GitHub's backup schedule switched off after 60 idle days) nothing would ever say so.
This module lets the scraper say "I finished a run" to a monitor that lives somewhere else and alerts YOU when the
message stops arriving (for example a free healthchecks.io check that expects one ping an hour with a grace period
of a few hours).

It is OFF by default: with HEARTBEAT_URL unset or not an https URL, ping() does nothing. The URL is a secret (it
usually contains the check's private id): it is read from the environment, never printed, never logged, and a failed
ping prints only the error class. A heartbeat problem can never fail a run.
"""

import os

import requests

ENV_NAME = "HEARTBEAT_URL"
TIMEOUT_SECONDS = (3, 5)          # connect, read: a slow monitor must not slow the scraper


def configured_url():
    """The heartbeat URL, or None when it is unset or not an https URL."""
    url = os.environ.get(ENV_NAME, "").strip()
    return url if url.lower().startswith("https://") else None


def ping():
    """Send one heartbeat. Returns True when the monitor accepted it, False otherwise (including 'not configured')."""
    url = configured_url()
    if url is None:
        return False
    try:
        response = requests.get(url, timeout=TIMEOUT_SECONDS, allow_redirects=False)
    except Exception as error:
        print(f"heartbeat: ping failed ({type(error).__name__})")
        return False
    if response.status_code >= 400 or 300 <= response.status_code < 400:
        print(f"heartbeat: the monitor answered with status {response.status_code}")
        return False
    print("heartbeat: sent")
    return True
