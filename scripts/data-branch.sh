#!/bin/bash
# Checks out the branch `data` in a folder. The branch has the lock files and
# the published catalogs. If it does not exist, the folder gets a new, empty
# branch. Any other error stops the script: with an empty folder by mistake, the
# next catalog would start again at sequence 1.
#
# data-branch.sh <folder>
set -euo pipefail

if [ -n "$(git ls-remote origin refs/heads/data)" ]; then
  git fetch --quiet --depth 1 origin data
  git worktree add --quiet --detach "$1" FETCH_HEAD
else
  git worktree add --quiet --orphan -b data "$1"
fi
