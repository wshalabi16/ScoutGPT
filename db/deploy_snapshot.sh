#!/usr/bin/env bash
# Loads the data snapshot into an EMPTY hosted PostgreSQL database (e.g. Neon), the same way CI
# builds its test database: db/schema.sql without the raw events table, then the derived data.
#
#   TARGET_DATABASE_URL='postgresql://owner:password@host/dbname?sslmode=require' bash db/deploy_snapshot.sh
#
# It gives the read-only role a new random password and prints the read-only connection string
# for the web app (READONLY_DATABASE_URL). PostgreSQL clients run in the pgvector Docker image,
# so nothing needs installing besides Docker. Run from Git Bash.
set -euo pipefail

: "${TARGET_DATABASE_URL:?Set TARGET_DATABASE_URL to the connection string of the database owner}"
cd "$(dirname "$0")/.."
IMAGE=pgvector/pgvector:pg16

# Only warnings and errors: schema.sql's "already exists, skipping" notices are expected.
psql() { docker run --rm -i -e PGURL="$TARGET_DATABASE_URL" -e PGOPTIONS="-c client_min_messages=warning" "$IMAGE" \
           sh -c 'psql "$PGURL" -v ON_ERROR_STOP=1 -X -q "$@"' psql "$@"; }

# The release asset and the committed checksum must agree, exactly as CI checks them.
sha256sum --check db/snapshot.sha256

if [[ "$(psql -Atc "SELECT to_regclass('public.matches') IS NULL")" != "t" ]]; then
  echo "The target database already has ScoutGPT tables. Use an empty database, or reset this one" >&2
  echo "(this deletes everything in it) with: DROP SCHEMA public CASCADE; CREATE SCHEMA public;" >&2
  exit 1
fi

# Create the read-only role with a strong random password before schema.sql runs: managed hosts
# such as Neon reject schema.sql's local default password. Letters and digits only, so the
# password needs no escaping in a connection string.
password=$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40)
if [[ "$(psql -Atc "SELECT count(*) FROM pg_roles WHERE rolname = 'scout_readonly'")" == "0" ]]; then
  echo "CREATE ROLE scout_readonly LOGIN PASSWORD :'password';" | psql -v password="$password"
else
  echo "ALTER ROLE scout_readonly PASSWORD :'password';" | psql -v password="$password"
fi

# Built-in functions can only be revoked by a superuser; managed hosts usually do not provide one.
flags=()
if [[ "$(psql -Atc "SELECT rolsuper FROM pg_roles WHERE rolname = current_user")" != "t" ]]; then
  flags=(-v skip_set_config_revoke=1)
  echo "Not a superuser: set_config stays executable; the app's SQL function allowlist guards scope."
fi
psql "${flags[@]}" < db/schema.sql

# Deployments carry no raw events (they are ~900 MB; the app works without them).
psql -c "DROP TABLE events"

# No --disable-triggers (needs a superuser): pg_dump writes parents before children.
docker run --rm -i -e PGURL="$TARGET_DATABASE_URL" "$IMAGE" \
  sh -c 'pg_restore --data-only --exit-on-error --no-owner -d "$PGURL"' < scoutgpt-data.dump
# Planner statistics for the restored tables; system catalogs the owner cannot analyze are skipped.
psql -c "SET client_min_messages = error" -c "ANALYZE"
psql -c "SELECT label, matches FROM tournaments ORDER BY last_match_date"

# Same host and database, read-only role.
readonly_url=$(sed -E "s#^(postgres(ql)?://)[^@]*@#\1scout_readonly:${password}@#" <<< "$TARGET_DATABASE_URL")
cat <<EOF

Done. Put this in the web app's environment as READONLY_DATABASE_URL (keep it secret, never commit it):

$readonly_url
EOF
