#!/usr/bin/env bash
# GRAPHTORY_CI_CMD hook for GitHub Actions. Needs `gh` logged in and docs/ci/verify.yml on the default branch.
# Graphtory sets GRAPHTORY_RUN_ID, GRAPHTORY_BRANCH, GRAPHTORY_SIGNAL_ID, GRAPHTORY_SIGNAL_CMD; exit 0 = the signal passed.
set -euo pipefail
key="$GRAPHTORY_RUN_ID-$GRAPHTORY_SIGNAL_ID-$(date +%s)"
gh workflow run verify.yml --ref "${GRAPHTORY_DEFAULT_BRANCH:-main}" \
  -f branch="$GRAPHTORY_BRANCH" -f cmd="$GRAPHTORY_SIGNAL_CMD" -f key="$key"
for _ in $(seq 30); do  # the run takes a few seconds to appear; match it by the unique key in its title
  id=$(gh run list --workflow verify.yml --json databaseId,displayTitle -q ".[] | select(.displayTitle|endswith(\"$key\")) | .databaseId" | head -1)
  [ -n "$id" ] && break
  sleep 2
done
[ -n "${id:-}" ] || { echo "no run appeared for $key" >&2; exit 1; }
gh run watch "$id" --exit-status
