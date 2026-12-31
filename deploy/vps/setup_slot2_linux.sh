#!/usr/bin/env bash
# =============================================================================
# ForexMind - SECOND MT5 TERMINAL + slot-2 bridge (Linux VPS, Wine)
#
# Owner decision 2026-12-31: the NEW terminal serves LILFISH (the LIVE Aqua
# 963812). The already-logged-in terminal (999686) stays the PROP-firm
# challenge terminal on the slot-1 bridge - nothing there is touched.
#
# STRATEGY (v2, after the v1 installer hang): NEVER run the MetaQuotes GUI
# installer on a headless display. Instead COPY the proven, working MT5
# installation from terminal 1 into a brand-new Wine prefix and run it in
# PORTABLE mode (its own data folder) - same binaries, fully separate login
# and data, no download, no GUI.
#
# USAGE (from the repo root on the VPS):
#   sudo bash deploy/vps/setup_slot2_linux.sh \
#     --login 963812 --server 'AquaFunded-Server' \
#     --password '<LIVE_963812_PASSWORD>' --bridge-host 172.18.0.1
#
# What it does:
#   1. resolves the REAL MT5 owner user + terminal-1 install (never /root)
#   2. creates a fresh Wine prefix (/home/<owner>/.mt5_lilfish) via wineboot
#   3. copies terminal 1's "Program Files/MetaTrader 5" into it (portable)
#   4. installs Windows Python + deps inside the new prefix
#   5. systemd forexmind-bridge-slot2 (:8701, MT5_LOGIN auto-login,
#      MT5_PORTABLE=1, Restart=always, enabled on boot) + Xvfb :100 service
#   6. registers with the 1-minute watchdog (revives a dead slot)
#   7. ufw + /health verification loop
# =============================================================================
set -euo pipefail

LOGIN="" ; SERVER="AquaFunded-Server" ; PASSWORD="" ; BRIDGE_HOST="172.18.0.1"
PORT="8701" ; SLOT="2" ; TOKEN="fxm-56fc0246fa3e92351ff959c66539222989c96c7d"
PREFIX_ARG="" ; DISPLAY_VAL=":100" ; SERVICE="forexmind-bridge-slot2"
OWNER_ARG="" ; T1_PREFIX_ARG=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --login)       LOGIN="$2"; shift 2 ;;
    --server)      SERVER="$2"; shift 2 ;;
    --password)    PASSWORD="$2"; shift 2 ;;
    --bridge-host) BRIDGE_HOST="$2"; shift 2 ;;
    --port)        PORT="$2"; shift 2 ;;
    --slot)        SLOT="$2"; shift 2 ;;
    --service)     SERVICE="$2"; shift 2 ;;
    --token)       TOKEN="$2"; shift 2 ;;
    --prefix)      PREFIX_ARG="$2"; shift 2 ;;
    --display)     DISPLAY_VAL="$2"; shift 2 ;;
    --owner)       OWNER_ARG="$2"; shift 2 ;;
    --t1-prefix)   T1_PREFIX_ARG="$2"; shift 2 ;;
    *) echo "unknown arg $1"; exit 1 ;;
  esac
done
[[ -n "$LOGIN" && -n "$PASSWORD" ]] || {
  echo "ERROR: --login and --password are required (LILFISH = 963812)"; exit 1; }
[[ $EUID -eq 0 ]] || { echo "ERROR: run with sudo"; exit 1; }

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "==> [1/7] Resolving the REAL MT5 owner + terminal-1 install (never /root)"
OWNER=""
T1_PREFIX=""
if [[ -n "$OWNER_ARG" && -n "$T1_PREFIX_ARG" ]]; then
  # explicit pin (recommended): no auto-detection guessing
  OWNER="$OWNER_ARG" ; T1_PREFIX="$T1_PREFIX_ARG"
