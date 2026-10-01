#!/bin/bash
set -uo pipefail

# Repair and verify the Jev/Codex integration after a Codex Desktop or
# Codex Router upgrade. The default includes one real Jev-routed Codex turn.

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ROUTER=${CODEX_ROUTER_HOME:-"$HOME/.local/share/codex-router"}
MODEL_ROUTER="$ROUTER/bin/model-router"
CONTROL="$ROUTER/bin/control"
REFRESH="$ROUTER/bin/refresh-catalog"
LIVE=1
FAILURES=0
CHECKS=0
PREREQ_FAILURES=0
PARTIAL_REASONS=0
JEV_PORT=${JEV_ROUTER_PORT:-4321}
case "$JEV_PORT" in *[!0-9]*|"") printf 'Invalid JEV_ROUTER_PORT: %s\n' "$JEV_PORT" >&2; exit 10;; esac
if [ "$JEV_PORT" -lt 1 ] || [ "$JEV_PORT" -gt 65535 ]; then
  printf 'JEV_ROUTER_PORT must be between 1 and 65535\n' >&2
  exit 10
fi
JEV_BASE_URL="http://127.0.0.1:${JEV_PORT}/v1"
JEV_HEALTH_URL="http://127.0.0.1:${JEV_PORT}/health"
STEP_TIMEOUT=${JEV_UPGRADE_STEP_TIMEOUT:-120}
LIVE_TIMEOUT=${JEV_UPGRADE_LIVE_TIMEOUT:-300}
case "$STEP_TIMEOUT:$LIVE_TIMEOUT" in *[!0-9:]*|:*|*:) printf 'Invalid timeout value\n' >&2; exit 10;; esac
if [ "$STEP_TIMEOUT" -lt 1 ] || [ "$LIVE_TIMEOUT" -lt 1 ]; then
  printf 'Timeout values must be positive seconds\n' >&2
  exit 10
fi
TMP=$(mktemp -d "${TMPDIR:-/tmp}/jev-upgrade-check.XXXXXX") || exit 10
trap 'rm -rf "$TMP"' EXIT

usage() {
  cat <<'EOF'
Usage: ./integration/post-upgrade-check.sh [--no-live]

Repairs managed Jev/Codex Router configuration, restarts both local services,
and runs the strict post-upgrade acceptance suite. By default it also sends one
real, ephemeral Codex turn through jev/auto. Use --no-live only when you need a
quota-free local check; that result is PARTIAL rather than full acceptance.

Exit codes:
  0   every required check passed
  1   one or more acceptance checks failed
  2   Codex Router patch is incompatible with the installed revision
  3   local checks passed, but live transport was intentionally not verified
  10  invocation or prerequisite error
EOF
}

case "${1:-}" in
  "") ;;
  --no-live) LIVE=0 ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 10 ;;
esac

pass() {
  CHECKS=$((CHECKS + 1))
  printf '[PASS] %s\n' "$1"
}

fail() {
  CHECKS=$((CHECKS + 1))
  FAILURES=$((FAILURES + 1))
  printf '[FAIL] %s\n' "$1" >&2
}

run() {
  name=$1
  shift
  log="$TMP/step-$CHECKS.log"
  if "$@" >"$log" 2>&1; then
    pass "$name"
    return 0
  else
    rc=$?
  fi
  fail "$name (exit $rc)"
  return "$rc"
}

require_executable() {
  if [ -x "$2" ]; then
    pass "$1: $2"
  else
    fail "$1 missing or not executable: $2"
    return 1
  fi
}

timed() {
  seconds=$1
  shift
  python3 - "$seconds" "$@" <<'PY'
import subprocess, sys
try:
    result = subprocess.run(sys.argv[2:], timeout=float(sys.argv[1]))
except subprocess.TimeoutExpired:
    print(f"command timed out after {sys.argv[1]}s", file=sys.stderr)
    raise SystemExit(124)
raise SystemExit(result.returncode)
PY
}

