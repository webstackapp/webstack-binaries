#!/bin/bash
# Checks that the environment variable MINISIGN_KEY holds the secret key of
# keys/online.pub: signs a test file and verifies the signature. Needs
# minisign 2. Does not print the key, and removes its temporary files.
set -euo pipefail
umask 077

pub=$(cd "$(dirname "$0")/.." && pwd)/keys/online.pub
key=${MINISIGN_KEY:-}
unset MINISIGN_KEY
[ -n "$key" ] || { echo "FAIL: MINISIGN_KEY is empty or not set."; exit 1; }

dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
echo "signing key check" > "$dir/test"

# sign_and_verify <key text>
sign_and_verify() {
  rm -f "$dir/test.minisig2"
  printf '%s\n' "$1" > "$dir/key"
  minisign -S -s "$dir/key" -m "$dir/test" < /dev/null > "$dir/log" 2>&1 || return 1
  minisign -V -q -p "$pub" -m "$dir/test" > "$dir/log" 2>&1 || return 2
}

result=0
sign_and_verify "$key" || result=$?
if [ "$result" = 0 ]; then
  echo "OK: MINISIGN_KEY is the secret key of keys/online.pub ($(head -1 "$pub" | awk '{print $NF}'))."
  exit 0
fi
if [ "$result" = 2 ]; then
  echo "FAIL: MINISIGN_KEY is a valid key, but not the secret key of keys/online.pub."
  exit 1
fi

# minisign cannot read the key: report the format, not the content.
echo "minisign cannot read MINISIGN_KEY. A correct value has 2 lines: a comment and 212 characters."
printf '%s\n' "$key" | awk '
  { sub(/\r$/, "") }
  /^untrusted comment:/ { print "  line " NR ": comment"; next }
  { print "  line " NR ": " length($0) " characters" }'

# Try again with only the key line and a new comment line.
line=$(printf '%s\n' "$key" | tr -d '\r' | awk 'NF && !/^untrusted comment:/ { l = $1 } END { print l }')
if sign_and_verify "untrusted comment: minisign2 secret key
$line"; then
  echo "FAIL: the key is correct, but the format of the value is not. No new key is necessary: correct the format before each use."
else
  echo "FAIL: the value is not the secret key of keys/online.pub, or it is not complete."
fi
exit 1
