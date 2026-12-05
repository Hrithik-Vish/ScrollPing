# safelog.py: what may be written into logs

**Status:** done, covered by `tests/test_hardening.py`.

## Why
GitHub Actions logs of a public repository are readable by anyone, and a database error can carry row ids, a library error can carry a URL, and a URL can carry a bot token. So the scraper and the bot never print raw exception text.

## What it gives
- **`redact(text)`** masks bot tokens, Supabase keys (`sb_secret_...`, JWTs), URLs, emails (including the `tg<id>@scrollping.invalid` placeholders), UUIDs and long numbers (Telegram ids). Ordinary short numbers and words are left alone.
- **`safe_error(e)`** is `ClassName: short masked message` (80 characters at most), or just the class name. Every `print` of an exception in `main.py`, `database.py` and `telegramMessenger.py` uses it.
- **`log_failure(label, e)`** prints one line: the class and **where** it happened (file, line, function), never the message. With the environment variable **`SCROLLPING_DEBUG=1`** (or `true`/`yes`) it also prints the full traceback, masked. Leave it off in GitHub Actions; set it for one local run when you need the detail.
- **`RedactingFilter` / `install_redaction()`** mask the message, its arguments and the traceback of every log record on every handler. The bot installs it in `configure_logging`, as a safety net on top of the care taken at each call site.

Nothing in this module raises: a log line must not be able to break a run.

## Checked
python-telegram-bot 22.8 was driven against a local fake Telegram server through nine failures (invalid token, flood control, conflict, bad request, a 502 page, a read timeout, a dropped connection, a garbage reply); the bot token appeared in no message, traceback or log output.
