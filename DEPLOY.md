# Deploying

Three parts deploy differently. The website deploys itself; the backend is one command.

| Part                        | Where                    | How it deploys                                                                                               |
| --------------------------- | ------------------------ | ------------------------------------------------------------------------------------------------------------ |
| Website (`web/`)            | Vercel                   | Automatically on every merge to `main`. Pull requests get preview links (login doesn't work on previews).    |
| API and worker (`backend/`) | Railway                  | `scripts/deploy-backend.sh` after merging backend changes.                                                   |
| Database schema             | Neon (production branch) | Inside the script, before the new code starts.                                                               |
| Cloud sandbox image         | E2B                      | `scripts/deploy-backend.sh --sandbox` when the template's or the scanner's packages, or `sandbox/`, changed. |

## Deploying the backend

```bash
git switch main && git pull
scripts/deploy-backend.sh            # add --sandbox when the sandbox image must change
scripts/deploy-backend.sh --no-worker  # API-only change: runs going on keep going
```

The script refuses to run from anything but an up-to-date, clean `main` (untracked files
too: `railway up` uploads the folder, and `backend/.railwayignore` keeps `.env` and tests
out), then:

1. refuses while a run is going on, unless `--no-worker` (or `--force`): redeploying the
   worker stops its runs;
2. with `--sandbox`: builds a new sandbox image named after the commit
   (`mas-sandbox-<sha>`) and points the worker's `E2B_TEMPLATE` at it, so runs already
   going keep the image they started on;
3. migrates the production database;
4. uploads `backend/` to Railway and deploys the API and the worker;
5. waits for this commit's deployment of each (20 minutes at most), then checks `/health`,
   which includes the worker's heartbeat.

**Runs during a worker redeploy:** the old worker gets a shutdown signal, marks its runs
"interrupted" and puts their jobs back on the queue; the new worker resumes each from its
last finished step. For that the old worker needs a few seconds before it is killed: set
the Railway variable `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=30` on the `worker` service
(the worker's own grace period is 20 s, `worker_soft_shutdown_timeout`).

Both services log JSON (`LOG_FORMAT=json`): each line names its run (`ticket`,
`feature_id`, `agent_run_id`), so `railway logs --service worker --json` can be filtered
to one run.

**Railway setup:** project `agent-dev-team`, region Southeast Asia (next to the Neon
database in Singapore), services `api` (public domain), `worker` (start command
`celery -A workers.celery_app worker --loglevel=info`) and `Redis`. The CLI must be logged
in and linked from `backend/`: `cd backend && railway login && railway link`.

**Why this order:** new code expects the new database tables. Deploying code before its
migration breaks the requests that use them until the migration runs.

**Migrations must work with the code already running** (expand, then contract): for a
minute the old API and worker run against the new schema. Add columns nullable or with a
server default, add tables and indexes freely; drop or rename a column only in a later
deploy, after no running code reads it. Every migration waits at most 5 s for a lock
(`alembic/env.py`) and then fails instead of stalling the site: just run it again. On
main, migrations use `DATABASE_URL_DIRECT` (Neon's direct endpoint) when it is set in
`backend/.env`.

## When something goes wrong

- **A deploy failed:** `railway logs --service api` (or `worker`). Fix forward, or roll back
  to the previous deployment in the Railway dashboard.
- **A migration must be undone:** `cd backend && uv run alembic -x target=main downgrade -1`,
  then deploy the previous code.
- **Health is degraded:** `/health` names the failing service (database, Redis, R2, GitHub,
  OpenRouter, Jira).

## Secrets

Never in the repository. Local: `backend/.env` and `web/.env.local` (names in
`.env.example`). Production: Railway variables (backend) and Vercel environment variables
(website). Note that `backend/.env`'s `DATABASE_URL` is the production database: tests and
`orchestrator.try_run` use `DATABASE_URL_TEST` unless told otherwise.

## Database backups

`.github/workflows/backup.yml` dumps the production database every Sunday night (and on
demand: Actions → backup → Run workflow), encrypts it with [age](https://age-encryption.org)
and uploads it to R2 under `db-backups/`. The newest 8 are kept.

One-time setup (owner):

1. `age-keygen -o backup-key.txt` on your own machine. Keep `backup-key.txt` offline (it
   is the only way to open a backup); the `# public key: age1...` line is the recipient.
2. Repo secrets: `BACKUP_DATABASE_URL` (Neon → production branch → direct, unpooled
   connection string), `BACKUP_AGE_RECIPIENT` (the age1... key), and the four `R2_*`
   values the backend uses.
3. Run the workflow once by hand and check a file appears in R2.

Restore (into a scratch Neon branch first, never straight over production):

```sh
aws s3 cp s3://$R2_BUCKET/db-backups/<name>.dump.age . --endpoint-url https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com
age --decrypt -i backup-key.txt <name>.dump.age > backup.dump
pg_restore --no-owner --no-privileges --clean --if-exists -d "$SCRATCH_DATABASE_URL" backup.dump
```

Destructive migrations: downgrading past `91f04ecfb962` drops the Better Auth tables
(every login). Take a backup before any `alembic downgrade`.