else
  for pid in $(pgrep -x wineserver 2>/dev/null || true); do
    ENV_FILE="/proc/$pid/environ"
    [[ -r "$ENV_FILE" ]] || continue
    U="$(stat -c '%U' "/proc/$pid" 2>/dev/null || true)"
    [[ "$U" == "root" ]] && continue          # leftover junk wineservers (failed v1) - skip
    P="$(tr '\0' '\n' < "$ENV_FILE" 2>/dev/null | grep '^WINEPREFIX=' | cut -d= -f2- || true)"
    case "$P" in /root/*) continue ;; esac
    if [[ -n "$P" ]]; then T1_PREFIX="$P"; OWNER="${OWNER:-$U}"; break; fi
  done
fi
[[ -n "$OWNER" ]] || OWNER="$(logname 2>/dev/null || echo "${SUDO_USER:-forexmind}")"
[[ "$OWNER" == "root" ]] && OWNER="forexmind"   # this box: MT5 runs as forexmind
OWNER_HOME="$(getent passwd "$OWNER" | cut -d: -f6)"
[[ -n "$OWNER_HOME" ]] || { echo "ERROR: no home for user '$OWNER'"; exit 1; }
if [[ -z "$T1_PREFIX" ]]; then
  for d in "$OWNER_HOME/.mt5" "$OWNER_HOME"/.mt5-* "$OWNER_HOME/.wine" "$OWNER_HOME"/.wine-*; do
    [[ -d "$d" ]] && T1_PREFIX="$d" && break
  done
fi
T1_EXE="$(find "$T1_PREFIX/drive_c/Program Files" -maxdepth 5 -iname 'terminal64.exe' 2>/dev/null | head -1)"
if [[ -z "$T1_EXE" && -n "$OWNER_ARG" && -z "$T1_PREFIX_ARG" ]]; then
  echo "ERROR: no terminal64.exe under $T1_PREFIX - rerun with --t1-prefix <path>"
  exit 1
fi
[[ -n "$T1_PREFIX" && -d "$T1_PREFIX" ]] || { echo "ERROR: terminal-1 Wine prefix not found under $OWNER_HOME"; exit 1; }
T1_DIR="$(find "$T1_PREFIX/drive_c/Program Files" -maxdepth 3 -type d -iname 'MetaTrader 5*' 2>/dev/null | head -1)"
T1_EXE="$(find "$T1_PREFIX/drive_c/Program Files" -maxdepth 5 -iname 'terminal64.exe' 2>/dev/null | head -1)"
[[ -n "$T1_EXE" ]] || { echo "ERROR: terminal64.exe not found in $T1_PREFIX"; exit 1; }
T1_DIR="$(dirname "$T1_EXE")"
PREFIX="${PREFIX_ARG:-$OWNER_HOME/.mt5_lilfish}"
# every wine command below (prefix init, Windows-Python install, the bridge)
# MUST see the Xvfb display - nothing exports DISPLAY under sudo
export DISPLAY="$DISPLAY_VAL"
export WINEDEBUG=-all
echo "    owner        : $OWNER ($OWNER_HOME)"
echo "    terminal-1   : $T1_DIR (prefix $T1_PREFIX) - UNTOUCHED"
echo "    new prefix   : $PREFIX (portable)"
echo "    display      : $DISPLAY_VAL (exported)"

echo "==> [2/7] Persistent Xvfb $DISPLAY_VAL for the new terminal"
cat > /etc/systemd/system/forexmind-xvfb2.service <<EOF
[Unit]
Description=Xvfb display $DISPLAY_VAL for ForexMind MT5 slot $SLOT
After=multi-user.target

[Service]
Type=simple
User=$OWNER
Environment=HOME=$OWNER_HOME
ExecStart=/usr/bin/Xvfb $DISPLAY_VAL -screen 0 1280x900x24
Restart=always

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable --now forexmind-xvfb2.service >/dev/null 2>&1 || true
for i in $(seq 1 10); do
  [[ -S "/tmp/.X11-unix/X${DISPLAY_VAL#:}" ]] && break
  sleep 1
done
[[ -S "/tmp/.X11-unix/X${DISPLAY_VAL#:}" ]] \
  || { echo "ERROR: Xvfb $DISPLAY_VAL socket missing - check journalctl -u forexmind-xvfb2"; exit 1; }
echo "    Xvfb socket present: /tmp/.X11-unix/X${DISPLAY_VAL#:}"

echo "==> [3/7] Fresh Wine prefix + COPY of the proven terminal (no GUI installer)"
PREFIX_READY=""
for attempt in 1 2 3; do
  sudo -u "$OWNER" env HOME="$OWNER_HOME" WINEPREFIX="$PREFIX" \
    DISPLAY="$DISPLAY_VAL" WINEDEBUG=-all timeout 420 wineboot -i >/dev/null 2>&1 || true
  if sudo -u "$OWNER" test -f "$PREFIX/drive_c/windows/system32/kernel32.dll"; then
    PREFIX_READY=1
    echo "    prefix initialized (kernel32.dll present) - attempt $attempt"
    break
  fi
  echo "    prefix not ready yet (attempt $attempt) - re-running wineboot"
done
[[ -n "$PREFIX_READY" ]] || {
  echo "ERROR: Wine prefix failed to initialize (no kernel32.dll)."
  echo "       Check: journalctl -u forexmind-xvfb2 -n 20 ; ls /tmp/.X11-unix/"
  exit 1
}
mkdir -p "$PREFIX/drive_c/Program Files"
rm -rf "$PREFIX/drive_c/Program Files/MetaTrader 5"
cp -a "$T1_DIR" "$PREFIX/drive_c/Program Files/MetaTrader 5"
chown -R "$OWNER:$OWNER" "$PREFIX"
TERM_EXE="$PREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe"
[[ -f "$TERM_EXE" ]] || { echo "ERROR: copy failed - terminal64.exe missing"; exit 1; }
echo "    copied: $TERM_EXE (portable data folder lives inside the install)"

echo "==> [3.5/7] Copying the broker server list from terminal 1 (portable data
    folder is fresh - without servers.dat the terminal wedges on an unknown
    server and initialize() never returns)"
SRC_SRV="$(find "$T1_PREFIX/drive_c/users" -name servers.dat -path '*config*' 2>/dev/null | head -1)"
if [[ -n "$SRC_SRV" ]]; then
  mkdir -p "$(dirname "$TERM_EXE")/config"
  cp "$SRC_SRV" "$(dirname "$TERM_EXE")/config/servers.dat"
  chown "$OWNER:$OWNER" "$(dirname "$TERM_EXE")/config/servers.dat"
  echo "    copied: $SRC_SRV"
else
  echo "    WARNING: no servers.dat found under $T1_PREFIX/drive_c/users -"
  echo "    if login wedges, copy it manually from terminal 1's data folder"
fi

echo "==> [3.6/7] First-run SETTLE: run the copied terminal once, alone, so it
    finishes indicator recompile + LiveUpdate in peace (the bridge respawning
    it mid-chores is what wedges the login)"
sudo -u "$OWNER" env HOME="$OWNER_HOME" WINEPREFIX="$PREFIX" \
  DISPLAY="$DISPLAY_VAL" WINEDEBUG=-all \
  nohup wine "$TERM_EXE" /portable >/dev/null 2>&1 &
echo "    settling 180s (one-time; the terminal updates itself and goes idle)"
sleep 180
pkill -f "$PREFIX" 2>/dev/null || true
sleep 3

echo "==> [4/7] Slot-$SLOT bridge service (auto-login $LOGIN@$SERVER, Restart=always)"
sudo -E env HOME="$OWNER_HOME" bash "$REPO_DIR/vps/linux_setup.sh" \
  --token "$TOKEN" --port "$PORT" --slot "$SLOT" --service "$SERVICE" \
  --prefix "$PREFIX" --display "$DISPLAY_VAL" --terminal "$TERM_EXE" \
  --bridge-host "$BRIDGE_HOST" \
  --login "$LOGIN" --password "$PASSWORD" --server "$SERVER"

echo "==> [5/7] Registering slot $SLOT with the 1-minute watchdog"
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

echo "==> [6/7] Firewall (ufw) - API container reaches the host on $BRIDGE_HOST:$PORT"
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null && echo "    ufw: TCP $PORT allowed"
fi

echo "==> [7/7] Health check (first Wine start of the copied terminal can take ~30-60s)"
UP=0
for i in $(seq 1 24); do
  sleep 5
  if curl -sf -m 8 -H "X-Bridge-Token: $TOKEN" "http://127.0.0.1:$PORT/health"; then
    echo ""
    echo "SUCCESS - slot-$SLOT bridge is UP on :$PORT (login $LOGIN@$SERVER, portable)."
    UP=1
    break
  fi
done
if [[ "$UP" != "1" ]]; then
  echo "    not answering yet - check: journalctl -u $SERVICE -n 50"
  exit 1
fi
echo "Next: nothing - LILFISH already routes here (account_profiles.yaml)."
echo "Cleanup note: a leftover /root/.mt5_challenge from the v1 attempt can be removed:"
echo "  sudo rm -rf /root/.mt5_challenge"