printf 'Jev post-upgrade acceptance\n'
printf 'project=%s\nrouter=%s\nlive=%s\n\n' "$ROOT" "$ROUTER" "$LIVE"

for command in git python3 node curl; do
  if command -v "$command" >/dev/null 2>&1; then
    pass "prerequisite $command"
  else
    fail "prerequisite $command is missing"
    PREREQ_FAILURES=$((PREREQ_FAILURES + 1))
  fi
done

require_executable "Codex Router CLI" "$MODEL_ROUTER" || PREREQ_FAILURES=$((PREREQ_FAILURES + 1))
require_executable "Codex Router control" "$CONTROL" || PREREQ_FAILURES=$((PREREQ_FAILURES + 1))
require_executable "catalog refresher" "$REFRESH" || PREREQ_FAILURES=$((PREREQ_FAILURES + 1))

if [ "$PREREQ_FAILURES" -ne 0 ]; then
  printf '\nRESULT=FAIL prerequisite_error checks=%s failures=%s\n' "$CHECKS" "$FAILURES" >&2
  exit 10
fi

if [ ! -f "$HOME/.jev.env" ]; then
  if [ "$LIVE" -eq 1 ]; then fail "~/.jev.env is missing"; else PARTIAL_REASONS=$((PARTIAL_REASONS + 1)); fi
else
  env_mode=$(stat -f '%Lp' "$HOME/.jev.env" 2>/dev/null || printf unknown)
  if [ "$env_mode" = 600 ] && grep -q '^TYPESAFE_API_KEY=.' "$HOME/.jev.env"; then
    pass "~/.jev.env permissions are 0600"
  elif [ "$LIVE" -eq 0 ]; then
    PARTIAL_REASONS=$((PARTIAL_REASONS + 1))
    printf '[PARTIAL] TypeSafe credential is absent or unusable; fallback-only checks continue\n'
  else
    fail "~/.jev.env is unusable or permissions are $env_mode, expected 600"
  fi
fi

# Back up user-owned inputs before the first mutation. Generated managed files
# are deliberately excluded; the Router CLI recreates them from these sources.
BACKUP_DIR="$HOME/.codex/codex-router/backups/post-upgrade-$(date +%Y%m%dT%H%M%S)-$$"
if (umask 077; mkdir -p "$BACKUP_DIR"); then
  manifest="$BACKUP_DIR/MANIFEST.sha256"
  : >"$manifest"
  for source in \
      "$HOME/.codex/config.toml" \
      "$HOME/.codex/AGENTS.md" \
      "$HOME/.codex/codex-router/user-models.json" \
      "$HOME/.codex/codex-router/generic-providers.json" \
      "$HOME/.codex/codex-router/model-picker.json" \
      "$HOME/.codex/codex-router/codex-default-model.json" \
      "$HOME/.codex/codex-router/jev-routing-policy.json" \
      "$HOME/Library/LaunchAgents/com.minjiehuang.jev-router.plist"; do
    if [ -f "$source" ]; then
      cp -p "$source" "$BACKUP_DIR/$(basename "$source")"
      shasum -a 256 "$source" >>"$manifest"
    fi
  done
  chmod -R go-rwx "$BACKUP_DIR"
  pass "backup created: $BACKUP_DIR"
else
  fail "could not create pre-upgrade backup"
fi

patch_log="$TMP/patch.log"
if timed "$STEP_TIMEOUT" "$ROOT/integration/apply-codex-router-patch.sh" "$ROUTER" >"$patch_log" 2>&1; then
  pass "Jev identity and stall patches apply or are already present"
else
  rc=$?
  fail "Jev identity or stall patch (exit $rc)"
  if [ "$rc" -eq 2 ]; then
    printf '\nRESULT=FAIL patch_incompatible checks=%s failures=%s\n' "$CHECKS" "$FAILURES" >&2
    exit 2
  fi
fi

run "Jev stream stall boundary" timed "$STEP_TIMEOUT" node "$ROOT/integration/test-jev-stream-stall.mjs" "$ROUTER" || true

