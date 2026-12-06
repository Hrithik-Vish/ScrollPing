# ScrollPing docs

Notes on each part of the project, written to be read in any order. The [project README](../README.md) has the overview, the feature list and the quick start; this folder goes one level deeper. Links like `[[main]]` inside the notes point to the note of that name.

**Developer setup in one line:** `pip install -r requirements-dev.txt` (the runtime packages plus pytest), then `python -m pytest`. The full setup is in the [README](../README.md#quick-start).

## Where to look

| I want to understand… | Read |
|---|---|
| What one scraper run does, step by step | [main](main.md) |
| How pages are fetched, and which errors are retried | [fetching](fetching.md) |
| How a page becomes chapter items, titles and lock state; the rules file | [parsing](parsing.md) |
| Who is alerted when (early access, tiers, due times) | [scheduling](scheduling.md) |
| How messages are built, split, sent and retried | [telegramMessenger](telegramMessenger.md) |
| The Telegram commands, registration control and `/admin` | [bot](bot.md) |
| How a pasted link becomes a site and a slug | [novel_links](novel_links.md) |
| The per-user and global rate limits | [ratelimiter](ratelimiter.md) |
| Admin alerts, the daily digest, site health | [admin](admin.md) |
| What may and may not be written to logs | [safelog](safelog.md) |
| The Supabase tables, functions, policies and cron jobs | [schema](schema.md), [database](database.md) |
| What the bot tells users about their data | [privacy](privacy.md) |
| Where and how it runs; rolling out and rolling back | [deployment](deployment.md), [release-process](release-process.md) |
| The live burn-in runbook | [burnin](burnin.md) |
| The test suite | [pytest](pytest.md) |

## SQL migrations

[`migrations/`](migrations) holds every migration with its rollback and its test script. Apply them in order, then run `grant_test.sql` and `schema_checks.sql` (an empty result means pass).

| File | What it adds |
|---|---|
| `001_v1_burnin.sql` | the delivery queue, site tiers, display titles, site health and the SQL functions |
| `002_raise_attempt_cap.sql` | raises the delivery attempt cap from 5 to 24 (only for databases that ran the first version of 001) |
| `003_subscription_rules.sql` | follow limits, per-user overrides, cleanup of never-seen novels |
| `004_lock_down_grants.sql` | removes every `anon` and `authenticated` privilege |
| `005_registration_controls.sql` | registration mode, user cap, ban list and re-registration cooldown |
