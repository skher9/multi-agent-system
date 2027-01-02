#!/usr/bin/env bash
# Deploy the backend in the only safe order: database migration first, then the API and
# the worker. See DEPLOY.md.
#
#   scripts/deploy-backend.sh               # migrate, redeploy, check health
#   scripts/deploy-backend.sh --sandbox     # also build a new cloud sandbox image first
#   scripts/deploy-backend.sh --no-worker   # API only: runs going on keep going
#   scripts/deploy-backend.sh --force       # redeploy the worker even while runs are live
#
# Redeploying the worker stops its runs (each goes back on the queue and resumes), so it
# refuses while any run is live unless --force.
set -euo pipefail
cd "$(dirname "$0")/.."

API_URL="https://api-production-fb5a3f25.up.railway.app"
WAIT_SECONDS=1200 # a build and a deploy take ~5 minutes; give up after 20
fail() { echo "✗ $*" >&2; exit 1; }
step() { echo; echo "▸ $*"; }

sandbox=false worker=true force=false
for arg in "$@"; do
  case "$arg" in
    --sandbox) sandbox=true ;;
    --no-worker) worker=false ;;
    --force) force=true ;;
    *) fail "unknown option: $arg (use --sandbox, --no-worker, --force or nothing)" ;;
  esac
done
$sandbox && ! $worker && fail "--sandbox changes the worker's image: drop --no-worker"

step "Checking you're deploying what's on GitHub"
[ "$(git branch --show-current)" = "main" ] || fail "switch to main first"
# Untracked files too: railway up uploads the folder as it is, not the commit
[ -z "$(git status --porcelain)" ] || fail "commit, stash or remove your local changes first"
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || fail "run git pull first"
sha="$(git rev-parse --short HEAD)"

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
  # A new image under its own name: runs in progress keep using the old one
  template="mas-sandbox-$sha"
  step "Building the cloud sandbox image $template (template or scanner packages changed)"
  (cd backend && uv run python -c "
import sys
from api.config import get_settings
from services.sandbox_e2b import build_template
key = get_settings().e2b_api_key
assert key, 'E2B_API_KEY is not set in backend/.env'
print('Built template:', build_template(key.get_secret_value(), sys.argv[1]))
" "$template")
  (cd backend && railway variables --service worker --set "E2B_TEMPLATE=$template" --skip-deploys >/dev/null)
fi

step "Migrating the production database (before the code that needs it)"
(cd backend && uv run alembic -x target=main upgrade head)

services=(api)
$worker && services+=(worker)
step "Deploying ${services[*]} (uploads backend/ as it is on main)"
# Railway commands run from backend/: that's the folder linked to the Railway project.
cd backend
for service in "${services[@]}"; do
  railway up . --path-as-root --service "$service" --detach -m "$sha" >/dev/null
done

# This deploy's deployment of a service (the one whose message is this commit): its status
status_of() {
  railway deployment list --service "$1" --json 2>/dev/null | python3 -c '
import json, sys
sha = sys.argv[1]
mine = [d for d in json.load(sys.stdin) if (d.get("meta") or {}).get("cliMessage") == sha]
print(max(mine, key=lambda d: d["createdAt"])["status"] if mine else "QUEUED")
' "$sha"
}

step "Waiting for ${services[*]} to finish (at most $((WAIT_SECONDS / 60)) minutes)"
deadline=$((SECONDS + WAIT_SECONDS))
for service in "${services[@]}"; do
  while true; do
    status="$(status_of "$service" || echo UNKNOWN)" # a CLI hiccup: ask again
    case "$status" in
      SUCCESS) echo "  $service: deployed"; break ;;
      FAILED | CRASHED | REMOVED) fail "$service deploy $status: railway logs --service $service" ;;
    esac
    [ "$SECONDS" -lt "$deadline" ] || fail "$service still $status after $((WAIT_SECONDS / 60)) minutes"
    sleep 15
  done
done

step "Checking health (the API, and the worker's heartbeat)"
# /health caches for 30 s and the worker beats every 30 s: wait for fresh answers
sleep 45
curl -fsS --max-time 20 "$API_URL/health" >/dev/null || fail "health check failed: open $API_URL/health"
echo "✓ Backend deployed and healthy ($sha)"
