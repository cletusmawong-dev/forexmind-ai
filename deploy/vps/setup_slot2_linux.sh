#!/usr/bin/env bash
# =============================================================================
# ForexMind - SECOND MT5 TERMINAL + slot-2 bridge (Linux VPS, Wine)
# Owner brief 2026-12-31, item 2: a fully separate terminal for the Aqua
# 2-Step Pro CHALLENGE account (its own Wine prefix, portable mode), a second
# bridge instance on :8701, auto-start on reboot, auto-reconnect, bridge
# auto-restarts via systemd, 1-minute watchdog revives a dead slot.
#
# USAGE (from the repo root on the VPS) - owner decision 2026-12-31: the NEW
# terminal serves LILFISH (the LIVE Aqua 963812); the already-logged-in
# terminal (999686) stays the PROP-firm challenge terminal on the slot-1
# bridge (no changes there).
#   sudo bash deploy/vps/setup_slot2_linux.sh \
#     --login 963812 \
#     --server 'AquaFunded-Server' \
#     --password '<LIVE_963812_PASSWORD>' \
#     --bridge-host 172.18.0.1
#
# What it does:
#   1. installs MT5 into its OWN Wine prefix (/home/forexmind/.mt5_challenge,
#      portable mode) - never touches terminal 1 or its prefix
#   2. installs Windows Python + the MetaTrader5 package inside that prefix
#   3. creates systemd service forexmind-bridge-slot2 (:8701, auto-login,
#      Restart=always, enabled on boot)
#   4. registers the slot with the 1-minute watchdog (watchdog_slots.py)
#   5. opens ufw for 8701 on the docker gateway + verifies /health
# =============================================================================
set -euo pipefail

LOGIN="" ; SERVER="AquaFunded-Server" ; PASSWORD="" ; BRIDGE_HOST="172.18.0.1"
PORT="8701" ; SLOT="2" ; TOKEN="fxm-56fc0246fa3e92351ff959c66539222989c96c7d"
PREFIX="$HOME/.mt5_challenge" ; DISPLAY=":100"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --login)       LOGIN="$2"; shift 2 ;;
    --server)      SERVER="$2"; shift 2 ;;
    --password)    PASSWORD="$2"; shift 2 ;;
    --bridge-host) BRIDGE_HOST="$2"; shift 2 ;;
    --port)        PORT="$2"; shift 2 ;;
    --token)       TOKEN="$2"; shift 2 ;;
    --prefix)      PREFIX="$2"; shift 2 ;;
    --display)     DISPLAY="$2"; shift 2 ;;
    *) echo "unknown arg $1"; exit 1 ;;
  esac
done
[[ -n "$LOGIN" && -n "$PASSWORD" ]] || {
  echo "ERROR: --login '<challenge login>' and --password '<challenge password>' are required"; exit 1; }
[[ $EUID -ne 0 ]] && { echo "ERROR: run with sudo"; exit 1; }

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
echo "==> [1/6] Wine + Xvfb present?"
command -v wine >/dev/null || { echo "ERROR: wine not installed (see NEW_VPS_MIGRATION.md Phase A)"; exit 1; }
# second Xvfb display for terminal 2 (terminal 1 uses :99)
if ! pgrep -f "Xvfb $DISPLAY" >/dev/null 2>&1; then
  echo "    starting Xvfb $DISPLAY"
  sudo -u "$(logname 2>/dev/null || echo $SUDO_USER)" \
    sh -c "Xvfb $DISPLAY -screen 0 1280x900x24 >/dev/null 2>&1 &" || true
  sleep 1
fi
cat > /etc/systemd/system/forexmind-xvfb2.service <<EOF
[Unit]
Description=Xvfb display $DISPLAY for ForexMind MT5 slot 2
After=multi-user.target

[Service]
Type=simple
ExecStart=/usr/bin/Xvfb $DISPLAY -screen 0 1280x900x24
Restart=always

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable --now forexmind-xvfb2.service >/dev/null 2>&1 || true

