#!/usr/bin/env bash
# GRAPHTORY_CI_CMD hook for GitHub Actions. Needs `gh` logged in and docs/ci/verify.yml on the default branch.
# Graphtory sets GRAPHTORY_RUN_ID, GRAPHTORY_BRANCH, GRAPHTORY_SIGNAL_ID, GRAPHTORY_SIGNAL_CMD, GRAPHTORY_VISIT; exit 0 = the signal passed.
# Idempotent: the key is a hash of run|signal|visit with no timestamp, so a Temporal retry finds the run the first
# attempt started and reattaches to it instead of dispatching (and orphaning) another.
set -euo pipefail
key=${GRAPHTORY_CI_KEY:-$(printf '%s' "$GRAPHTORY_RUN_ID|$GRAPHTORY_SIGNAL_ID|${GRAPHTORY_VISIT:-1}" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-16)}
find_run() {
  gh run list --workflow verify.yml --limit 100 --json databaseId,displayTitle \
    -q ".[] | select(.displayTitle|endswith(\"$key\")) | .databaseId" | head -1
}
id=$(find_run)
if [ -z "$id" ]; then
  gh workflow run verify.yml --ref "${GRAPHTORY_DEFAULT_BRANCH:-main}" \
    -f branch="$GRAPHTORY_BRANCH" -f cmd="$GRAPHTORY_SIGNAL_CMD" -f key="$key"
  for _ in $(seq 30); do  # the run takes a few seconds to appear; match it by the key in its title
    id=$(find_run)
    [ -n "$id" ] && break
    sleep 2
  done
fi
[ -n "${id:-}" ] || { echo "no run appeared for $key" >&2; exit 1; }
# hard deadline on the watch (graphtory also kills this whole process group at its own budget)
t=$(command -v timeout || command -v gtimeout || true)
${t:+$t "${GRAPHTORY_CI_WATCH_S:-1700}"} gh run watch "$id" --exit-status
