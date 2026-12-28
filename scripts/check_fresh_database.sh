#!/usr/bin/env bash
# Prove that supabase/migrations/ builds a working database from nothing.
#
# Starts a throwaway Postgres and REST API, applies every migration, starts the
# app on it, and calls every function as an anonymous visitor. Needs Docker.
# Set BIM_GUARD_RULE_PACKS to also check that the rule packs load.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PYTHON="${PYTHON:-.venv/bin/python}"
NAME="bim-guard-fresh-$$"
SECRET="throwaway-secret-for-a-throwaway-database"
CONF="$(mktemp -d)"
cleanup() { docker rm -f "$NAME-web" "$NAME-rest" "$NAME-db" >/dev/null 2>&1 || true; docker network rm "$NAME" >/dev/null 2>&1 || true; rm -r "$CONF"; }
trap cleanup EXIT

docker network create "$NAME" >/dev/null
docker run -d --name "$NAME-db" --network "$NAME" --network-alias db -e POSTGRES_PASSWORD=x supabase/postgres:17.6.1.111 >/dev/null
sql() { docker exec -i "$NAME-db" psql -U postgres -v ON_ERROR_STOP=1 -q "$@"; }
# The image restarts Postgres once while it sets itself up.
for _ in $(seq 60); do [ "$(sql -Atc "select count(*) from pg_roles where rolname in ('anon','service_role','authenticator')" 2>/dev/null)" = 3 ] && break; sleep 1; done
sleep 5
for file in supabase/migrations/*.sql; do
  sql --single-transaction < "$file" >/dev/null || { echo "FAILED: $file"; exit 1; }
done
docker exec -e PGPASSWORD=x "$NAME-db" psql -U supabase_admin -d postgres -qc "alter role authenticator password 'x'"
echo "Migrations applied: $(ls supabase/migrations/*.sql | wc -l | tr -d ' ')"

printf 'server { listen 80; location /rest/v1/ { proxy_pass http://rest:3000/; } }\n' > "$CONF/default.conf"
docker run -d --name "$NAME-rest" --network "$NAME" --network-alias rest -e PGRST_DB_URI="postgres://authenticator:x@db:5432/postgres" \
  -e PGRST_DB_SCHEMAS=public -e PGRST_DB_ANON_ROLE=anon -e PGRST_JWT_SECRET="$SECRET" postgrest/postgrest:v12.2.0 >/dev/null
docker run -d --name "$NAME-web" --network "$NAME" -p 127.0.0.1::80 -v "$CONF/default.conf:/etc/nginx/conf.d/default.conf:ro" nginx:alpine >/dev/null
PORT="$(docker port "$NAME-web" 80 | sed 's/.*://')"

BIM_GUARD_IGNORE_DOTENV=1 FRESH_URL="http://127.0.0.1:$PORT" FRESH_SECRET="$SECRET" "$PYTHON" scripts/check_fresh_database.py
[ "$(docker logs "$NAME-db" 2>&1 | grep -c 'Segmentation fault')" = 0 ] || { echo "FAILED: a call crashed the database"; exit 1; }
echo "A new install works"
