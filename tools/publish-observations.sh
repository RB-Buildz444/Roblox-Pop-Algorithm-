#!/usr/bin/env bash
# Publish exactly one locally committed snapshot. Never force a branch,
# overwrite conflicting data, or repeat a collection/model run on retry.
set -euo pipefail
branch="refs/heads/${DEFAULT_BRANCH:?Missing default branch}"
git check-ref-format "$branch"
base=$(git rev-parse HEAD^)
git format-patch -1 --stdout --binary HEAD > "${RUNNER_TEMP:?Missing runner temp}/observations.patch"

for attempt in 1 2 3; do
  echo "Saving observations (attempt $attempt of 3)"
  if git push origin "HEAD:$branch"; then
    exit 0
  fi
  if ! git fetch --no-tags origin "$branch"; then
    sleep "$attempt"
    continue
  fi
  tip=$(git rev-parse FETCH_HEAD)
  if git merge-base --is-ancestor HEAD "$tip"; then
    echo "GitHub already received this snapshot."
    exit 0
  fi
  if ! git merge-base --is-ancestor "$base" "$tip"; then
    echo "::error::Branch history changed. Keeping the local snapshot for recovery."
    exit 1
  fi
  if [[ "$attempt" == 3 ]]; then
    break
  fi
  if [[ "$tip" != "$base" ]]; then
    if ! git rebase --onto "$tip" "$base"; then
      git rebase --abort || true
      echo "::error::Conflicting changes. No files overwritten. See the recovery artifact."
      exit 1
    fi
    base=$tip
  fi
  sleep "$attempt"
done
echo "::error::Could not save observations after three attempts. See the recovery artifact."
exit 1
