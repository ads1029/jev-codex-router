#!/bin/sh
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROUTER=${1:-"$HOME/.local/share/codex-router"}
IDENTITY_PATCH="$HERE/codex-router-9c0db456-jev-identity.patch"
STALL_PATCH="$HERE/codex-router-9c0db456-jev-stall.patch"

test -d "$ROUTER/.git" || { echo "Codex Router checkout not found: $ROUTER" >&2; exit 1; }

# Preflight both patches before writing either one. An upgraded Router whose
# second patch no longer fits must not be left half-integrated.
for PATCH in "$IDENTITY_PATCH" "$STALL_PATCH"; do
  if git -C "$ROUTER" apply --check "$PATCH" 2>/dev/null ||
     git -C "$ROUTER" apply --reverse --check "$PATCH" 2>/dev/null; then
    :
  else
    echo "Patch does not match this Codex Router revision: $(basename "$PATCH")" >&2
    exit 2
  fi
done

for PATCH in "$IDENTITY_PATCH" "$STALL_PATCH"; do
  if git -C "$ROUTER" apply --check "$PATCH" 2>/dev/null; then
    git -C "$ROUTER" apply "$PATCH"
  elif git -C "$ROUTER" apply --reverse --check "$PATCH" 2>/dev/null; then
    echo "Jev patch already applied: $(basename "$PATCH")"
  fi
done

# Refuse an installed source that has the identity patch but silently lost the
# Jev-only stall guard after an upstream update or partial patch application.
grep -Fq 'isJevRoute(route) ? 240_000 : EMPTY_COMPLETION_PRELUDE_MS' "$ROUTER/src/router.mjs" || {
  echo "Jev-only stall guard missing from installed Router." >&2
  exit 2
}

node --check "$ROUTER/src/router.mjs"
"$ROUTER/bin/control" service restart
