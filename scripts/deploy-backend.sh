#!/usr/bin/env bash
# Deploy the backend in the only safe order: database migration first, then the API and
# the worker. See DEPLOY.md.
#
#   scripts/deploy-backend.sh             # migrate, redeploy, check health
#   scripts/deploy-backend.sh --sandbox   # also rebuild the cloud sandbox image first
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

if [ "${1:-}" = "--sandbox" ]; then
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

step "Deploying the API and the worker (uploads backend/ as it is on main)"
# Railway commands run from backend/: that's the folder linked to the Railway project.
cd backend
railway up . --path-as-root --service api --detach -m "$(git rev-parse --short HEAD)"
railway up . --path-as-root --service worker --detach -m "$(git rev-parse --short HEAD)"

step "Waiting for both to finish"
until status=$(railway service status --service api 2>&1 | tail -1)$(railway service status --service worker 2>&1 | tail -1) \
  && ! grep -qE "BUILDING|DEPLOYING|INITIALIZING|QUEUED|WAITING" <<<"$status"; do
  sleep 15
done
grep -q "FAILED\|CRASHED" <<<"$status" && fail "a deploy failed: railway logs --service api (or worker)"

step "Checking health"
curl -fsS "$API_URL/health" >/dev/null || fail "health check failed: open $API_URL/health"
echo "✓ Backend deployed and healthy"
