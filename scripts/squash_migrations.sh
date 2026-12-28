#!/usr/bin/env bash
# Fold every migration into one baseline that matches the dev database.
#
#   scripts/squash_migrations.sh <version>      e.g. 20261228130000
#
# Allowed only while the site is a development environment (see "Schema
# Migrations" in CLAUDE.md). Run it when the database and supabase/migrations/
# agree. It rewrites the folder and the list of applied versions; it changes no
# table. Afterwards run scripts/check_fresh_database.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
VERSION="${1:?Give a version, for example $(date -u +%Y%m%d%H%M%S)}"
[[ "$VERSION" =~ ^[0-9]{14}$ ]] || { echo "The version must have 14 digits"; exit 1; }
FOLDER=supabase/migrations
FILE="$FOLDER/${VERSION}_baseline.sql"
# Rows every install needs. Rules are not among them: they come from rule packs.
REFERENCE=(role_permissions rule_check_categories rule_check_category_properties)

db() { docker exec -i supabase-db "$@"; }

applied="$(db psql -U postgres -Atc "select version from supabase_migrations.schema_migrations order by 1")"
files="$(find "$FOLDER" -name '*.sql' -exec basename {} \; | cut -d_ -f1 | sort)"
[ "$applied" = "$files" ] || { echo "The database and $FOLDER disagree. Apply or remove migrations first."; exit 1; }

new="$(mktemp)"
{
  echo "-- The whole public schema, and the rows every install needs."
  echo "-- Made by scripts/squash_migrations.sh from the dev database. Later migrations build on it."
  echo
  db pg_dump -U postgres -d postgres --schema=public --schema-only --no-owner --no-privileges --no-tablespaces
  echo
  echo "-- New projects belong to this organization until someone chooses another."
  echo "INSERT INTO public.organizations (id, name, slug) VALUES (1, 'Default Organization', 'default') ON CONFLICT DO NOTHING;"
  echo "SELECT pg_catalog.setval(pg_get_serial_sequence('public.organizations', 'id'), 1, true);"
  echo
  args=(); for table in "${REFERENCE[@]}"; do args+=(-t "public.$table"); done
  db pg_dump -U postgres -d postgres --data-only --column-inserts --no-owner --no-privileges "${args[@]}"
} | grep -vE '^\\(un)?restrict ' | sed 's/^CREATE SCHEMA public;$/CREATE SCHEMA IF NOT EXISTS public;/' > "$new"

find "$FOLDER" -name '*.sql' -delete
mv "$new" "$FILE"
chmod 644 "$FILE"
db psql -U postgres -v ON_ERROR_STOP=1 -q --single-transaction <<SQL
DELETE FROM supabase_migrations.schema_migrations;
INSERT INTO supabase_migrations.schema_migrations (version, name) VALUES ('$VERSION', 'baseline');
SQL
echo "Wrote $FILE ($(wc -l < "$FILE") lines)"
