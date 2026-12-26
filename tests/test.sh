#!/bin/bash
set -euo pipefail
unset PGSERVICE PGHOSTADDR PGOPTIONS PGUSER PGPASSWORD PGPORT
dir=$(mktemp -d /tmp/spsql.XXXXXXXX)
export PGHOST="$dir" PGDATABASE=spsql_test PGUSER=spsql_tester PGPORT=5432
initdb -U "$PGUSER" -D "$dir/data" -A trust --no-locale -E UTF8 >/dev/null
trap 'pg_ctl -D "$dir/data" -m fast -w stop && rm -rf -- "$dir"' EXIT
pg_ctl -D "$dir/data" -l "$dir/log" -o "-k $dir -c listen_addresses='' -p 5432" -w start
createdb spsql_test
python3 tests/check.py
