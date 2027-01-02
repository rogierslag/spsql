#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL does not guarantee the order of its release list.
releases=$(bash tests/supported.sh | tr ' ' '\n' | sort -n | sed -n '1p;$p' | uniq)
failed=0
for release in $releases; do
  major=${release%.*}
  if [[ $(uname -s) == Darwin ]]; then
    bindir="$(brew --prefix "postgresql@$major")/bin"
  else
    bindir="/usr/lib/postgresql/$major/bin"
  fi
  if [[ ! -x "$bindir/initdb" ]]; then
    echo "Missing PostgreSQL $release in $bindir" >&2
    failed=1
  elif ! PATH="$bindir:$PATH" bash tests/test.sh "$release"; then
    failed=1
  fi
done
exit "$failed"