echo "==> [2/6] Installing MT5 into $PREFIX (portable; terminal 1 untouched)"
mkdir -p "$PREFIX"
MT5SETUP=""
for cand in "$HOME/mt5setup.exe" "$REPO_DIR/vps/mt5setup.exe" \
            "$HOME/.wine/drive_c/Program Files/MetaTrader 5/mt5setup.exe"; do
  [[ -f "$cand" ]] && MT5SETUP="$cand" && break
done
if [[ -z "$MT5SETUP" ]]; then
  MT5SETUP="/tmp/mt5setup.exe"
  echo "    downloading the MetaQuotes MT5 installer (cached to /tmp)"
  wget -q -O "$MT5SETUP" "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe"
fi
WINEPREFIX="$PREFIX" WINEDEBUG=-all wine "$MT5SETUP" /auto || true
TERM_EXE="$PREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe"
[[ -f "$TERM_EXE" ]] || TERM_EXE="$(find "$PREFIX/drive_c/Program Files" -name terminal64.exe 2>/dev/null | head -1)"
[[ -f "$TERM_EXE" ]] || { echo "ERROR: terminal64.exe not found in the new prefix"; exit 1; }
echo "    terminal: $TERM_EXE"

echo "==> [3/6] Installing the slot-2 bridge service (auto-login, Restart=always)"
# linux_setup.sh installs Windows Python + deps into the prefix and writes
# /etc/forexmind-bridge-slot2.env + the systemd unit (enabled on boot)
sudo -E env HOME="$HOME" bash "$REPO_DIR/vps/linux_setup.sh" \
  --token "$TOKEN" --port "$PORT" --slot "$SLOT" \
  --service "forexmind-bridge-slot$SLOT" \
  --prefix "$PREFIX" --display "$DISPLAY" \
  --terminal "$TERM_EXE" --bridge-host "$BRIDGE_HOST" \
  --login "$LOGIN" --password "$PASSWORD" --server "$SERVER"

echo "==> [4/6] Registering slot $SLOT with the 1-minute watchdog"
mkdir -p /opt/forexmind/secrets/accounts
cat > /opt/forexmind/secrets/accounts/$SLOT.env <<EOF
BRIDGE_TOKEN=$TOKEN
BRIDGE_PORT=$PORT
MT5_LOGIN=$LOGIN
MT5_SERVER=$SERVER
EOF
chmod 600 /opt/forexmind/secrets/accounts/$SLOT.env
if [[ ! -f /etc/systemd/system/forexmind-watchdog-slots.timer ]]; then
cat > /etc/systemd/system/forexmind-watchdog-slots.service <<EOF
[Unit]
Description=ForexMind slot-2+ bridge watchdog (one pass)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 $REPO_DIR/vps/watchdog_slots.py
EOF
cat > /etc/systemd/system/forexmind-watchdog-slots.timer <<EOF
[Unit]
Description=Run the slot watchdog every minute

[Timer]
OnBootSec=3min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload && systemctl enable --now forexmind-watchdog-slots.timer >/dev/null 2>&1 || true
fi

echo "==> [5/6] Firewall (ufw) - the API container reaches the host on $BRIDGE_HOST:$PORT"
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null && echo "    ufw: TCP $PORT allowed"
fi

echo "==> [6/6] Health check (first Wine/MT5 start can take ~30s)"
for i in $(seq 1 12); do
  sleep 5
  if curl -sf -m 8 -H "X-Bridge-Token: $TOKEN" "http://127.0.0.1:$PORT/health"; then
    echo ""
    echo "SUCCESS - slot-2 bridge is UP on :$PORT (login $LOGIN@$SERVER)."
    echo "LILFISH now routes through this terminal (broker_login 963812, yaml already set)."
    exit 0
  fi
done
echo "    not answering yet - check: journalctl -u forexmind-bridge-slot$SLOT -n 50"
exit 1