run "Jev launchd service install/restart" timed "$STEP_TIMEOUT" bash "$ROOT/server/install-service.sh" || true
run "generic provider inventory" timed "$STEP_TIMEOUT" "$MODEL_ROUTER" codex providers generic list --json || true
provider_json="$TMP/provider.json"
timed "$STEP_TIMEOUT" "$MODEL_ROUTER" codex providers generic list --json >"$provider_json" 2>/dev/null || true
if python3 - "$provider_json" "$JEV_BASE_URL" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
matches = [p for p in data.get("providers", []) if p.get("id") == "jev"]
assert len(matches) == 1
p = matches[0]
assert p.get("enabled") is True
assert p.get("adapter") == "openai-responses"
assert p.get("baseUrl") == sys.argv[2]
assert p.get("allowPrivate") is True
PY
then
  pass "generic provider jev has the exact local Responses contract"
else
  fail "generic provider jev is missing or has the wrong contract"
fi

run "refresh merged model catalog" timed "$STEP_TIMEOUT" "$REFRESH" || true
run "make jev/auto visible" timed "$STEP_TIMEOUT" "$CONTROL" picker set jev/auto show || true
run "set jev/auto as router default" timed "$STEP_TIMEOUT" "$CONTROL" router-default set jev/auto || true
run "restart Codex Router service" timed "$STEP_TIMEOUT" "$CONTROL" service restart || true

run "Python unit suite" timed "$STEP_TIMEOUT" python3 -m unittest discover -s "$ROOT/server" -p 'test_*.py' || true
run "routing semantic corpus dry run" timed "$STEP_TIMEOUT" python3 "$ROOT/poc/route_poc.py" --dry || true
run "Jev service health request" timed 15 curl -fsS --max-time 10 "$JEV_HEALTH_URL" || true

if python3 - "$HOME/.codex/codex-router" "$JEV_HEALTH_URL" <<'PY'
import json, pathlib, sys, urllib.request
base = pathlib.Path(sys.argv[1])
with urllib.request.urlopen(sys.argv[2], timeout=5) as response:
    body = json.load(response)
assert body.get("ok") is True and body.get("service") == "jev-router"
assert body.get("policy_version") and body.get("policy_revision", "").startswith("sha256:")
catalog = json.loads((base / "merged-models.json").read_text())
native = json.loads((base / "native-models.json").read_text())
assert all(model in json.dumps(native) for model in ("gpt-6.1-sol", "gpt-6-luna"))
picker = json.loads((base / "model-picker.json").read_text())
default = json.loads((base / "codex-default-model.json").read_text())
assert "jev/auto" in json.dumps(catalog)
assert "jev/auto" in picker.get("visible", [])
assert "jev/auto" not in picker.get("hidden", [])
assert "jev/auto" in json.dumps(default)
mode = base / "jev-router.signature"
assert mode.read_text().strip() == "per_turn"
assert (mode.stat().st_mode & 0o777) == 0o600
policy = base / "jev-routing-policy.json"
if policy.exists():
    assert (policy.stat().st_mode & 0o777) == 0o600
    config = json.loads(policy.read_text())
    assert config["main"]["model"] == "gpt-6.1-sol"
    routes = config["subagents"]["routes"]
    assert routes["luna:high"]["model"] == "gpt-6-luna"
    assert routes["sol:medium"]["model"] == "gpt-6.1-sol"
    assert "terra:medium" not in routes
    assert routes["luna:xhigh"]["model"] == "gpt-6-luna"
PY
then
  pass "health, policy, catalog, picker, default, display mode, and permissions"
else
  fail "health/catalog/picker/default/display contract"
fi

status_json="$TMP/status.jsonl"
if timed "$STEP_TIMEOUT" "$MODEL_ROUTER" codex status >"$status_json" 2>&1; then
  pass "Codex Router status command"
else
  rc=$?
  fail "Codex Router status command (exit $rc)"
