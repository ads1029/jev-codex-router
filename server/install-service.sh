#!/bin/zsh
# Install (or re-install) the Jev Router launchd service.
#   bash /path/to/jev-router-with-codex/server/install-service.sh
#
set -e

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$(command -v /usr/local/bin/python3 || command -v python3)"
LABEL="${JEV_ROUTER_LABEL:-com.minjiehuang.jev-router}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs"
DISPLAY_MODE="$HOME/.codex/codex-router/jev-router.signature"

[ -x "$PYTHON" ] || { echo "python3 not found"; exit 1; }
mkdir -p "$LOGDIR"
mkdir -p "$(dirname "$DISPLAY_MODE")"
if [ ! -e "$DISPLAY_MODE" ]; then
  (umask 077; printf 'per_turn\n' > "$DISPLAY_MODE")
fi

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$REPO/server/jev_server.py</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOGDIR/jev-router.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/jev-router.err.log</string>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>JEV_ROUTER_PORT</key><string>${JEV_ROUTER_PORT:-4321}</string>
    <key>CODEX_ROUTER_PORT</key><string>${CODEX_ROUTER_PORT:-4202}</string>
  </dict>
</dict>
</plist>
EOF

# Replace any existing instance (watchdog / former label) with the service.
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/io.0xnatoshi.jev-router.plist"
launchctl bootout "gui/$(id -u)/io.0xnatoshi.jev-router" 2>/dev/null || true
pkill -f "jev_server.py" 2>/dev/null || true
sleep 1
launchctl bootstrap "gui/$(id -u)" "$PLIST"
sleep 1.5
if curl -s -m 5 "http://127.0.0.1:${JEV_ROUTER_PORT:-4321}/health"; then
  echo ""
  echo "— Jev Router service OK ($LABEL)"
fi
echo "Uninstall: launchctl bootout gui/\$(id -u)/$LABEL"
