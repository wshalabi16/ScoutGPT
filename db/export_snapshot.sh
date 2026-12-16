#!/usr/bin/env bash
# Exports the loaded data without raw events: tournaments, matches, players, stats and style
# profiles. CI restores it into an empty database built from db/schema.sql (see
# .github/actions/load-snapshot), and deployments without the events table can use it too.
#
#   db/export_snapshot.sh                # writes scoutgpt-data.dump at the repository root
#   db/export_snapshot.sh path/out.dump
#
# Then attach it to a GitHub Release whose tag matches SNAPSHOT_TAG in .github/workflows/ci.yml:
#   gh release create data-v1 scoutgpt-data.dump --title "Data snapshot v1" --notes "..."
set -euo pipefail

out="${1:-scoutgpt-data.dump}"
cd "$(dirname "$0")/.."

# Validate the full source database before dropping raw events from the artifact.
if [[ -x ingest/.venv/bin/python ]]; then
  python=ingest/.venv/bin/python
elif [[ -x ingest/.venv/Scripts/python.exe ]]; then
  python=ingest/.venv/Scripts/python.exe
else
  python=python3
fi
"$python" -c "import os, pytest; from dotenv import dotenv_values; os.environ['SCOUTGPT_TEST_DATABASE_URL'] = os.environ.get('READONLY_DATABASE_URL') or dotenv_values('.env').get('READONLY_DATABASE_URL') or 'postgresql://scout_readonly:readonly@localhost:5432/scoutgpt'; raise SystemExit(pytest.main(['ingest/tests/test_loaded_data.py', '-q']))"

# Data only: the schema comes from db/schema.sql, so CI also checks that it matches the data.
tmp="${out}.tmp"
trap 'rm -f -- "$tmp"' EXIT
docker compose exec -T db pg_dump -U scout -d scoutgpt \
  --data-only --format=custom --compress=9 --exclude-table-data=events > "$tmp"
mv -- "$tmp" "$out"
snapshot_sha=$(sha256sum "$out")
printf '%s  scoutgpt-data.dump\n' "${snapshot_sha%% *}" > db/snapshot.sha256

docker compose exec -T db psql -U scout -d scoutgpt -Atc \
  "SELECT 'tournaments ready: ' || COUNT(*) FROM tournaments"
ls -lh "$out"
echo "Commit db/snapshot.sha256 and upload this exact file as scoutgpt-data.dump."
