# Deployment

How ScrollPing runs in production. Two programs, two homes:

| Program | Home | How it runs |
|---|---|---|
| **Scraper** (`main.py`) | GitHub Actions, `.github/workflows/scraper.yml` | one pass per run, started hourly by cron-job.org (GitHub's own schedule as backup) |
| **Bot** (`src/bot.py`) | a Render free web service, `render.yaml` | always on, long polling, kept awake by an external timer |

CI (`tests.yml`) runs the test suite on every push, independent of both. A small external service (cron-job.org) provides the timers that the free tiers lack: one job starts the scraper, another keeps the bot awake.

## The scraper on GitHub Actions
`.github/workflows/scraper.yml` runs one scrape-and-notify pass of `main.py`. Its triggers:

| Trigger | When | Role |
|---|---|---|
| `workflow_dispatch`, called by **cron-job.org** through GitHub's API | every hour, at minute 5 | **primary** |
| `schedule` (GitHub's own cron) | every hour, at minute 35 (UTC) | **backup** |
| `workflow_dispatch` from the "Run workflow" button | on demand | manual runs and testing |

Why this shape: GitHub's `schedule` trigger is best effort. Runs start late under load, slots get dropped, gaps of an hour or more happen, and in a public repository it is switched off after 60 days without repository activity, silently. A workflow started through the API is a different event type and is not subject to that schedule queue; in practice it starts within seconds. It is not guaranteed (the job still waits for a runner), so GitHub's own schedule stays as a safety net. The run list says which trigger started each run: `scraper (workflow_dispatch)` or `scraper (schedule)`.

Running twice an hour is safe: every run compares against the database and only notifies on a change, so a second run right after the first finds nothing new and never double-sends. A `concurrency` group (`scraper`, `cancel-in-progress: false`) makes a slow run delay the next one instead of overlapping it. Note that GitHub keeps at most **one** waiting run per group: if a third arrives while one runs and one waits, the older waiting run is cancelled. That is fine here, because every run is idempotent (the queue's unique key and the claim function stop double sends), and the workflow's `timeout-minutes` stays below the database's 30-minute stale-row recovery.

- **Secrets** (repository secrets): `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `TELEGRAM_BOT_TOKEN`, and `ADMIN_TELEGRAM_USER_IDS` (comma-separated Telegram ids that receive site-failure alerts and the daily digest; if the secret is missing or empty both are simply skipped). `database.py` insists on `SUPABASE_PUBLISHABLE_KEY` at import, which the scraper never uses, so the workflow sets a dummy value inline.
- **Failure visibility:** `main.py` exits non-zero when a run fails (a missing or rejected Telegram token, an unexpected error while sending, or a failed log insert), so the run goes red and GitHub emails the owner. Smaller problems (one site down, some users unreachable) do not turn a run red; they show up in the per-site health row, the admin alert after three failed runs, and the daily digest.
- **Logs are public** (the repository is), so a run prints counts only: sites ok/degraded/failed/skipped, queue numbers, and the delivery summary. Never ids, titles or message text.
- **Cadence:** hourly matches what the IP-viability test was built around and is polite to the sites. It can be tightened later by changing the cron-job.org schedule only.

### Setting up the external trigger
1. **Create a fine-grained personal access token** (GitHub → Settings → Developer settings): resource owner = you, **only this repository**, repository permission **Actions: Read and write**, nothing else, and the longest expiry offered (at most one year). It can start workflow runs but cannot read code or secrets, so a leak is low-impact. Note the expiry date somewhere you will see it.
2. **Test it once from a terminal** before configuring anything else (expect HTTP 204 and an empty body; `-i` shows the status line):
   ```bash
   curl -i -X POST \
     -H "Authorization: Bearer <token>" \
     -H "Accept: application/vnd.github+json" \
     -H "X-GitHub-Api-Version: 2022-11-28" \
     -d '{"ref":"main"}' \
     https://api.github.com/repos/Hrithik-Vish/ScrollPing/actions/workflows/scraper.yml/dispatches
   ```
   A run named `scraper (workflow_dispatch)` should appear in the Actions tab within seconds.
3. **In cron-job.org** create a job with that URL, request method **POST**, the three headers above, request body `{"ref":"main"}`, schedule **every hour at minute 5**, and **notifications on failure** enabled. A successful call returns 204. If GitHub answers 403 about a missing `User-Agent`, add a `User-Agent: scrollping-cron` header. 401/403 later usually means the token expired.
4. Do not delete the backup schedule in `scraper.yml`.

When the token expires the external trigger fails, cron-job.org emails you, and the GitHub schedule keeps the scraper running late but alive until you renew the token. The token is also an item for the security review: it lives on a third-party service.

## The bot on Render
The bot gets messages by long polling (outgoing requests only), so it needs no public URL of its own. A Render **web service**, however, must listen on a port, and on the free plan it **spins down after 15 minutes without inbound requests**, which would stop the bot. So the bot also serves a tiny page, `src/health.py`:

```
GET or HEAD  /  or  /health   ->  200 "ok" while the bot is running, 503 "bot not running" otherwise
```

It listens on `HEALTH_PORT`, or on `PORT`, which Render sets (10000 by default); with neither set (a local run) no port is opened. It serves nothing else and never includes anything about users, counts or secrets. A timer that requests `/health` every 5 minutes does two jobs: it keeps the service awake, and it reports when the bot is down (`post_init` marks the bot running once polling is up; `post_shutdown` clears it, and `healthCheckPath` lets Render restart an unhealthy instance too).

### How it deploys
`render.yaml` is a Render Blueprint: a free Python web service that runs `pip install -r requirements.txt` then `python -m src.bot`, with `/health` as its health check and `autoDeployTrigger: checksPass`, so a push to `main` redeploys only when the repository's CI (`tests.yml`) is green. The Python version comes from `.python-version` (3.12, the version CI tests; Render's own default is newer). Tests, docs and `main.py` are part of the same repo, but only the bot's start command runs. A redeploy restarts the bot, with a short gap.

### One-time setup
1. In Render: **New → Blueprint**, connect the GitHub repository and apply. (Or create a **Web Service** by hand: runtime Python, plan Free, the same build and start commands, health check path `/health`.)
2. Enter the four environment variables when prompted (they are `sync: false`, so never committed): `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SUPABASE_PUBLISHABLE_KEY` (any value; `database.py` requires it) and `TELEGRAM_BOT_TOKEN`.
3. Watch the deploy logs: the health endpoint should start and polling begin. Open `https://<service-name>.onrender.com/health` (it should say `ok`), then send `/start` to the bot.
4. **Keep it awake:** in cron-job.org create a job that does a GET to that `/health` URL **every 5 minutes** (the sleep timer is 15, so 5 leaves room for a missed ping), and turn on failure notifications. A 503 counts as a failure, so you are emailed when the bot stops.

### Rules of the road
- **Only one bot process may poll at a time.** If the local dev bot runs while the Render service does, Telegram answers `Conflict: terminated by other getUpdates request` and the two keep knocking each other off. Stop the local bot first (or use a second bot token for development). A brief Conflict line in the logs during a Render redeploy, while the old and new instance overlap, is also possible.
- **The free plan has 750 instance hours per month per workspace.** One service awake around the clock uses about 720 to 744 of them, which fits, but *every* free web service in the same workspace shares the budget. If it runs out, Render suspends them all until the next month, the bot included. Do not leave other free web services running in the same workspace (a sleeping one costs little, but a busy one adds up), or put them in another workspace.
- **Rotate secrets in two places** when they change: Render's environment variables (bot) and the GitHub repository secrets (scraper). Changing an env var restarts the service.
- A restart only forgets in-memory state: a half-finished `/add` (the user just sends `/add` again) and the rate limiter's buckets. Everything else lives in the database.
- Log output never contains the bot token: `httpx` request logging is kept at WARNING.
- The first request after a spin-down is slow (the service has to start), which is another reason the 5-minute ping matters. The free instance is small (a fraction of a CPU, 512 MB), which is plenty for this bot.

### Risks and fallbacks
- Keeping a free service awake with a timer leans on free-tier behaviour that Render can change, and some people consider it against the spirit of the free plan. The clean fix is the paid always-on plan, which needs no timer and no `/health` ping (the page can stay; it still gives a monitor something to check).
- If Render ever becomes unsuitable, the bot is one ordinary Python process that needs outbound internet and four environment variables; any always-on host that can run `python -m src.bot` works the same way. (A Hugging Face Space was considered first and dropped when the free tier stopped covering Docker Spaces.)
- Switching the bot from polling to webhooks, so a Telegram message wakes a sleeping service and no timer is needed, is possible but changes tested code and was not chosen for V1.

## Rolling out the V1 burn-in (order matters)
1. **Database first.** Run `docs/migrations/001_v1_burnin.sql` in the Supabase SQL editor (safe to run twice; if you ran an earlier version of it, also run `docs/migrations/002_raise_attempt_cap.sql`, which raises the delivery attempt cap from 5 to 24), then the checks in `docs/migrations/001_v1_burnin_tests.sql` block by block; every row must say `ok = true` and the cleanup block must end with `0 / 0 / 0`. The migration only **adds** things, so the code that is live today keeps working against the new schema.
2. **Add the repository secret** `ADMIN_TELEGRAM_USER_IDS` (and put it in your local `.env`).
3. **Preview, then run it locally before merging** (the step-by-step runbook, with the expected output of every step, is [[burnin]]). `python -m scripts.preview_run` shows what a run would do without writing or sending anything. Then, with your real `.env`, `python main.py` does exactly what a scheduled run does, against your real database and Telegram. Nothing needs to be pushed for that. On the first run expect: titles are filled in for every tracked novel, site health rows appear, and anything newer than the database's chapters is queued and delivered once. Run it a second time straight away: it must find nothing new and send nothing. Optionally run the two manual smoke tests (`docs/pytest.md`).
4. **Merge to `main`.** This starts two things at once: the bot redeploys on Render when CI passes, and the next scheduled scraper run uses the new code. Watch the first few runs in the Actions tab and the admin digest.
5. **Rolling back.** Revert the merge; the old code works with the new schema. Be aware that rows already in `pending_notifications` are then no longer delivered or recovered (the old code does not know the queue); they expire on their own through the retention job, and the novels they refer to were already advanced, so those few alerts would be lost. This is another reason to do the local run first.

## Rolling out the follow limits and the permission lockdown (migrations 003 and 004)
Order matters.
1. **Back up and rehearse.** Take a database dump, then apply both migrations on a throwaway project and run their test scripts there (`003_subscription_rules_tests.sql`, `004_lock_down_grants_tests.sql`, `grant_test.sql`).
2. **003 before the code.** Run `docs/migrations/003_subscription_rules.sql` in the SQL editor of the real project. The code that is live keeps working: the total limit is the same 50, and the never-seen limit starts at 1000, which that code never reaches. If the script stops with a message about the cron jobs, follow the instructions in its header.
3. **Deploy the code** that calls `subscribe_to_novel` (the bot redeploys on Render when CI passes) and check that adding a novel still works.
4. **Lower the never-seen limit:** `update public.app_state set value = '10', updated_at = now() where key = 'default_unseen_cap';`. A different limit for one person is a row in `user_caps`.
5. **004 next**, then `docs/migrations/grant_test.sql` (an empty result means pass). Confirm the bot answers and that one scraper run still passes: both use the secret key, which 004 does not touch.
6. **Rolling back** goes in the reverse order: `004_lock_down_grants_rollback.sql`, then the previous code, then `003_subscription_rules_rollback.sql`. Rolling back 003 also drops `user_caps` and puts the two cron commands it saved back.

## Related notes
[[bot]] · [[main]] · [[admin]] · [[pytest]] · [[schema]]

The order of a release and how to roll it back is in [[release-process]].

## Rolling out registration controls and /admin (migration 005)
1. **Rehearse.** On the throwaway project run `docs/migrations/005_registration_controls.sql`, then the blocks of `005_registration_controls_tests.sql` one at a time (every row `ok = true`), then `grant_test.sql` (empty result).
2. **005 before the code.** Run `005_registration_controls.sql` in the SQL editor of the real project. The live code keeps working (mode `open`, limit 100). Change the seeds if you want (`/admin` can do it later).
3. **Add `ADMIN_TELEGRAM_USER_IDS` to the bot service in Render** (comma-separated Telegram ids; the scraper already has it as a GitHub secret). Without it `/admin` answers like an unknown command and there is no backlog alarm.
4. **Deploy the code** (merge to `main`; Render deploys after CI passes), then send `/admin` from your account: you should get the list of admin commands. A second account must get the normal unknown-command answer.
5. **Rolling back:** the previous code first, then `005_registration_controls_rollback.sql` (drops the ban list and the cooldown records).
6. Dispatch checks the switch on every run: `/admin pause` then trigger a run and look for `sending is paused by the admin switch`; `/admin resume` to undo.

## Structural checks and the contact address
- Run `docs/migrations/schema_checks.sql` in the SQL editor after any migration that adds a table (and before each launch step). An **empty result** means every foreign key to `users` cascades and account deletion is complete. Rows are listed only for problems; a row about leftover sign-up accounts is informational.
- The address in the privacy note is `CONTACT_EMAIL` in `src/bot.py` (one place) and `docs/privacy.md`. Replace the example address in both before the public launch; `tests/test_hardening.py` fails if the two differ.
- Logs never contain exception messages: failures print the error class and where they happened. For one local run that needs the full traceback set `SCROLLPING_DEBUG=1` (masked). Do not set it in GitHub Actions.

## Repository files and GitHub settings (SA-006, SA-011, SA-012, SA-027)
- **Workflows are pinned.** Every action in `.github/workflows` is pinned to a full commit SHA with the tag in a comment, and every workflow has a read-only token. Dependabot (`.github/dependabot.yml`) opens one weekly pull request per outdated action or Python package; review each one, because the scraper job and the bot run with secrets.
- **Two requirements files.** `requirements.txt` is runtime only (scraper job and Render). `requirements-dev.txt` adds pytest and is what CI and the dev container install, so a test package is never present where the secrets are. Locally use `pip install -r requirements-dev.txt`.
- **Secrets live in a GitHub Environment.** `scraper.yml` runs its job in the environment `production`. Set it up in this order, so nothing stops working in between:
  1. Settings > Environments > New environment `production`; *Deployment branches and tags*: **Selected branches: `main`**; no required reviewers (they would block the unattended runs).
  2. Add the secrets `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `TELEGRAM_BOT_TOKEN`, `ADMIN_TELEGRAM_USER_IDS` (and `HEARTBEAT_URL` when you have one) to that environment.
  3. Merge the workflow change and watch one run succeed (repository-level secrets still work until step 4).
  4. Delete the repository-level secrets and any stray empty environment. A run started on a branch other than `main` can no longer read any secret.
- **The leftover capture workflow** (`runner_capture_test.yml`, SA-012) is a one-off experiment: delete it and `scripts/runner_capture_check.py` with `git rm`. Until then it is locked down like the others (read-only token, pinned, no secrets, no artifact upload).
- **Dead-man's switch.** See *The dead-man's switch* in [[main]]: create a monitor, expect one ping per hour, grace 2 to 3 hours, and store its URL as the `HEARTBEAT_URL` secret. cron-job.org failure emails cover a rejected dispatch; the monitor covers everything else.
