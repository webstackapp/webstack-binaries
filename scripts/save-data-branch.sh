#!/bin/bash
# Commits the changes in the folder of data-branch.sh and pushes them to the
# branch `data`. Needs GH_TOKEN and GITHUB_REPOSITORY.
#
# save-data-branch.sh <folder>
set -euo pipefail
cd "$1"

git add --all
if git diff --cached --quiet; then
  echo "no change"
  exit 0
fi
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit --quiet -m "Update the catalog"
header=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)
echo "::add-mask::$header"
git -c "http.https://github.com/.extraheader=AUTHORIZATION: basic $header" \
  push --quiet "https://github.com/$GITHUB_REPOSITORY.git" HEAD:refs/heads/data
