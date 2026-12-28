#!/usr/bin/env bash
# Deploy a commit to the Docker host that serves bim-guard.xyz.
#
#   scripts/deploy.sh [COMMIT]     deploy a pushed commit (default: origin/main)
#   scripts/deploy.sh rollback     go back to the image that ran before
#
# Builds from a clean export of the commit, so your working folder is never
# read or changed. Settings come from .env and docker/supabase/.env in the main
# checkout, or in BIM_GUARD_CONFIG_DIR. Only the app, worker and Redis are
# replaced; the database and the other services keep running.
set -euo pipefail

cd "${BIM_GUARD_REPO:-$(dirname "${BASH_SOURCE[0]}")/..}"
CONFIG_DIR="${BIM_GUARD_CONFIG_DIR:-$(cd "$(git rev-parse --git-common-dir)/.." && pwd)}"
RELEASES="${BIM_GUARD_RELEASES:-$HOME/.bim-guard/releases}"
BACKUPS="${BIM_GUARD_BACKUPS:-$HOME/.bim-guard/backups}"
PORT="${PORT:-8000}"

say() { printf '==> %s\n' "$*"; }

compose() { docker compose -p bim-guard --project-directory "$RELEASE" -f "$RELEASE/docker-compose.yml" -f "$RELEASE/docker-compose.override.yml" "$@"; }

wait_healthy() {
  for _ in $(seq 1 60); do
    if curl -fsS -m 5 "http://localhost:$PORT/api/health" 2>/dev/null | grep -q '"status":"ok"'; then return 0; fi
    sleep 2
  done
  return 1
}

rollback() {
  docker image inspect bim-guard:previous >/dev/null
  RELEASE="$(cat "$RELEASES/current")"
  say "Rolling back to bim-guard:previous"
  compose stop worker || true
  BIM_GUARD_IMAGE=bim-guard:previous compose up -d --no-deps bim-guard
  wait_healthy && say "Previous version is running. The worker is stopped." || { say "The previous version is not healthy either"; exit 1; }
}

mkdir -p "$RELEASES" "$BACKUPS"
chmod 700 "$BACKUPS"
if [ "${1:-}" = "rollback" ]; then rollback; exit; fi

git fetch -q origin
SHA="$(git rev-parse --verify "${1:-origin/main}^{commit}")"
git merge-base --is-ancestor "$SHA" origin/main || { say "$SHA is not on origin/main"; exit 1; }
SHORT="${SHA:0:12}"
RELEASE="$RELEASES/$SHORT"
export BIM_GUARD_IMAGE="bim-guard:$SHORT" BIM_GUARD_COMMIT="$SHA"

say "Exporting $SHORT"
mkdir -p "$RELEASE"
git archive "$SHA" | tar -x -C "$RELEASE"
ln -sf "$CONFIG_DIR/.env" "$RELEASE/.env"
ln -sf "$CONFIG_DIR/docker/supabase/.env" "$RELEASE/docker/supabase/.env"

# The website's login key is built into it, so a wrong one breaks sign-in and
# uploads while the server still reports that it is healthy.
say "Checking the website's login key"
compose config --format json | python3 -c '
import json, sys, urllib.request
args = json.load(sys.stdin)["services"]["bim-guard"]["build"]["args"]
request = urllib.request.Request(args["VITE_SUPABASE_URL"] + "/auth/v1/settings", headers={"apikey": args["VITE_SUPABASE_ANON_KEY"], "User-Agent": "bim-guard-deploy"})
try:
    urllib.request.urlopen(request, timeout=20)
except OSError as error:
    sys.exit(f"The login service refused VITE_SUPABASE_ANON_KEY ({error}). Fix it in .env.")
'

say "Building $BIM_GUARD_IMAGE"
compose build bim-guard
# Load the whole app and worker before the live site is touched. This catches a
# missing package or a system library that is too old.
docker run --rm -e SUPABASE_URL= -e SUPABASE_KEY= --entrypoint python "$BIM_GUARD_IMAGE" -c \
  "import ifcopenshell.geom, app.main, app.workers.arq_worker; print('The image starts')"

BACKUP="$BACKUPS/postgres-$(date -u +%Y%m%dT%H%M%SZ)-before-$SHORT.dump"
say "Backing up the database to $BACKUP"
(umask 077 && docker exec supabase-db pg_dump -U postgres -Fc postgres > "$BACKUP")
test -s "$BACKUP"

say "Applying migrations"
(cd "$RELEASE" && python3 scripts/migrate_production.py --apply --force-fallback)

if RUNNING="$(docker inspect bim-guard-app --format '{{.Image}}' 2>/dev/null)"; then docker tag "$RUNNING" bim-guard:previous; fi
echo "$RELEASE" > "$RELEASES/current"

say "Starting"
compose up -d --no-deps redis
compose up -d --no-deps bim-guard worker
if ! wait_healthy || ! curl -fsS "http://localhost:$PORT/api/health" | grep -q "$SHA"; then
  say "The new version is not healthy"
  compose logs --tail 60 bim-guard || true
  rollback
  exit 1
fi
docker tag "$BIM_GUARD_IMAGE" bim-guard:latest
say "Running $SHORT. To undo: scripts/deploy.sh rollback"
