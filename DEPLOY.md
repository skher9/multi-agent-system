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
```

The script refuses to run from anything but an up-to-date, clean `main`, then:

1. rebuilds the sandbox image (only with `--sandbox`);
2. migrates the production database;
3. uploads `backend/` to Railway and deploys the API and the worker;
4. waits for both, then checks `/health`.

**Railway setup:** project `agent-dev-team`, region Southeast Asia (next to the Neon
database in Singapore), services `api` (public domain), `worker` (start command
`celery -A workers.celery_app worker --loglevel=info`) and `Redis`. The CLI must be logged
in and linked from `backend/`: `cd backend && railway login && railway link`.

**Why this order:** new code expects the new database tables. Deploying code before its
migration breaks the requests that use them until the migration runs.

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
