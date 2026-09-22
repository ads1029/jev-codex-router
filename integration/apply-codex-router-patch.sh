#!/bin/sh
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROUTER=${1:-"$HOME/.local/share/codex-router"}
PATCH="$HERE/codex-router-9c0db456-jev-identity.patch"

test -d "$ROUTER/.git" || { echo "Codex Router checkout not found: $ROUTER" >&2; exit 1; }

if git -C "$ROUTER" apply --check "$PATCH" 2>/dev/null; then
  git -C "$ROUTER" apply "$PATCH"
elif git -C "$ROUTER" apply --reverse --check "$PATCH" 2>/dev/null; then
  echo "Jev identity patch already applied."
else
  echo "Patch does not match this Codex Router revision; inspect before upgrading." >&2
  exit 2
fi

node --check "$ROUTER/src/router.mjs"
"$ROUTER/bin/control" service restart
