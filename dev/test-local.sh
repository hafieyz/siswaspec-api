#!/usr/bin/env bash
# Run test_api.py against a throwaway local Postgres, never the real one.
#
#   dev/test-local.sh
#
# Needs Postgres 14+ binaries (initdb, pg_ctl, psql) on PATH or in
# /usr/lib/postgresql/*/bin, and the Python packages in requirements.txt.
# Builds a fresh database in a temp folder, loads dev/schema.sql and every
# migration in migrations/, runs the tests, then deletes the folder.
set -euo pipefail
cd "$(dirname "$0")/.."

PGBIN=$(dirname "$(command -v initdb 2>/dev/null || ls -d /usr/lib/postgresql/*/bin/initdb | tail -1)")
TMP=$(mktemp -d)
PORT=${PGPORT_TEST:-54329}
# initdb refuses to run as root; use the nobody account then (containers).
AS=()
if [ "$(id -u)" = 0 ]; then AS=(runuser -u nobody --); chmod 777 "$TMP"; fi

cleanup() { "${AS[@]}" "$PGBIN/pg_ctl" -D "$TMP/data" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$TMP"; }
trap cleanup EXIT

"${AS[@]}" "$PGBIN/initdb" -D "$TMP/data" -U siswaspec --auth=trust -E UTF8 --no-locale >/dev/null
"${AS[@]}" "$PGBIN/pg_ctl" -D "$TMP/data" -o "-p $PORT -k $TMP -c listen_addresses=''" -l "$TMP/log" -w start >/dev/null

DSN="postgresql://siswaspec@/postgres?host=$TMP&port=$PORT"
"$PGBIN/psql" "$DSN" -q -v ON_ERROR_STOP=1 -f dev/schema.sql
"$PGBIN/psql" "$DSN" -q -v ON_ERROR_STOP=1 -f dev/advisor-tables.sql
for m in migrations/*.sql; do
  "$PGBIN/psql" "$DSN" -q -v ON_ERROR_STOP=1 -f "$m" >/dev/null
done

SISWASPEC_DSN="$DSN" python test_api.py
SISWASPEC_DSN="$DSN" python -m pytest -q test_admin_auth.py test_admin.py test_admin_setup.py test_admin_overview.py test_fixes.py test_photos.py test_shop_taps.py test_rate_limits.py test_rakan_rules.py test_rakan.py test_rakan_login.py test_rakan_no_shop.py test_rakan_branches.py test_certificates.py test_rakan_notices.py test_badge.py test_bot_notices.py test_bot_script.py test_laptop_aid.py
