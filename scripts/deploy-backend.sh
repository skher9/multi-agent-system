#!/usr/bin/env bash
# Deploy the backend in the only safe order: database migration first, then the API and
# the worker. See DEPLOY.md.
#
#   scripts/deploy-backend.sh               # migrate, redeploy, check health
#   scripts/deploy-backend.sh --sandbox     # also rebuild the cloud sandbox image first
#   scripts/deploy-backend.sh --no-worker   # API only: runs going on keep going
#   scripts/deploy-backend.sh --force       # redeploy the worker even while runs are live
#
# Redeploying the worker stops its runs (each goes back on the queue and resumes), so it
# refuses while any run is live unless --force.
set -euo pipefail
cd "$(dirname "$0")/.."

API_URL="https://api-production-fb5a3f25.up.railway.app"
fail() { echo "✗ $*" >&2; exit 1; }
step() { echo; echo "▸ $*"; }

step "Checking you're deploying what's on GitHub"
[ "$(git branch --show-current)" = "main" ] || fail "switch to main first"
git diff --quiet && git diff --cached --quiet || fail "commit or stash your local changes first"
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || fail "run git pull first"

sandbox=false worker=true force=false
for arg in "$@"; do
  case "$arg" in
    --sandbox) sandbox=true ;;
    --no-worker) worker=false ;;
    --force) force=true ;;
    *) fail "unknown option $arg" ;;
  esac
done

if $worker && ! $force; then
  step "Checking no run is going on (the worker's redeploy would interrupt it)"
  live=$(cd backend && uv run python -c "
from sqlalchemy import func, select
from api.config import get_settings
from db.models import Feature
from db.session import make_session_factory
from orchestrator.records import STALE_AFTER
url = get_settings().database_url
assert url, 'DATABASE_URL is not set in backend/.env'
with make_session_factory(url.get_secret_value())() as session:
    print(session.scalar(select(func.count()).select_from(Feature).where(
        Feature.status == 'running', Feature.updated_at >= func.now() - STALE_AFTER)))
")
  [ "$live" = "0" ] || fail "$live run(s) going on: wait, or use --no-worker (or --force)"
fi

if $sandbox; then
  step "Rebuilding the cloud sandbox image (template or scanner packages changed)"
  (cd backend && uv run python -c "
from api.config import get_settings
from services.sandbox_e2b import build_template
key = get_settings().e2b_api_key
assert key, 'E2B_API_KEY is not set in backend/.env'
print('Built template:', build_template(key.get_secret_value()))
")
fi

step "Migrating the production database (before the code that needs it)"
(cd backend && uv run alembic -x target=main upgrade head)

services=(api)
$worker && services+=(worker)
step "Deploying ${services[*]} (uploads backend/ as it is on main)"
# Railway commands run from backend/: that's the folder linked to the Railway project.
cd backend
for service in "${services[@]}"; do
  railway up . --path-as-root --service "$service" --detach -m "$(git rev-parse --short HEAD)"
done

step "Waiting for the deploy to finish"
deploy_status() {
  for service in "${services[@]}"; do railway service status --service "$service" 2>&1 | tail -1; done
}
until status=$(deploy_status) && ! grep -qE "BUILDING|DEPLOYING|INITIALIZING|QUEUED|WAITING" <<<"$status"; do
  sleep 15
done
grep -q "FAILED\|CRASHED" <<<"$status" && fail "a deploy failed: railway logs --service api (or worker)"

step "Checking health"
curl -fsS "$API_URL/health" >/dev/null || fail "health check failed: open $API_URL/health"
echo "✓ Backend deployed and healthy"
