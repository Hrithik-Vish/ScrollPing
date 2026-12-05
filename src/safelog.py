"""safelog.py - what the scraper and the bot may write into logs (SA-010, SA-019).

GitHub Actions logs of a public repository are readable by anyone, and Render's logs are only as private as the
account. A database error can carry row ids, a library error can carry a URL, and a URL can carry a bot token. So:

  * safe_error(e)      the error class plus a short message with ids, numbers, URLs, emails, tokens and keys masked
  * log_failure(...)   one line with the class and WHERE it happened (file, line, function). The full traceback is
                       printed only when SCROLLPING_DEBUG is 1/true/yes, and even then it is masked first
  * RedactingFilter    a logging filter for the bot: masks the message, its arguments and the traceback

Masking is a safety net, not a licence to print anything: the code still prints counts and error classes first.
Nothing here ever raises: a log line must not be able to break a run.
"""

import logging
import os
import re
import traceback
from pathlib import Path

DEBUG_ENV = "SCROLLPING_DEBUG"
MAX_MESSAGE = 80

# Order matters: secrets first, so that the broader patterns below cannot leave a half-masked token behind.
_PATTERNS = (
    (re.compile(r"\bbot\d{5,}:[A-Za-z0-9_-]{20,}"), "<bot-token>"),
    (re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{30,}"), "<bot-token>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "<jwt>"),
    (re.compile(r"\bsb_(?:secret|publishable)_[A-Za-z0-9_-]{8,}"), "<api-key>"),
    (re.compile(r"https?://\S+"), "<url>"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<id>"),
    (re.compile(r"\b\d{7,}\b"), "<number>"),
)


def debug_enabled():
    return os.environ.get(DEBUG_ENV, "").strip().lower() in ("1", "true", "yes")


def redact(text):
    """The text with bot tokens, API keys, URLs, emails, UUIDs and long numbers (Telegram ids) masked."""
    try:
        result = str(text)
        for pattern, replacement in _PATTERNS:
            result = pattern.sub(replacement, result)
        return result
    except Exception:
        return "<unprintable>"


def safe_error(error, limit=MAX_MESSAGE):
    """'ClassName: short masked message', or just the class name when there is no message."""
    name = type(error).__name__
    try:
        message = redact(" ".join(str(error).split()))[:limit]
    except Exception:
        message = ""
    return f"{name}: {message}" if message else name


def _where(error):
    """The innermost frame as 'dir/file.py:123 in function', which says where without saying what."""
    try:
        frames = traceback.extract_tb(error.__traceback__)
        if not frames:
            return None
        frame = frames[-1]
        short = "/".join(Path(frame.filename).parts[-2:])
        return f"{short}:{frame.lineno} in {frame.name}"
    except Exception:
        return None


def log_failure(label, error):
    """Print one line for an unexpected failure. With SCROLLPING_DEBUG on, also the masked full traceback."""
    where = _where(error)
    print(f"{label}: {type(error).__name__}" + (f" at {where}" if where else ""))
    if debug_enabled():
        try:
            print(redact("".join(traceback.format_exception(type(error), error, error.__traceback__))))
        except Exception:
            pass


class RedactingFilter(logging.Filter):
    """Masks secrets in a log record: the message with its arguments, and the traceback text."""

    def filter(self, record):
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
            if record.exc_info and not record.exc_text:
                record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))
            elif record.exc_text:
                record.exc_text = redact(record.exc_text)
        except Exception:
            pass
        return True


def install_redaction(logger=None):
    """Put the filter on every handler of the logger (the root logger by default). Safe to call twice."""
    logger = logger or logging.getLogger()
    for handler in logger.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
