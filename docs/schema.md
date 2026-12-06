# Database schema (Supabase / PostgreSQL)

The Supabase project is the source of truth; this note is the SQL and the reasoning behind it, as applied in Nov 2026. Code that uses it: [[database]]. The V1 burn-in additions (queue, tiers, titles, health, SQL functions) are in their own section, and their exact SQL is in [`migrations/001_v1_burnin.sql`](migrations/001_v1_burnin.sql). The follow rules (limits, cleanup of never-seen novels) and the permission lockdown come after them, in [Subscription rules](#subscription-rules) and [Permissions](#permissions), followed by [Registration controls](#registration-controls-migration-005).

## Tables
```sql
create table users (
  id uuid primary key references auth.users (id) on delete cascade,
  username text not null,
  telegram_user_id bigint not null,
  photo_url text,
  created_at timestamptz default now() not null
);
create type user_status as enum ('active', 'paused');
alter table users add column status user_status not null default 'active';
alter table users add constraint users_telegram_user_id_key unique (telegram_user_id);

create table websites (
  id uuid primary key default gen_random_uuid(),
  web_domain_name text not null,
  last_visited_at timestamptz
);
alter table websites add constraint websites_web_domain_name_key unique (web_domain_name);

create table novels (
  id uuid primary key default gen_random_uuid(),
  novel_name text not null,
  web_id uuid references public.websites (id) not null,
  latest_chap numeric(7,2) not null default -1,
  chapter_url text,
  updated_at timestamptz
);
alter table novels add constraint novels_web_id_novel_name_key unique (web_id, novel_name);

create type reading_status as enum ('reading', 'completed', 'left', 'on hiatus');

create table user_subscriptions (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.users (id) on delete cascade,
  novel_id uuid not null references public.novels (id) on delete cascade,
  unique (user_id, novel_id),
  reading_status reading_status default 'reading'
);

create table archive (
  id uuid primary key default gen_random_uuid(),
  novel_id uuid not null references public.novels (id) on delete cascade,
  created_at timestamptz default now() not null
);

create type run_status as enum ('success', 'fail');
create table scraper_logs (
  id uuid primary key default gen_random_uuid(),
  last_run_timestamp timestamptz not null default now(),
  run_status run_status not null default 'fail'
);
```

## Why it looks like this
- **`users.id` references `auth.users`.** The future webapp's RLS compares `auth.uid()` with `users.id`. So the bot creates a Supabase auth user (placeholder email, no password) for every Telegram user, see [[database]].`create_user`. Deleting the auth user cascades through `users` to `user_subscriptions`.
- **`users.telegram_user_id` is unique.** Telegram's id is the identity; without the constraint a double `/start` could create two users for one person.
- **`novels (web_id, novel_name)` is unique.** The same slug can exist on two sites, but not twice on one: `fetch_novels` keys by slug per site, and a duplicate would silently shadow the other.
- **`latest_chap` is `not null default -1`.** `-1` means "not seen on the site yet" (a novel is created when someone follows it, before the scraper has seen it). It is below every real chapter including 0, so the compare code needs no null handling. Whatever creates a novel must **omit** the column on insert: sending `None` writes a real null (and fails the `not null`); the follow function omits it. Anything that displays chapters must treat `-1` as "not seen on the site's updates yet".
- **`websites.web_domain_name` is unique** because the bot can recreate a website row on demand (the weekly job deletes websites with no novels). The value is exactly the key used in `site_parse_rules.json`.
- **`users.status`** (`active` / `paused`) backs `/stop`: the recipient read and the queue's claim function only consider active users. A user who blocks the bot is paused automatically.
- **`novels.latest_chap`** was an `int` and became `numeric(7,2)` for half-chapters (`66.5`) and mgeko's `26.3` style sub-chapters.

## Access control (Row Level Security and grants)
- **RLS is on for every table.** The scraper and the bot use the **secret key**, which bypasses it.
- **`anon` and `authenticated` hold no privileges** on any table, sequence or function in `public`: everything is closed to `anon` and `authenticated` (see [Permissions](#permissions)), and `grant_test.sql` checks it. Every table added later starts closed too.
- **Policies exist but are dormant.** `users`: select, update and insert of the user's own row (`auth.uid() = id`); `websites`, `novels`, `archive`: select of rows connected to the user's own subscriptions; `user_subscriptions`: select and delete of own rows; `scraper_logs`: RLS on, no policies. They only matter again once a webapp is given narrow grants, and any such grant is designed together with its own policies at that point.
- **Account deletion structure** is checked by `docs/migrations/schema_checks.sql` (read-only; an empty result means pass): every foreign key to `users` must cascade, and `users.id` must cascade from `auth.users`. Run it after any migration that adds a table.
- **Sign-ups:** users are created only by the bot, through the admin API. Public sign-ups are switched off in the Supabase Auth settings.

## Cleanup jobs (pg_cron)
| When | Job |
|---|---|
| daily 00:00 | archive novels that nobody follows and whose `updated_at` is older than 90 days |
| daily 00:00 | delete novels that nobody follows and whose `updated_at` is older than 97 days |
| daily 00:00 | delete archive rows older than 7 days when the novel has been updated within 90 days |
| daily 00:00 | delete `scraper_logs` rows older than 5 days |
| Sundays 00:00 | delete novels with no subscribers |
| Sundays 00:05 | delete websites with no novels |

Interactions worth knowing:
- The follow function sets `updated_at = now()` when it creates a novel. A null `updated_at` never matches the `< now() - interval` comparisons, so without it a novel nobody follows would live forever; with it, that novel goes after 97 days. A novel that **someone follows** is never touched by the 90-day and 97-day jobs. A never-seen novel (`latest_chap = -1`) is deleted as soon as its last follower unfollows (see [Subscription rules](#subscription-rules)), so a wrong link does not stay in the table.
- A website with no novels is deleted on Sundays, so [[database]].`get_or_create_website` recreates the row when the next user adds a novel.

## V1 burn-in additions
Applied with [`migrations/001_v1_burnin.sql`](migrations/001_v1_burnin.sql); it is safe to run twice. A database that ran the **original** 001 (attempt cap 5) also needs [`migrations/002_raise_attempt_cap.sql`](migrations/002_raise_attempt_cap.sql), which raises the cap to 24 with no downtime; a fresh database gets 24 from 001 directly. Its checks are in [`migrations/001_v1_burnin_tests.sql`](migrations/001_v1_burnin_tests.sql) (run block by block in the SQL editor: 56 checks, including a two-tab test that two workers never claim the same row). Both ran green against the real project before the first live run.

### Enums and columns on existing tables
- Enums: `access_state` (`free`, `locked`, `unknown`), `alert_timing` (`early`, `when_free`), `site_tier` (`standard`, `member`), `delivery_status` (`pending`, `sending`, `sent`, `dead`, `cancelled`).
- `novels.display_title text` (nullable): the scraped title. A title sync never touches `updated_at`, so a title can never keep a dead novel alive past the 97-day cleanup.
- `user_subscriptions.alert_timing alert_timing` (nullable): `null` means "follow my site tier"; set per novel from the bot.

### New tables (all have RLS enabled and **no** policies, and all access is revoked from `anon` and `authenticated`)
- **`user_site_tiers`** `(user_id, web_id, tier)`, unique on `(user_id, web_id)`: whether the user is a standard reader or a member on a site with early access. Members default to being told early, standard readers when a chapter becomes free.
- **`pending_notifications`**, the delivery queue: `user_id`, `novel_id`, `chapter`, `chapter_url`, `access_state`, `unlock_at`, `due_at`, `status`, `attempts`, `last_attempt_at`, `error_detail`, `created_at`, `sent_at`. **Unique on `(user_id, novel_id, chapter)`**, which makes re-queueing a chapter a no-op and is what lets a crash between "queue" and "advance the novel" cost nothing. Indexes cover the due scan and the stale-`sending` scan.
- **`site_health`** `(web_id` primary key`, last_status, consecutive_failures, failure_alerted, failing_since, last_failed_at, last_resolved_at, last_ok_at, last_error)`.
- **`app_state`** `(key, value, updated_at)`: tiny key/value store: `last_digest_sent_at`, the two default follow limits (`default_subscription_cap`, `default_unseen_cap`), and the two cron commands that migration 003 replaced (`backup_cron_archive_job_before_003`, `backup_cron_delete97_job_before_003`), kept so its rollback can restore them.

### SQL functions
All are `SECURITY DEFINER` with a fixed `search_path`, and executable **only by `service_role`** (revoked from `PUBLIC`, `anon` and `authenticated`; the test script checks this against the real project).

| Function | What it does |
|---|---|
| `update_novels_batch(items jsonb)` | one call updates `latest_chap`, `chapter_url` and `updated_at` for many novels, and `display_title` only when a non-blank one is sent; returns the ids it updated |
| `sync_novel_titles(items jsonb)` | sets titles where they differ; never touches `updated_at`; blank titles never erase one |
| `claim_due_notifications(batch_limit int)` | atomically takes `pending` rows that are due (`due_at <= now`) for **active** users whose subscription is still `reading`, using `FOR UPDATE SKIP LOCKED`; marks them `sending`, counts the attempt, and returns them joined with the Telegram id, novel name and title, and site. Two workers can never receive the same row |
| `mark_notifications_sent(notification_ids uuid[])` | `sending` → `sent`; returns how many changed (0 when repeated) |
| `mark_notifications_dead(notification_ids, err_text)` | `sending` → `dead` with a reason |
| `release_failed_notifications(notification_ids, err_text)` | `sending` → `pending`, or `dead` at the **24-attempt cap** or once the row is 24 hours overdue. The scraper claims a row once per run, so hourly runs give about 24 attempts in the 24 hours a row may live (the cap was 5 originally; databases that ran the original 001 need [`migrations/002_raise_attempt_cap.sql`](migrations/002_raise_attempt_cap.sql)) |
| `maintain_notification_queue()` | returns `recovered` (rows stuck `sending` for over 30 minutes go back to `pending`), `cancelled` (`pending` rows whose subscription no longer exists or is not `reading`; paused users are **kept**, not cancelled) and `expired` (`pending` rows more than 24 hours overdue → `dead`) |
| `record_site_result(p_web_id, p_status, p_error)` | upserts the site's health row: failures extend the streak (and set `failing_since` once), `ok` or `degraded` end it and stamp `last_resolved_at`; an unknown status raises. Returns `o_consecutive_failures`, `o_failure_alerted` |
| `queue_stats_24h()` | one row of last-24-hour numbers for the digest |
| `cleanup_notification_logs()` | retention: `sent` rows older than 30 days and `dead` / `cancelled` rows older than 60 days are deleted |

### Cron job
`cleanup-notification-logs`, daily at 00:10 UTC, runs `cleanup_notification_logs()`.

### Interactions worth knowing
- Everything below cascades: deleting a **user** removes their tier rows and queue rows; deleting a **novel** (the 97-day and no-subscriber jobs, or the last follower of a never-seen novel leaving) removes its queue rows; deleting a **website** (the Sunday job, when it has no novels) removes its `site_health` row and every user's saved tier for it. The last one means a user who saved an account type and then stopped following everything on that site is simply asked again next time. Keeping websites that still have tier rows would be a small change to that Sunday statement.
- The queue holds at most a few rows per user and chapter, and finished rows are deleted by retention, so it stays far below the free tier's 500 MB.
- Timestamps are `timestamptz`; the Python side compares them in UTC and shows people IST only in admin messages.

## Related notes
[[database]] · [[bot]] · [[main]] · [[scheduling]]

## Subscription rules
Applied with [`migrations/003_subscription_rules.sql`](migrations/003_subscription_rules.sql) (safe to run twice) and undone by [`migrations/003_subscription_rules_rollback.sql`](migrations/003_subscription_rules_rollback.sql). Its checks are in [`migrations/003_subscription_rules_tests.sql`](migrations/003_subscription_rules_tests.sql): run block by block in the SQL editor on a throwaway project; the three concurrency tests need two editor tabs.

### Limits
- A user may follow at most **50 novels**, and at most **10** of those may be *never-seen* (`latest_chap = -1`). A wrong link counts as never-seen, so one account can only hold a bounded number of novels that no scrape has ever seen. Both numbers are defaults in `app_state` (`default_subscription_cap`, `default_unseen_cap`) and change with one `UPDATE`. A missing or non-numeric value falls back to 50 and 10, never to "unlimited".
- **`user_caps`** `(user_id, total_cap, unseen_cap, note, created_at)`: optional per-user overrides. A `null` in a column means "use the default"; values are 0 to 10000. RLS is on with no policies, and all access is revoked from `anon` and `authenticated`.
- Lowering a limit never removes anything a user already follows; it only refuses new follows until they are back under it.

### Where the rules are enforced
- **`subscribe_to_novel`** does the whole follow action in one transaction. A per-user advisory lock stops two simultaneous adds by one user from both slipping under a limit, and a shared lock on the novel row stops a last-follower delete from removing it mid-way.
- A **`BEFORE INSERT` trigger** on `user_subscriptions` (`trg_enforce_subscription_limits`) applies the same two limits to every other way a row can be inserted, and raises `subscription_limit_reached` or `unseen_limit_reached`.
- An **`AFTER DELETE` trigger** on `user_subscriptions` (`trg_drop_unseen_novel`) deletes a never-seen novel when its last follower goes (an unfollow or a deleted account). It locks the novel row first and looks for followers afterwards, so a follower who is mid-insert is never lost. A novel the scraper has seen is kept.

### Functions
| Function | What it does |
|---|---|
| `subscribe_to_novel(p_user_id, p_web_id, p_slug)` | follows a novel and returns `added`, `already_subscribed`, `limit_reached` or `unseen_limit_reached`. Order: already following? → total limit → (for a novel that does not exist yet or is still never-seen) never-seen limit → create the novel without `latest_chap` and with `updated_at = now()` → link the user. A refused add leaves no novel row behind. Executable only by `service_role` |
| `get_subscription_limits(p_user_id)` | returns `total_cap` and `unseen_cap` for the user: their `user_caps` value if it has one, else the default. Executable only by `service_role` |
| `_state_int(p_key, p_fallback)` | reads a whole-number setting from `app_state`, with the fallback for a missing or non-numeric value. Internal; executable only by `service_role` |
| `enforce_subscription_limits()`, `drop_unseen_novel_without_followers()` | the two trigger functions. Run by the triggers only; no API role can execute them |

## Permissions
Applied with [`migrations/004_lock_down_grants.sql`](migrations/004_lock_down_grants.sql) (safe to run twice) and undone by [`migrations/004_lock_down_grants_rollback.sql`](migrations/004_lock_down_grants_rollback.sql), which restores the open state of the six original tables only and keeps everything added later closed. Checked by [`migrations/004_lock_down_grants_tests.sql`](migrations/004_lock_down_grants_tests.sql) and the reusable [`migrations/grant_test.sql`](migrations/grant_test.sql).

- `anon` and `authenticated` hold **no privileges** on any table, sequence or function in `public`. The bot and the scraper use the secret key (`service_role`) and are unaffected. The two roles keep `USAGE` on the schema itself, which the REST layer needs to describe it.
- Default privileges for objects created by `postgres` (and by `supabase_admin`, where the SQL editor is allowed to change that) no longer grant anything to those roles, so new tables start closed. **New functions do not:** Postgres lets every role run a new function through `PUBLIC` unless it is revoked. Every migration that creates a function must end with `REVOKE ALL ON FUNCTION ... FROM PUBLIC, anon, authenticated;` and `GRANT EXECUTE ON FUNCTION ... TO service_role;`.
- **`grant_test.sql`** lists every privilege `anon` or `authenticated` holds in `public`: table privileges, column-level grants, sequences and functions (extension-owned functions are skipped). An **empty result means pass.** Run it after every migration.
- When a webapp exists, grant access back narrowly, one table and one operation at a time and together with row level security policies. Do not undo this migration wholesale.

## Registration controls (migration 005)
- **Settings in `app_state`:** `registration_mode` (`open`, `invite` or `closed`; anything else counts as closed), `max_users` (new registrations are refused at this many users; a non-numeric value falls back to 100, never unlimited), `invite_code` (invite mode only; empty means nobody can register), `sending_paused` (anything except `false` pauses sending), `reregister_cooldown_hours` (24).
- **`banned_telegram_ids`** `(telegram_user_id pk, reason, banned_at)`: ids that can never register. Row level security on, no policies, closed to `anon` and `authenticated`.
- **`recent_deletions`** `(telegram_user_id pk, deleted_at)`: written by an AFTER DELETE trigger on `users` for every deleted account, and purged hourly by the pg_cron job `purge-recent-deletions` (cooldown plus one hour). Holds a Telegram id for about a day: say so in the privacy note.
- **Functions** (all executable only by `service_role`): `registration_check`, `ban_telegram_user` (adds the id and returns the account id so the caller can delete it), `unban_telegram_user`, `forgive_deletion`, `user_counts`, `_state_text`. Trigger functions: `enforce_registration_rules` (BEFORE INSERT on `users`: banned, cooldown, closed, full, under one lock) and `record_account_deletion`.
- Tests: `docs/migrations/005_registration_controls_tests.sql` (82 checks), rollback `005_registration_controls_rollback.sql`.
