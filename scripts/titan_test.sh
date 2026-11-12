#!/usr/bin/env bash
# The R1 offline test gate: every test in tests/ except the entries in
# tests/TITAN_NOT_RUN.txt, run through scripts/titan_offline.sh.
#   scripts/titan_test.sh <python> [extra pytest args...]
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
py=$1; shift
args=()
while IFS= read -r line; do
  entry=${line%%#*}; entry=${entry//[[:space:]]/}
  [[ -z $entry ]] && continue
  if [[ $entry == *::* ]]; then args+=(--deselect "$entry"); else args+=(--ignore "$entry"); fi
done < "$repo/tests/TITAN_NOT_RUN.txt"
exec "$repo/scripts/titan_offline.sh" "$py" -m pytest tests -p no:cacheprovider "${args[@]}" "$@"
