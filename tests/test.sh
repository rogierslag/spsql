#!/bin/bash
set -euo pipefail
umask 077
unset PGSERVICE PGSERVICEFILE PGSYSCONFDIR PGHOSTADDR PGCONNECT_TIMEOUT PGOPTIONS PGPASSFILE PGPASSWORD PGSSLMODE PGSSLROOTCERT
dir=$(mktemp -d /tmp/spsql.XXXXXXXX)
cleanup() {
  if [[ -f "$dir/data/postmaster.pid" ]]; then
    pg_ctl -D "$dir/data" -m fast -w stop || return 1
  fi
  rm -rf -- "$dir"
}
trap cleanup EXIT
export HOME="$dir" PGPASSFILE="$dir/unused"
export PGHOST="$dir" PGDATABASE=spsql_test PGUSER=spsql_tester
PGPORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
export PGPORT
source tests/tls.sh
initdb -U "$PGUSER" -D "$dir/data" --auth-local=trust --auth-host=scram-sha-256 \
  --pwfile="$dir/password" --no-locale -E UTF8 >/dev/null
printf 'local all all trust\nhostssl all all 127.0.0.1/32 scram-sha-256\n' > "$dir/data/pg_hba.conf"
mv "$dir/server.key" "$dir/server.crt" "$dir/data/"
echo "log_line_prefix = '[%p] '" >> "$dir/data/postgresql.conf"
pg_ctl -D "$dir/data" -l "$dir/log" -o "-k $dir -c listen_addresses=127.0.0.1 -c ssl=on -p $PGPORT" -w start
createdb spsql_test
createdb "$PGUSER"
createdb "space db"
actual=$(psql -XAt -v ON_ERROR_STOP=1 -c 'SHOW server_version_num')
echo "Testing PostgreSQL $((actual / 10000)).$((actual % 10000))"
if [[ -n ${1:-} && "$1" != "$((actual / 10000)).$((actual % 10000))" ]]; then
  echo "Expected PostgreSQL $1, got server_version_num=$actual" >&2
  exit 1
fi
python3 tests/check.py
python3 tests/compatibility.py
python3 tests/differential.py
python3 tests/stateful.py
python3 tests/sessions.py
python3 tests/terminal.py
for binary in bin/spsql-go bin/spsql-rust; do
  python3 tests/memory.py "$binary"
done
