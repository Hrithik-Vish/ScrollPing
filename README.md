<div align="center">

# 📚 ScrollPing

**Never refresh a manga site again.**
ScrollPing watches manga, manhwa and novel aggregator sites and pings you on Telegram the moment a chapter you follow goes live.

[![tests](https://github.com/Hrithik-Vish/ScrollPing/actions/workflows/tests.yml/badge.svg)](https://github.com/Hrithik-Vish/ScrollPing/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![telegram](https://img.shields.io/badge/bot-@ScrollPingBot-26A5E4?logo=telegram&logoColor=white)
![database](https://img.shields.io/badge/database-Supabase-3ECF8E?logo=supabase&logoColor=white)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[How it works](#how-it-works) · [The bot](#the-bot) · [Sites](#supported-sites) · [Quick start](#quick-start) · [Docs](#documentation) · [Roadmap](#roadmap)

</div>

> **Status: nearly ready for public release.** The full pipeline (scrape → compare → queue → deliver) runs end to end on 5 of the 6 target sites, and the code has been through a 35-finding security audit. Everything runs on free tiers.

## Why I built this

ScrollPing is my first independent project outside coursework: an attempt to close the gap between academic exercises and a real, end-to-end system. It is a tool I wanted to exist, automated chapter alerts for the series I follow without checking a dozen sites by hand. Running entirely on free tiers is a deliberate constraint, and it shaped many of the decisions below.

## Highlights

| | |
|---|---|
| 🔔 **One tidy message per user** | All new chapters from a run arrive in one message, grouped by site. Long ones split into numbered chunks and only the first one makes a sound. |
| 🔒 **Early-access aware** | On asurascans, locked chapters are detected with their unlock time. Members hear straight away, everyone else when the chapter is free. Alerts carry a badge such as `🔒 free in ~5h`. |
| 🛡️ **Crash-safe delivery** | Alerts go into a database queue *before* anything is marked as seen, every send is acknowledged row by row, failures are retried, and a user who blocks the bot is paused automatically. |
| 🤖 **Self-service Telegram bot** | Sign up with `/start`, follow a series by pasting any link, manage everything through buttons. |
| 🩺 **Site health** | Every run records each site as `ok`, `degraded` or `failed`. Three failures in a row alert the admins, and a daily digest summarises sites and queue. |
| 🧱 **Hardened** | Private chats only, per-user rate limiting, follow limits enforced in the database, registration controls with a ban list, closed database permissions, logs that never contain secrets. |
| 🧪 **Heavily tested** | 1,623 automated tests plus SQL test scripts, run on every push. |
| 💸 **Free-tier friendly** | Batched queries, one message per user, short pauses between sends. |

## How it works

ScrollPing is two programs that share one Supabase database:

- **`main.py`, the scraper:** runs hourly on GitHub Actions, finds new chapters, queues alerts and delivers them.
- **`src/bot.py`, the Telegram bot:** an always-on process (Render free web service) where people sign up and manage what they follow.

```mermaid
flowchart LR
    A[cron-job.org<br/>hourly trigger] --> B[GitHub Actions<br/>main.py]
    B --> C[Fetch & parse<br/>5 sites]
    C --> D[(Supabase<br/>PostgreSQL)]
    D --> E[Delivery queue<br/>pending_notifications]
    E --> F[Telegram<br/>alerts]
    G[Telegram bot<br/>src/bot.py on Render] <--> D
    H([You]) <--> G
    F --> H
```

<details>
<summary><b>One scraper run, step by step</b> (details in <a href="docs/main.md"><code>docs/main.md</code></a>)</summary>

1. **Log gate:** insert a `scraper_logs` row (its status defaults to `fail`). If this insert fails, the run stops with exit code 1.
2. **Queue maintenance:** give back rows a dead run left half-sent, cancel rows whose subscription ended, expire rows more than 24 hours overdue.
3. **Load config:** fetch the tracked sites and load `site_parse_rules.json` once; problems in the rules file are printed.
4. **Per-site loop** (each site isolated): fetch the HTML (retrying temporary failures), parse it into chapter items with titles and lock state, compare with the novels the database knows, and return a result (`ok` / `degraded` / `failed` / `skipped`). Sites without rules, or with a mode that is not supported yet, are skipped before any request.
5. **Site health** is recorded and **titles** are stored (they never touch `updated_at`, so they cannot keep a dead novel alive).
6. **Recipients:** who reads the updated novels (active users, status `reading`), with their site tier and per-novel timing.
7. **Queue, then novels:** one queue row per chapter and recipient, each with its own due time (`now`, or the unlock time for people who wait), **inserted first**; only then are the novels updated, in one call. A crash between the two only causes re-detection, and the unique key makes the re-insert a no-op.
8. **Deliver:** claim due rows (`FOR UPDATE SKIP LOCKED`, so two runs can never send the same row), send, and acknowledge each row.
9. **Admin step:** alerts for sites that failed 3+ runs in a row, and the daily digest after 23:35 IST.
10. **Close the log:** flip the `scraper_logs` row to `success`. If delivery hit a fatal problem (invalid or missing token, unexpected error), the row is still flipped, because the scrape itself succeeded, and then the run exits with code 1 so the CI run shows red.
11. **Heartbeat:** after a clean run, an optional ping tells an external monitor the scraper is alive (off unless `HEARTBEAT_URL` is set).

</details>

### What a notification looks like

> **📚 New chapters**
>
> **Asura Scans**
> • Killer Pietro — Ch. 156 🔒 free in ~5h
>
> **Hive Toons**
> • Lookism — Ch. 631

Each title links to the chapter and link previews are off. The lock badge is worked out at the moment of sending, so it is always current.

## The bot

`python -m src.bot` runs it with long polling, so it needs no public URL.

| Command | What it does |
|---|---|
| `/start` | Registers you (or switches notifications back on if you paused them) |
| `/add` | Follow a novel: `/add <link>`, or `/add` and then send the link. Any link to the novel or one of its chapters works, as pasted. On an early-access site you are asked once what kind of reader you are |
| `/list` | Your novels: pick a site, then a novel, then change its status, its alert timing (early-access sites) or remove it |
| `/settings` | Your account type (for example "Free reader" or "Asura+ member") on sites with early access; it decides when early chapters alert you |
| `/remove` | Pick a novel to stop following |
| `/status` | Set a novel to `reading`, `completed`, `left` or `on hiatus` (only `reading` sends alerts) |
| `/stop` | Pause notifications, or delete your account and data |
| `/help`, `/cancel` | Help and supported sites; abandon a half-finished `/add` |

A new novel starts as "not seen on the site's updates yet": the next scraper run that sees it on the site's latest-updates page records the chapter and sends the first alert. Links are parsed, never fetched: the site and slug are read from the URL, so `…/comics/nano-machine-ab39de10/chapter/1` and `…/comics/nano-machine/chapter/1` both follow `nano-machine`.

**For the owner:** `/admin` (not shown in the command menu, and only answering to ids in `ADMIN_TELEGRAM_USER_IDS`) controls registration (`open`, `invite` with a shared code, or `closed`), the user cap, bans and pausing, and shows the live status of the scraper and the bot. Details in [`docs/bot.md`](docs/bot.md).

## Supported sites

| Site | Mode | Status |
|---|---|---|
| asurascans.com | `html` + page island | ✅ working, with early-access detection and unlock times |
| hivetoons.org | `html` | ✅ working, locked chapters flagged (no unlock time) |
| kunmanga.online | `html` | ✅ working |
| vortexscans.org | `html` | ✅ working, locked chapters flagged (no unlock time) |
| mgeko.cc | `html_li_block` | ✅ working (selector-based parsing of listing blocks) |
| mangadex.org (API) | `json` | ⏸️ deferred (the site now serves a browser-verification page) |

Skipped sites print a short message and cost no network request.

## Tech stack

| Layer | Tools |
|---|---|
| Scraping | `requests`, `beautifulsoup4`, `lxml`, `soupsieve` |
| Database | Supabase (PostgreSQL, pg_cron) via `supabase-py` |
| Notifications | `python-telegram-bot` (async, driven through `asyncio.run`) |
| Config | `python-dotenv`, `site_parse_rules.json` |
| Hosting | GitHub Actions (scraper), Render free web service (bot), cron-job.org (timers) |
| Testing / CI | `pytest`, GitHub Actions, Dependabot |
| Dev environment | Docker container + VS Code tasks (optional) |

## Project structure

```
ScrollPing/
├── main.py                    # run(): the scraper pipeline; compilation, process_website, dispatch, admin step
├── site_parse_rules.json      # per-site rules (mode, regex, selectors, lock detection, tier labels, ...)
├── src/
│   ├── fetching.py            # fetch_html: raises on temporary failures so retries work
│   ├── parsing.py             # parse_page (items + titles + lock state), classify_site, validate_rules
│   ├── scheduling.py          # pure: resolve_due_at, build_queue_records, badge_for
│   ├── admin.py               # pure: admin ids, digest schedule, alert and digest text
│   ├── database.py            # all Supabase access: scraper, queue and bot functions
│   ├── telegramMessenger.py   # build_message, send_all (queue delivery), send_admin
│   ├── bot.py                 # Telegram command handler: long polling, menus, buttons
│   ├── botadmin.py            # the /admin command: registration mode, cap, bans, status
│   ├── novel_links.py         # pasted link -> (site, slug); title helpers; pure
│   ├── ratelimiter.py         # per-user token bucket for incoming messages
│   ├── safelog.py             # keeps tokens, ids and exception text out of logs
│   ├── heartbeat.py           # optional "scraper is alive" ping after a clean run
│   └── health.py              # tiny /health endpoint for the bot's host
├── render.yaml                # Render Blueprint for the bot's web service
├── .github/
│   ├── workflows/             # tests.yml (CI), scraper.yml (scheduled scraper run)
│   └── dependabot.yml         # weekly updates for GitHub Actions and pip
├── scripts/
│   └── preview_run.py         # read-only preview of what the next run would queue and send (never writes)
├── tests/                     # 1,623 tests (9 manual smoke tests are skipped by default)
│   ├── fixtures/              # trimmed real captures of all five sites + real_links.json
│   └── test_*.py
├── docs/                      # notes on each module, schema, deployment, release process, privacy
│   └── migrations/            # SQL migrations 001 to 005 with rollbacks and test scripts, grant_test.sql, schema_checks.sql
├── .env.example               # every environment variable, documented
├── .python-version            # 3.12 (what CI and Render use)
├── .vscode/tasks.json         # run files/tests inside the dev container
├── pytest.ini
├── requirements.txt           # runtime packages (scraper and Render)
├── requirements-dev.txt       # runtime packages plus pytest
├── Dockerfile                 # dev container, runs as a non-root user
└── LICENSE
```

## Quick start

```bash
git clone https://github.com/Hrithik-Vish/ScrollPing.git
cd ScrollPing

python -m venv venv
venv\Scripts\activate        # Windows
source venv/bin/activate     # macOS/Linux

pip install -r requirements-dev.txt     # the runtime packages plus pytest (the scraper and Render use requirements.txt only)
```

Copy `.env.example` to `.env` (git-ignored) and fill it in:

| Variable | Needed for | Notes |
|---|---|---|
| `SUPABASE_URL` | scraper and bot | project URL |
| `SUPABASE_PUBLISHABLE_KEY` | scraper and bot | checked at startup, not otherwise used yet |
| `SUPABASE_SECRET_KEY` | scraper and bot | service key, bypasses RLS: **server-side only**, never in a client |
| `TELEGRAM_BOT_TOKEN` | alerts and the bot | from BotFather |
| `ADMIN_TELEGRAM_USER_IDS` | admin alerts, the digest and `/admin` | comma-separated Telegram ids; empty switches all three off (the bot service needs it too) |
| `HEARTBEAT_URL` | optional | https URL of a dead-man's-switch monitor, pinged after each clean scraper run |
| `TELEGRAM_CHAT_ID`, `SMOKE_USER_ID`, `SMOKE_NOVEL_ID` | manual smoke tests only | your own chat id; a real user id and novel id |

**Database.** Create the tables in Supabase with the SQL in [`docs/schema.md`](docs/schema.md), then apply the migrations in order: [`001_v1_burnin.sql`](docs/migrations/001_v1_burnin.sql) (safe to run twice; a database that ran an earlier version of it also needs [`002_raise_attempt_cap.sql`](docs/migrations/002_raise_attempt_cap.sql)), [`003_subscription_rules.sql`](docs/migrations/003_subscription_rules.sql) (follow limits; apply before deploying the code that calls `subscribe_to_novel`), [`004_lock_down_grants.sql`](docs/migrations/004_lock_down_grants.sql) (removes every `anon` and `authenticated` privilege) and [`005_registration_controls.sql`](docs/migrations/005_registration_controls.sql) (registration mode, ban list, cooldown). Run [`grant_test.sql`](docs/migrations/grant_test.sql) and [`schema_checks.sql`](docs/migrations/schema_checks.sql) afterwards: an empty result means pass. The rollout order is in [`docs/deployment.md`](docs/deployment.md) and the release routine in [`docs/release-process.md`](docs/release-process.md). In the Supabase Auth settings, turn off public sign-ups: the bot creates users through the admin API, which ignores that switch.

**Run the scraper** (one pass, meant for a schedule):

```bash
python main.py
```

**Run the bot** (stays running; send `/start` to your bot in Telegram):

```bash
python -m src.bot
```

Only one process can poll Telegram per bot token at a time, so stop a local bot before starting a deployed one. If `HEALTH_PORT` (or `PORT`, which Render sets) is present, the bot also serves a `/health` page for hosts and timers; with neither set, no port is opened.

### Deployment

- **Scraper:** `.github/workflows/scraper.yml` runs `main.py` on GitHub Actions in the GitHub Environment `production`, which only `main` may use. cron-job.org starts it every hour through GitHub's API (a fine-grained token limited to this repository with only the Actions permission), and GitHub's own schedule is kept as a backup. Add the secrets `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `TELEGRAM_BOT_TOKEN` and `ADMIN_TELEGRAM_USER_IDS` (and `HEARTBEAT_URL` if you use a monitor) to that environment.
- **Bot:** `render.yaml` is a Render Blueprint for a free web service that redeploys only after CI passes (enter the environment variables in the Render dashboard). The free plan sleeps after 15 minutes without requests, so a timer (cron-job.org) requests the bot's `/health` page every 5 minutes.

Step by step, with the caveats: [`docs/deployment.md`](docs/deployment.md).

## Testing

```bash
python -m pytest            # 1623 passed, 9 skipped
```

- No real credentials are needed: `tests/conftest.py` sets dummy values and every external call (HTTP, Supabase, Telegram) is faked.
- GitHub Actions runs the same command on every push and pull request.
- **Manual smoke tests** (skipped unless you opt in; they send real messages to your own chat and read your real database):
  ```bash
  RUN_SMOKE_TESTS=1 python -m pytest tests/test_smokeTest.py tests/test_live_database_smoke.py -v -s
  ```
  On Windows PowerShell, set `$env:RUN_SMOKE_TESTS = "1"` first.
- The SQL functions have their own test scripts, run by hand in the Supabase SQL editor: [`001_v1_burnin_tests.sql`](docs/migrations/001_v1_burnin_tests.sql) (56 checks, including a two-tab test that two workers never claim the same row), [`003_subscription_rules_tests.sql`](docs/migrations/003_subscription_rules_tests.sql), [`004_lock_down_grants_tests.sql`](docs/migrations/004_lock_down_grants_tests.sql) and [`005_registration_controls_tests.sql`](docs/migrations/005_registration_controls_tests.sql) (82 checks), plus the reusable [`grant_test.sql`](docs/migrations/grant_test.sql) and [`schema_checks.sql`](docs/migrations/schema_checks.sql) to run after every migration.
- Inside the Docker dev container, the VS Code tasks in `.vscode/tasks.json` run the file or the tests (Ctrl+Alt+1 and Ctrl+Alt+2 in my setup).

More detail in [`docs/pytest.md`](docs/pytest.md).

## Security and privacy

The project went through a dedicated security audit before launch, and every finding was fixed. The measures that matter most:

- **Secrets:** `.env` is git-ignored; CI secrets live in a GitHub Environment (`production`) that only `main` can use; every GitHub Action is pinned to a commit SHA, workflows have read-only tokens, and Dependabot proposes updates weekly.
- **Database:** the Supabase secret key bypasses Row Level Security, so it stays server-side. Tables and functions are closed to the public API roles (`anon`, `authenticated`) and open only to the service role; `grant_test.sql` and `schema_checks.sql` check that against the real project.
- **The bot:** identity comes only from Telegram, every change filters on the user's own id, every outgoing text is HTML-escaped, private chats only, per-user and global rate limiting, strict input and link validation, and follow limits enforced by database triggers so they hold however a subscription is created.
- **Abuse control:** registration can be `open`, `invite` or `closed`, with a user cap, a ban list and a re-registration cooldown, all changed live with `/admin`.
- **Logs:** the repository and its Actions logs are public, so logs print counts only. `safelog` masks tokens, ids and URLs and replaces exception text with the error class; `SCROLLPING_DEBUG=1` shows full tracebacks for one local run and must never be set in CI.
- **Data kept:** only your Telegram id, the novels you follow and your settings, not your name, messages or phone number. `/stop` deletes everything. The full text is in [`docs/privacy.md`](docs/privacy.md).

How a change reaches production and how to roll it back: [`docs/release-process.md`](docs/release-process.md).

<details>
<summary><b>Data model</b></summary>

Columns the code uses (the full SQL, row level security and the cron jobs are in [`docs/schema.md`](docs/schema.md)):

| Table | Columns |
|---|---|
| `websites` | `id`, `web_domain_name` (unique; the exact URL, also the key in `site_parse_rules.json`) |
| `novels` | `id`, `web_id`, `novel_name` (the slug), `display_title` (scraped title, nullable), `latest_chap` (`not null`, default `-1` = not scraped yet), `chapter_url`, `updated_at`; unique on `(web_id, novel_name)` |
| `users` | `id` (the Supabase auth user id), `username`, `telegram_user_id` (unique), `status` (`active` / `paused`) |
| `user_subscriptions` | `user_id`, `novel_id`, `reading_status` (`reading`, `completed`, `left`, `on hiatus`), `alert_timing` (`early` / `when_free` / null = follow the site tier); unique on `(user_id, novel_id)` |
| `user_site_tiers` | `user_id`, `web_id`, `tier` (`standard` / `member`) |
| `user_caps` | optional per-user overrides of the follow limits |
| `pending_notifications` | the delivery queue: user, novel, chapter, URL, `access_state`, `unlock_at`, `due_at`, `status` (`pending`, `sending`, `sent`, `dead`, `cancelled`), attempts; unique on `(user_id, novel_id, chapter)` |
| `site_health` | per site: last status, consecutive failures, when it started failing, last error, whether the admin was told |
| `app_state` | small key/value store: digest marker, default follow limits, registration mode and user cap |
| `banned_telegram_ids`, `recent_deletions` | the ban list and the short re-registration cooldown after a self-deletion |
| `scraper_logs` | `id`, `last_run_timestamp`, `run_status` (default `fail`) |

</details>

<details>
<summary><b>Design decisions worth knowing</b></summary>

- **Queue first, novels second.** A detected chapter is written to the delivery queue before the novel's `latest_chap` moves. A crash in between only means the chapter is detected again next run, and a unique key makes the second insert a no-op. A novel whose queue rows could not be written is simply not advanced.
- **Pure, testable core.** `compilation_fnct`, `resolve_due_at`, `build_queue_records`, `badge_for`, `build_message`, `build_digest` and the link parser do no I/O, so they are tested with plain data. The messenger knows nothing about the database; it reports outcomes through a small `delivery` object.
- **Decisions live in code, not in SQL.** Who is told when is decided by readable, tested Python; the SQL functions only do the things that must be atomic (claiming rows, batch writes, limits).
- **Two programs, one database layer.** The scraper tolerates failures and retries; the bot raises on database errors so it can tell "nothing there" from "couldn't look". All database access lives in `database.py`.
- **Links are parsed, never fetched.** Adding a novel costs no request to the site; the scraper confirms it later when the novel shows up on a listing page.
- **`-1` instead of null.** A novel the scraper hasn't seen yet has `latest_chap = -1`, which sorts below every real chapter, so the compare code needs no special case.
- **The bot uses a service key, so it checks everything itself.** Identity comes only from Telegram, every change filters on the user's own id, every outgoing text is HTML-escaped, and incoming messages are rate limited per user.
- **Fail soft per site, fail loud for config.** A broken site is skipped and counted in its health row; a bad Telegram token ends the run with a non-zero exit code.
- **Rules as data.** Site quirks (segment counts, selectors, lock detection, tier labels) live in `site_parse_rules.json`, which is validated at startup.
- **Logs print counts, not identities.** The repository is public, and so are the Actions logs.
- **Everything on free tiers.** Batched queries, one message per user, short pauses between sends.

</details>

<details>
<summary><b>Known limitations (V1)</b></summary>

- MangaDex is not scraped yet.
- Only asurascans gives an unlock time, so only there can "only when free" alerts wait. Hive and vortex flag locked chapters but do not say when they unlock, so everyone is alerted straight away with an "early access" badge, and the alert timing menu is not offered for those sites.
- If a site renames its lock markup, alerts keep working but lock state turns "unknown" and the site shows as `degraded` in the digest; if a site stops giving titles, alerts fall back to a title guessed from the slug.
- Alerts can lag by up to about an hour (the scraper runs hourly). GitHub's own schedule is only a backup because it is best effort and is switched off after 60 days without repository activity; the primary trigger is cron-job.org, which depends on a GitHub token that expires (at most after a year).
- The bot depends on a free Render service plus a timer that pings it every 5 minutes to stay awake, and shares Render's 750 free hours a month with any other free service in the workspace; free-tier rules can change.
- A novel is only confirmed when it appears on its site's latest-updates page, so a real but quiet novel shows "not seen on the site's updates yet" until its next release. A wrong link stays in that state, counts toward the user's limit of novels not yet seen (10 by default), and is deleted when its last follower removes it.
- The weekly cleanup deletes websites that have no novels, and a user's saved account type for that site goes with it; they are simply asked again the next time they follow a novel there.
- The follow limits (50 novels in total and at most 10 not yet seen on their site by default, with per-user overrides in the `user_caps` table) are enforced in the database, so they hold for every way a subscription can be created.
- mgeko sub-chapters of 10 or more (`26-10`) compare as `26.1`.
- A queued alert that cannot be delivered for 24 hours expires (it is marked dead, not retried forever).
- The queue can only deliver what it was told about: a chapter that appears and disappears between two runs is never seen.

</details>

## Documentation

| Topic | Where |
|---|---|
| Scraper pipeline | [`docs/main.md`](docs/main.md), [`docs/fetching.md`](docs/fetching.md), [`docs/parsing.md`](docs/parsing.md), [`docs/scheduling.md`](docs/scheduling.md) |
| Telegram | [`docs/bot.md`](docs/bot.md), [`docs/telegramMessenger.md`](docs/telegramMessenger.md), [`docs/novel_links.md`](docs/novel_links.md), [`docs/ratelimiter.md`](docs/ratelimiter.md) |
| Admin and monitoring | [`docs/admin.md`](docs/admin.md), [`docs/safelog.md`](docs/safelog.md) |
| Database | [`docs/schema.md`](docs/schema.md), [`docs/database.md`](docs/database.md), [`docs/migrations/`](docs/migrations) |
| Running it | [`docs/deployment.md`](docs/deployment.md), [`docs/release-process.md`](docs/release-process.md), [`docs/burnin.md`](docs/burnin.md) |
| Testing | [`docs/pytest.md`](docs/pytest.md) |
| Privacy | [`docs/privacy.md`](docs/privacy.md) |

## Roadmap

**Done**
- [x] Fetching with retry-aware error handling
- [x] Parsing for the four HTML sites and mgeko, with rules in validated JSON
- [x] Display titles, and early-access awareness for asurascans
- [x] A crash-safe delivery queue with per-row acknowledgements and retries
- [x] Per-site health, admin alerts and a daily digest
- [x] Telegram bot: sign-up, add by link, two-level list, alert timing, settings, pause, delete, rate limiting
- [x] GitHub Actions CI, a scheduled scraper workflow and a Render-hosted bot with a health endpoint
- [x] Database-enforced follow limits, permission lockdown, registration controls with `/admin`
- [x] Security audit (35 findings) fixed and released
- [x] A 1,600+ test suite, SQL function tests, manual smoke tests and a read-only preview tool
- [x] Live burn-in on real accounts and real sites

**Now**
- [ ] Final checks before the public release

**Next (V1 and later)**
- [ ] A `/feedback` command so users can send feedback
- [ ] MangaDex (JSON mode), including a way past the browser verification
- [ ] Unlock times for hive and vortex (if the sites ever expose them)
- [ ] A separate free-tier Supabase project (or table) for logs: skipped links, per-site failures, errors
- [ ] Outage start and duration in the daily digest
- [ ] Optional one-time link verification on `/add`, with a per-user limit
- [ ] Playwright for JavaScript-rendered or Cloudflare-protected sites
- [ ] Web app as the main control hub (admin view for the owner, each user sees only their own data), sign-up through Telegram

## License

MIT, see [LICENSE](LICENSE).
