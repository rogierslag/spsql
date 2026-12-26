#!/usr/bin/env bash
# Resolve the latest patch of every supported stable major from PostgreSQL.
set -euo pipefail
curl -fsSL --retry 3 https://www.postgresql.org/versions.json |
  jq -er '
    [.[] | select(.supported == true) | "\(.major).\(.latestMinor)"]
    | if length > 0 and all(.[]; test("^[0-9]+[.][0-9]+$"))
      then join(" ")
      else error("Invalid PostgreSQL release list")
      end'
