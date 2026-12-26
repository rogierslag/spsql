#!/bin/bash
set -euo pipefail
unset PGSERVICE PGHOSTADDR PGOPTIONS PGUSER PGPASSWORD PGPORT
dir=$(mktemp -d /tmp/spsql.XXXXXXXX)
export PGHOST="$dir" PGDATABASE=spsql_test PGUSER=spsql_tester PGPORT=5432
initdb -U "$PGUSER" -D "$dir/data" -A trust --no-locale -E UTF8 >/dev/null
trap 'pg_ctl -D "$dir/data" -m fast -w stop && rm -rf -- "$dir"' EXIT
pg_ctl -D "$dir/data" -l "$dir/log" -o "-k $dir -c listen_addresses='' -p 5432" -w start
createdb spsql_test
actual=$(psql -XAt -v ON_ERROR_STOP=1 -c 'SHOW server_version_num')
echo "Testing PostgreSQL $((actual / 10000)).$((actual % 10000))"
if [[ -n ${1:-} && "$1" != "$((actual / 10000)).$((actual % 10000))" ]]; then
  echo "Expected PostgreSQL $1, got server_version_num=$actual" >&2
  exit 1
fi
python3 tests/check.py
python3 tests/differential.py
