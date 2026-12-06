# bot.py — Telegram command handler

**Status:** built and live (Dec 2026): `/start`, `/add`, `/list`, `/remove`, `/status`, `/stop`, `/help`, `/cancel`, duplicate adds, pausing, deleting and re-creating an account. The V1 burn-in added the two-level `/list`, per-novel alert timing, `/settings`, the early-access account question after `/add`, HTML-mode output, and titles instead of slugs. The security work added registration control and the hidden `/admin` command (see [Registration control and /admin](#registration-control-and-admin-sa-003-sa-004)), database-enforced follow limits, a global rate limit and quieter logs. Covered by [[pytest]] (`tests/test_bot.py`, 241 tests; `tests/test_bot_database.py`, 83; `tests/test_health.py`, 10). Deployment to Render is set up, see [[deployment]].

## Purpose
The people-facing half of ScrollPing. [[main]] runs on a schedule and only *sends* alerts ([[telegramMessenger]]); `bot.py` is a separate, always-running process that *receives* commands so people can sign up and manage the novels they follow without anyone touching the database by hand.

Run it with `python -m src.bot` (needs `TELEGRAM_BOT_TOKEN` and the three `SUPABASE_*` variables). It uses **long polling**: the process keeps asking Telegram for new messages, so it needs no public URL. It also serves a `/health` page (`src/health.py`) when `HEALTH_PORT` (or `PORT`, which Render sets) is present, for hosts that need a listening port and for the timer that keeps a free host awake (details in [[deployment]]); with neither set, no port is opened. Only one process may poll per bot token at a time. Telegram identifies every sender with a numeric `telegram_user_id` it vouches for, so `/start` registers someone with no password or phone step.

## Commands
| Command | What it does |
|---|---|
| `/start` | New user: asks the database whether registration is open (see *Registration control and /admin* below), then creates the account and shows a welcome with the supported sites. An invite link sends `/start <code>`. Paused user: switches notifications back on ("Alerts are switched on again"). Existing user: "welcome back, you're following N novels". |
| `/add` | `/add <link>` adds immediately; plain `/add` asks for the link and waits for the next message (retrying on a bad link until `/cancel`). On an early-access site, after the first follow, it also asks once what kind of reader you are (two buttons). |
| `/list` | A hub with one button per site and how many novels you follow there. A site page lists `• Title — Ch. N` (with a tag only for statuses other than `reading`); tapping a novel opens its page: change status, alert timing (early-access sites only), stop following, back. |
| `/settings` | One toggle per early-access site showing your account type ("Free reader" / "Asura+ member"; tap to switch). It decides when early chapters alert you; each novel can override it. |
| `/remove` | A flat list of your novels as buttons; tap one, confirm with "Yes, remove". |
| `/status` | A flat list; tap one, pick `reading`, `completed`, `left` or `on hiatus`. Only `reading` sends notifications, and the picker says so. |
| `/stop` | Menu: **Pause notifications**, **Delete my account and data** (asks a second time), or Cancel. |
| `/help` | Command list and supported sites. |
| `/cancel` | Abandons a half-finished `/add`. |

Anything else gets a short hint: plain text without `/add` ("send /add first"), non-text messages ("I only understand text"), unknown commands.

## How adding a novel works
1. The link is parsed by [[novel_links]] into a site key and a slug (no fetch, nothing is requested from the site). `nano-machine-ab39de10/chapter/1` and `nano-machine/chapter/1` both become `nano-machine`. A slug may also contain an apostrophe, `!` or `:` (real hive and vortex slugs do), via a relaxed second rule.
2. `database.subscribe_user_to_novel` ([[database]]) resolves the website and calls one database function that, in a single transaction, checks the user's limits, creates the novel row if needed and links the user. A brand-new novel starts at `latest_chap = -1`.
3. The confirmation names the novel by its scraped title when the database has one, else a readable guess from the slug, and the site by its display name. Everything after the follow itself (the title lookup, the tier check) is best-effort: a failure there never turns a successful follow into an error message.
4. On a site with early access ([[site_parse_rules.json]] has `lock_detection`), if the user has never chosen an account type there, the confirmation ends with the question and two buttons (`Free reader`, `Asura+ member`). The answer is saved and the buttons disappear. It can be changed any time in `/settings`.
5. The next scraper run that sees the novel on the site's listing page fills in the real chapter and sends the first notification ([[main]]). A real but quiet novel simply waits until it next updates, and its page shows that it has not been seen on the site's updates yet, with a hint to check the link.

Replies: added, already following, total limit reached (the user's own limit, 50 by default), limit of novels not yet seen reached (10 by default; it names the number that applies to that user), or one of several specific messages for a bad link (not a link, unsupported site plus the supported list, not a novel page, unreadable slug, too long).

## Layout
- **Plain helpers** (no Telegram objects, no I/O): `process_add` (returns an `AddOutcome`: text, done, and the tier question's site and labels), `esc` / `fmt`, the view builders (`hub_view`, `site_view`, `novel_view`, `timing_view`, `settings_view`, `tier_keyboard`), `group_by_site`, `chapter_label`, `is_unseen`, `sites_text`, `parse_uuid`. This is what most tests hit.
- **Handlers** are thin: they call [[database]] and [[novel_links]]. Blocking database calls run through `asyncio.to_thread` so one slow query cannot freeze the bot for everybody.
- **`MESSAGES`** at the top holds every user-facing text, so the wording can be rewritten in one place.
- **HTML mode and escaping.** `build_application` sets `Defaults(parse_mode=HTML)`, so every message is HTML. Every value that is not literal text goes through `fmt()` (template values) or `esc()` (`& < >`), so a title like `<b>&"` can never become markup, and a test feeds hostile text through every template. Button labels are plain text and need no escaping.
- **`build_application(token, rules)`** wires everything and is what the tests inspect; `main()` configures logging, starts the health server when `HEALTH_PORT` or `PORT` is set (a bad value fails fast with a message naming the variable) and calls `run_polling`.
- **Lifecycle:** `post_init` publishes the command menu (a failure there is logged, not fatal) and marks the bot as running for `/health`; `post_shutdown` clears it.

## Inline buttons
All buttons go through one router, `on_callback`. Telegram allows 64 bytes of callback data (the longest here is 43, and a test checks every button the views produce):

| Data | Meaning |
|---|---|
| `hub` | back to the `/list` hub |
| `site:<web>` | one site's novels |
| `nov:<id>` / `m:<id>` | a novel's page (`m:` is what old `/list` messages still contain) |
| `tim:<id>` | alert timing choices (early-access sites only) |
| `tset:<id>:<d\|e\|w>` | set the timing: `d` follow my site setting, `e` always early, `w` only when free |
| `tier:<web>:<s\|m>` | answer the account-type question after `/add` (`s` standard, `m` member) |
| `tog:<web>` | `/settings`: switch your account type on a site |
| `st:<id>`, `ss:<id>:<n>` | show the status choices / set status number `n` (index into `reading, completed, left, on hiatus`) |
| `rm:<id>` / `ry:<id>` | ask to remove / confirmed remove |
| `stop:pause`, `stop:delete`, `stop:deleteyes` | the `/stop` menu |
| `no`, `close` | cancel ("nothing changed"), delete the message |

`<id>` is a subscription id and `<web>` a website id. The router checks every id is a valid uuid. Anything naming a **subscription** must be present in the caller's own list, and the database functions filter on the user id again (the secret key bypasses RLS, so that second filter is the real guard). Anything naming a **website** must be a real site that has early access (`get_website_domain` and the rules file), so a forged button cannot write a tier row for an arbitrary site. Timing and tier values are checked against fixed lists before any write. Editing a message to the same content ("message is not modified") is ignored, not an error.

## Protection
- **Private chats only.** `rate_gate` runs before every handler (handler group -1) and drops anything from groups or without a user, silently. After that it drops banned ids silently (before any token is spent), applies the per-user bucket, and then a **global** bucket (burst 20, refill 5 per second) that drops silently past its limit, because the bot handles one update at a time. Admins skip the global bucket.
- **Rate limiting.** One token bucket per user ([[ratelimiter]]): a burst of 5 is fine, then one message per 2 seconds. A user over the limit gets one "slow down" reply per 10 seconds, everything else is dropped before any database work. Button presses are answered with the warning as a pop-up instead of a message.
- **Input limits.** Text over 300 characters is rejected before parsing; links are length-capped and matched against an allow-list of hosts; slugs must match one of the two slug rules (plain words and hyphens, or the relaxed rule that also allows `' ! :`).
- **Output.** Everything is HTML-escaped (see Layout), so neither a scraped title nor a pasted link can inject markup.
- **Identity and ownership.** The bot uses the Supabase **secret key**, which bypasses RLS. So identity comes only from `update.effective_user.id`, and every change filters on both the row id and the user's id. The follow limits (50 novels in total and at most 10 not yet seen on their site, with per-user overrides) are enforced in the database, not in the bot; the bot only words the refusal, with the user's own number.
- **No token in logs.** `httpx` logs every request URL at INFO and a Telegram URL contains the bot token, so `configure_logging()` keeps the `httpx` and `httpcore` loggers at WARNING. (Found in the first live run; the token was rotated.)
- **Errors.** Any exception inside a handler is logged and the user sees a generic "something went wrong"; details never reach the chat.

## Decisions
- **Users who block the bot are paused automatically.** When the scraper's delivery gets "Forbidden" for a chat, it pauses that user and cancels their waiting notifications ([[database]].`handle_blocked_users`). `/start` switches them back on; cancelled alerts are not resurrected.
- No link verification on every paste: it would mean one fetch per `/add`. The checks are cheap ones (host allow-list, slug shape, cap, rate limit); a typo'd slug stays at `-1`, counts toward the user's limit of novels not yet seen, and is deleted when its last follower removes it. A one-time verification fetch with a per-user limit is a V2 option.
- `/stop` offers pause *and* delete: pause keeps the subscriptions (a `users.status` column, which the scraper's recipient query and the queue's claim function respect); delete is the privacy option.
- Typing is kept to a minimum: only `/add` takes typed input, everything else is buttons.
- The tier question is asked **once per site, when it matters** (the first follow), not at sign-up, so people who never touch an early-access site are never asked about it.

## Known limitations
- The follow limits (total and never-seen) are enforced by the database under a per-user lock, so simultaneous adds cannot get past them (see [[database]]).
- A site page with many long titles is split into several messages (Telegram allows 4096 characters per message); the buttons sit on the last one.
- The weekly cleanup deletes websites with no novels, and a saved account type goes with the website (see [[schema]]): the user is simply asked again.
- Per-user state for a pending `/add` lives in memory, so a restart forgets who was mid-flow (they just send `/add` again).
- Incoming-message throttling state is in memory too, which is fine for a single process.
- Alert timing is only offered for sites that publish unlock times (asurascans today). Hive and vortex alert everyone immediately with an "early access" badge.

## Related notes
[[novel_links]] · [[ratelimiter]] · [[database]] · [[scheduling]] · [[telegramMessenger]] · [[main]] · [[schema]] · [[deployment]] · [[pytest]]

## Registration control and /admin (SA-003, SA-004)
- **Who may register.** `/start` for a new Telegram id calls [[database]].`register_user`: it asks `registration_check` (banned, cooldown after a self-deletion, closed, invite code, full) and only then creates the auth user. A banned person gets the same text as a closed site, so a ban is not revealed. An existing user is never asked. The database trigger repeats the hard rules at insert time, so two people racing for the last slot cannot both get it. The settings are in `app_state` and change with `/admin`, no deploy.
- **`/admin`** works only for the ids in `ADMIN_TELEGRAM_USER_IDS` (the bot service needs the variable too). It is **not in the Telegram command menu**. Anyone else gets exactly the unknown-command answer. `/admin` alone lists every admin command in plain words. Subcommands: `status`, `pause`, `resume`, `mode open|invite|closed`, `cap <n>`, `invite <code>|off`, `ban <id> [reason]`, `unban <id>`, `banned`, `remove <id>`, `forgive <id>`, `user <id>`. Admins cannot ban or remove an admin id. Replies contain counts only, never titles, names or messages. Code: `src/botadmin.py`.
- **Ban list.** Kept in memory and refreshed about once a minute (a failed refresh keeps the old list and retries sooner). `/admin ban` also deletes the account and its data; the id stays on the ban list so the person cannot come back.
- **Quiet logs.** `on_error` logs routine network trouble (`NetworkError`, `TimedOut`, flood control `RetryAfter`) as one WARNING line with the class only, no traceback and no reply to the user, because the library retries these itself. `BadRequest` is a subclass of `NetworkError` in python-telegram-bot but is a real API error, so it stays an ERROR with its traceback, like everything else.
- **Last scrape.** `/admin status` shows how long ago the newest site check finished (from `site_health`), with a warning after 3 hours.
- **Backlog alarm.** The bot handles one update at a time (verified in the installed python-telegram-bot: default `max_concurrent_updates` is 1), so a deep update queue means it is falling behind. Every 30 seconds it checks; at 50 or more waiting updates it messages the admins (at most once per 30 minutes). `/admin status` shows the live number. No database writes. Concurrent updates were left off on purpose: they would give up per-user ordering and add a new class of races.
- Tests: `tests/test_admin_bot.py`, `tests/test_registration.py`.
