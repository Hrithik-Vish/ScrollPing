# Release process

How a change reaches the running service, and how to undo it. Everything here is a setting or a habit, not code.

## The path of a change
1. Work on a branch and open a pull request. The `tests` workflow (job `pytest`) must pass; `main` is protected by a ruleset that blocks force pushes and deletion and requires that check.
2. Merging to `main` deploys the bot on Render only after the CI checks pass (`autoDeployTrigger: checksPass` in `render.yaml`; the dashboard setting *Auto-Deploy: After CI checks pass* must match, and **the dashboard is what actually runs**).
3. The scraper runs from `main` at the next dispatch, in the GitHub Environment `production`, which only `main` may use (see [[deployment]]).

## Order when a change includes a migration
1. Rehearse on the throwaway project: migration, its SQL tests, `grant_test.sql`, `schema_checks.sql` (all must come back clean).
2. Take a database dump first (data only, auth users before public tables; see the restore notes below).
3. Run the migration on the real project **before** the code that needs it is deployed. Every migration here is written so the previous code keeps working while it is applied.
4. Run `grant_test.sql` and `schema_checks.sql` (an empty result is a pass), then merge.
5. Tag the release (for example `v0.1-checkpoint`) so there is a named rollback point.

## Rolling back
- **Code:** redeploy the previous deploy in Render, and `git revert` the merge on `main`.
- **A migration:** roll the code back first, then run the matching rollback file (`005_registration_controls_rollback.sql`, `004_lock_down_grants_rollback.sql`, `003_subscription_rules_rollback.sql`), newest first. Rolling back 005 drops the ban list and the cooldown records.
- **Data:** restore from the dump. Restore the auth users first, then the public tables, both with `SET session_replication_role = replica;` in the same session. The registration trigger would otherwise refuse restored users (cap, ban, cooldown), and the foreign-key checks that would catch a wrong order are skipped by that setting, so afterwards confirm there are no users without an auth user:
  `select count(*) from public.users u left join auth.users a on a.id = u.id where a.id is null;` must be 0.
- A dump is never committed and never uploaded as a workflow artifact (artifacts of a public repository can be downloaded by anyone).

## Checks that belong to a release
`pytest` (CI), `grant_test.sql` and `schema_checks.sql` (empty results), one scraper run that prints `pass` for each site, `/admin status` showing a recent `Last scrape`.