fi
if python3 - "$status_json" <<'PY'
import json, sys
rows = []
for line in open(sys.argv[1], encoding="utf-8"):
    line = line.strip()
    if line.startswith("{"):
        rows.append(json.loads(line))
assert len(rows) >= 3
config, launchd, health = rows[:3]
assert config.get("model") == "jev/auto"
assert config.get("router_default_model") == "jev/auto"
assert config.get("config_protected") is True
assert launchd.get("installed") is True and launchd.get("loaded") is True
assert launchd.get("state") == "running"
assert health.get("ok") is True and not health.get("degraded")
PY
then
  pass "Router status has the expected active/default/running state"
else
  fail "Router status JSON does not meet the acceptance contract"
fi

doctor_log="$TMP/doctor.log"
if timed "$STEP_TIMEOUT" "$MODEL_ROUTER" codex doctor >"$doctor_log" 2>&1; then
  pass "Codex Router doctor"
else
  rc=$?
  checks=$(awk '$1 == "FAIL" {print $2}' "$doctor_log" | paste -sd, -)
  fail "Codex Router doctor (exit $rc; failed checks: ${checks:-unknown})"
fi

if [ "$LIVE" -eq 1 ]; then
  CODEX_BIN=${CODEX_BIN:-/Applications/ChatGPT.app/Contents/Resources/codex}
  if [ ! -x "$CODEX_BIN" ]; then
    fail "Codex binary missing: $CODEX_BIN"
  else
    live_message="$TMP/live-message.txt"
    live_events="$TMP/live-events.jsonl"
    live_started=$(date +%s)
    if timed "$LIVE_TIMEOUT" "$CODEX_BIN" exec --ephemeral --skip-git-repo-check -C "$TMP" \
        -m jev/auto --json -o "$live_message" \
        'Reply with JEV_UPGRADE_OK on its own line. Do not use tools.' >"$live_events" 2>&1; then
      if grep -Eq '^\*\*Jev route · Main · Sol (low|medium|high|xhigh)\*\*$' "$live_message" \
          && grep -q '^JEV_UPGRADE_OK$' "$live_message" \
          && [ "$(grep -Ec '^\*\*Jev route · Main · Sol (low|medium|high|xhigh)\*\*$' "$live_message")" -ge 2 ] \
          && python3 - "$HOME/.codex/codex-router/jev-router-live.jsonl" "$live_started" <<'PY'
import json, sys
from datetime import datetime
found = False
for line in open(sys.argv[1], encoding="utf-8"):
    try: row = json.loads(line)
    except Exception: continue
    try: at = datetime.fromisoformat(row.get("at", "")).timestamp()
    except Exception: continue
    if (at >= float(sys.argv[2]) - 2
            and row.get("task", "").startswith("Reply with JEV_UPGRADE_OK")
            and row.get("status") == 200
            and row.get("routing_role") == "main"
            and row.get("model") == "gpt-6.1-sol"
            and row.get("route_header_emitted") is True
            and row.get("route_footer_emitted") is True):
        found = True
assert found
PY
      then
        pass "live Codex turn reached jev/auto and exposed the Main route"
      else
        fail "live Codex turn completed but route header or sentinel is missing"
      fi
    else
      rc=$?
      fail "live Codex turn (exit $rc)"
    fi
  fi
else
  printf '[PARTIAL] live Codex turn skipped by --no-live\n'
fi

printf '\nchecks=%s failures=%s\n' "$CHECKS" "$FAILURES"
if [ "$FAILURES" -eq 0 ]; then
  if [ "$LIVE" -eq 1 ]; then
    printf 'RESULT=PASS full post-upgrade acceptance succeeded\n'
  else
    printf 'RESULT=PASS_PARTIAL local acceptance succeeded; live transport was not tested\n'
    printf 'partial_reasons=%s\n' "$PARTIAL_REASONS"
    exit 3
  fi
  exit 0
fi

printf 'RESULT=FAIL one or more required checks failed\n' >&2
exit 1
