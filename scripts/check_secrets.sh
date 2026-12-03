#!/usr/bin/env bash
# Refuse to publish anything that looks like a credential.
set -euo pipefail

cd "$(dirname "$0")/.."

status=0

if git ls-files | grep -E '(^|/)(session|deviceAuth)[^/]*\.json$|^responses/|(^|/)\.env$'; then
  echo "ERROR: credential-bearing file is tracked" >&2
  status=1
fi

if git grep -nE 'eg1~[A-Za-z0-9._-]{30,}|M\.C5[0-9A-Za-z_]{6,}\.[0-9A-Za-z_.!*+-]{60,}|XBL3\.0 x=[0-9A-Za-z_-]{6,};[A-Za-z0-9+/=._!*$%-]{100,}'; then
  echo "ERROR: token-like value found in tracked files" >&2
  status=1
fi

if [ "$status" -eq 0 ]; then
  echo "No credential patterns found."
fi
exit "$status"
