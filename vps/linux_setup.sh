#!/usr/bin/env bash
# =============================================================================
# ForexMind bridge setup for an UBUNTU VPS where MT5 ALREADY RUNS UNDER WINE.
#
# WHAT THIS SCRIPT DOES (and does NOT do):
#   DOES:  detect your EXISTING Wine prefix + MT5 - preferring the RUNNING
#          MT5 process itself - and attach to it; add Windows Python INSIDE
#          the same prefix if missing (required: the MetaTrader5 pip package
#          is Windows-only); install a systemd service (auto-start) + a
#          1-minute watchdog timer; open the bridge port in ufw if active.
#   NEVER: installs/reinstalls MetaTrader 5, changes Wine configuration,
#          touches your MT5 account/login, or edits the MT5 installation.
#
# Usage (from the repo root on the VPS):
#   sudo bash vps/linux_setup.sh --token 'your-long-secret'
#   sudo bash vps/linux_setup.sh --token '...' --port 8700 --prefix /path/.wine
# =============================================================================
set -euo pipefail

TOKEN="" ; PORT="8700" ; PREFIX_ARG="" ; DISPLAY_ARG=""
SLOT="1" ; SERVICE="forexmind-bridge" ; LOGIN="" ; PASSWORD="" ; SERVER=""
TERMINAL_ARG="" ; PORTABLE="1" ; BRIDGE_HOST=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --token)    TOKEN="$2"; shift 2 ;;
    --port)     PORT="$2"; shift 2 ;;
    --prefix)   PREFIX_ARG="$2"; shift 2 ;;
    --display)  DISPLAY_ARG="$2"; shift 2 ;;
    --slot)     SLOT="$2"; shift 2 ;;
    --service)  SERVICE="$2"; shift 2 ;;
    --login)    LOGIN="$2"; shift 2 ;;
    --password) PASSWORD="$2"; shift 2 ;;
    --server)   SERVER="$2"; shift 2 ;;
    --terminal) TERMINAL_ARG="$2"; shift 2 ;;
    --bridge-host) BRIDGE_HOST="$2"; shift 2 ;;
    --no-portable) PORTABLE="0"; shift ;;
    *) echo "unknown arg $1"; exit 1 ;;
  esac
done
if [[ -z "$TOKEN" || ${#TOKEN} -lt 16 ]]; then
  echo "ERROR: pass a strong token:  --token '16+ chars random secret'"; exit 1
fi
if [[ $EUID -ne 0 ]]; then echo "ERROR: run with sudo (systemd + firewall need root)."; exit 1; fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRIDGE_DIR="$REPO_DIR/vps-bridge"
[[ -f "$BRIDGE_DIR/bridge.py" ]] || { echo "ERROR: bridge.py not found at $BRIDGE_DIR"; exit 1; }

echo "==> [1/7] Detecting your EXISTING Wine prefix + MT5 (nothing is modified)"

declare -a CANDS=()      # candidate wine prefixes, best first
declare -A SEEN=()
add_cand() {
  # NB: must ALWAYS return 0 - under `set -e` a non-zero return from this
  # function silently kills the whole script when a candidate is missing.
  if [[ -n "$1" && -d "$1/drive_c" ]] && [[ -z "${SEEN[$1]:-}" ]]; then
    SEEN[$1]=1
    CANDS+=("$1")
  fi
  return 0
}

[[ -n "$PREFIX_ARG" ]] && add_cand "$PREFIX_ARG"
[[ -n "${WINEPREFIX:-}" ]] && add_cand "$WINEPREFIX"

# a) the RUNNING MT5 wins: read WINEPREFIX + DISPLAY from its process env
DETECTED_DISPLAY=""
for pid in $(pgrep -f 'terminal64\.exe' 2>/dev/null || true); do
  env_file="/proc/$pid/environ"
  [[ -r "$env_file" ]] || continue
  p="$(tr '\0' '\n' < "$env_file" 2>/dev/null | grep '^WINEPREFIX=' | cut -d= -f2- || true)"
  d="$(tr '\0' '\n' < "$env_file" 2>/dev/null | grep '^DISPLAY='  | cut -d= -f2- || true)"
  [[ -n "$d" && -z "$DETECTED_DISPLAY" ]] && DETECTED_DISPLAY="$d"
  add_cand "$p"
done
# also any running wineserver (covers prefixes of running wine apps)
for pid in $(pgrep -x wineserver 2>/dev/null || true); do
  env_file="/proc/$pid/environ"
  [[ -r "$env_file" ]] || continue
  p="$(tr '\0' '\n' < "$env_file" 2>/dev/null | grep '^WINEPREFIX=' | cut -d= -f2- || true)"
  add_cand "$p"
done

# b) common locations
for d in "$HOME"/.wine "$HOME"/.wine-* /root/.wine /home/*/.wine /home/*/.wine-* \
         /opt/.wine* /opt/*/.wine* /srv/.wine* /srv/*/.wine*; do
  [[ -d "$d" ]] && add_cand "$d"
done

# c) full-disk sweep for terminal64.exe under any drive_c (covers custom paths)
while IFS= read -r hit; do
  [[ -n "$hit" ]] || continue
  add_cand "${hit%%/drive_c/*}"
done < <(find / -xdev -maxdepth 9 -path '*/drive_c/*' -name 'terminal64.exe' \
             -not -path '*/system32/*' 2>/dev/null | head -20)

((${#CANDS[@]})) || { echo "ERROR: no Wine prefix with drive_c found anywhere."; exit 1; }

# explicit override (slot-2 points at the COPIED install in its own prefix)
if [[ -n "$TERMINAL_ARG" && -n "$PREFIX_ARG" ]]; then
  TERMINAL="$TERMINAL_ARG" ; PREFIX="$PREFIX_ARG"
elif [[ -n "$TERMINAL_ARG" ]]; then
  TERMINAL="$TERMINAL_ARG" ; PREFIX="$(dirname "$(dirname "$(dirname "$TERMINAL_ARG")")")"
else
# pick the first candidate that actually contains MT5
TERMINAL="" ; PREFIX=""
for p in "${CANDS[@]}"; do
  hit="$(find "$p/drive_c" -maxdepth 6 -iname 'terminal64.exe' -not -path '*/system32/*' 2>/dev/null | head -1 || true)"
  if [[ -n "$hit" ]]; then TERMINAL="$hit"; PREFIX="$p"; break; fi
done
fi
[[ -n "$TERMINAL" ]] || {
  echo "ERROR: no terminal64.exe (pass --terminal + --prefix for slot setups)."
  exit 1
}
if [[ -n "$DISPLAY_ARG" ]]; then DISPLAY_VAL="$DISPLAY_ARG"; else DISPLAY_VAL="${DETECTED_DISPLAY:-${DISPLAY:-:0}}"; fi
OWNER="$(stat -c '%U' "$PREFIX" 2>/dev/null || echo root)"
echo "    Wine prefix  : $PREFIX  (owner: $OWNER)"
echo "    MT5 terminal : $TERMINAL"
echo "    DISPLAY      : $DISPLAY_VAL"
if [[ "$SLOT" != "1" ]]; then
  echo "    slot $SLOT bind: ${BRIDGE_HOST:-<MANUAL: add BRIDGE_HOST to /etc/${SERVICE}.env>}"
  echo "    (the API container reaches the bridge on the docker host gateway)"
fi
echo "    (detected only - MT5, Wine and your account are left untouched)"
WINE_USER="$(stat -c '%U' "$PREFIX" 2>/dev/null || echo "$(id -un)")"
WINE_AS=""
if [[ "$WINE_USER" != "$(id -un)" ]]; then
  WINE_HOME="$(getent passwd "$WINE_USER" | cut -d: -f6)"
  WINE_AS="sudo -u $WINE_USER -H env HOME=$WINE_HOME"
  echo "    wine steps run as: $WINE_USER (the prefix owner)"
fi
wine_in_prefix() {
  $WINE_AS env WINEPREFIX="$PREFIX" DISPLAY="$DISPLAY_VAL" WINEDEBUG=-all wine "$@"
}

echo "==> [2/7] Ensuring Windows Python inside the SAME prefix (additive only)"
PYLIN=""
for cand in Python312 Python311 Python310 Python39; do
  if [[ -x "$PREFIX/drive_c/$cand/python.exe" ]]; then PYLIN="$PREFIX/drive_c/$cand/python.exe"; break; fi
done
if [[ -z "$PYLIN" ]]; then
  echo "    Windows Python not found in the prefix - installing Python 3.11 (additive)"
  echo "    into the same prefix. MT5/Wine config is NOT touched."
  PYVER="3.11.9"; PYFILE="python-$PYVER-amd64.exe"
  TMP="$(mktemp -d)"
  wget -q -O "$TMP/$PYFILE" "https://www.python.org/ftp/python/$PYVER/$PYFILE"
  chmod 755 "$TMP"; chmod 644 "$TMP/$PYFILE"
  wine_in_prefix "$TMP/$PYFILE" /quiet InstallAllUsers=1 \
    PrependPath=1 Include_test=0 TargetDir='C:\Python311' || true
  rm -rf "$TMP"
  PYLIN="$PREFIX/drive_c/Python311/python.exe"
fi
[[ -x "$PYLIN" ]] || { echo "ERROR: Windows Python still missing at $PYLIN"; exit 1; }
# Forward slashes ON PURPOSE: systemd unescapes backslashes inside unit
# files (\b = backspace) which corrupted the path to ...x08ridge.py.
# Wine accepts forward-slash DOS paths (verified live on the VPS).
WYPY="C:${PYLIN#"$PREFIX/drive_c"}"
WBRIDGE="Z:$BRIDGE_DIR/bridge.py"
echo "    python: $PYLIN"

echo "==> [3/7] Installing bridge dependencies (inside the prefix's Python, as $WINE_USER)"
wine_in_prefix "$WYPY" -m pip install --quiet \
  MetaTrader5 fastapi 'uvicorn[standard]' pydantic requests

echo "==> [4/7] Writing /etc/forexmind-bridge.env (token + paths)"
cat > "/etc/${SERVICE}.env" <<EOF
BRIDGE_TOKEN=$TOKEN
BRIDGE_PORT=$PORT
BRIDGE_SLOT=$SLOT
WINEPREFIX=$PREFIX
DISPLAY=$DISPLAY_VAL
MT5_TERMINAL_EXE=$TERMINAL
MT5_TERMINAL_PATH=$TERMINAL
MT5_PORTABLE=$PORTABLE
EOF
if [[ -n "$BRIDGE_HOST" ]]; then
  echo "BRIDGE_HOST=$BRIDGE_HOST" >> "/etc/${SERVICE}.env"
fi
if [[ -n "$LOGIN" && -n "$PASSWORD" && -n "$SERVER" ]]; then
  cat >> "/etc/${SERVICE}.env" <<EOF
# auto-login (the bridge re-logins on every (re)start and on account change)
MT5_LOGIN=$LOGIN
MT5_PASSWORD=$PASSWORD
MT5_SERVER=$SERVER
EOF
fi
chmod 600 "/etc/${SERVICE}.env"

echo "==> [5/7] systemd service forexmind-bridge (runs as '$OWNER' - your MT5's user)"
USER_LINES=""
[[ "$OWNER" != "root" ]] && USER_LINES="User=$OWNER"$'\n'"Environment=HOME=$(getent passwd "$OWNER" | cut -d: -f6)"
cat > "/etc/systemd/system/${SERVICE}.service" <<EOF
[Unit]
Description=ForexMind MT5 bridge slot $SLOT (Wine; auto-login + auto-restart)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=/etc/${SERVICE}.env
WorkingDirectory=$BRIDGE_DIR
$USER_LINES
ExecStart=/usr/bin/wine "$WYPY" "$WBRIDGE"
Restart=always
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/forexmind-watchdog.service <<EOF
[Unit]
Description=ForexMind bridge watchdog (one pass)
After=forexmind-bridge.service

[Service]
Type=oneshot
EnvironmentFile=/etc/forexmind-bridge.env
$USER_LINES
ExecStart=$REPO_DIR/vps/linux_watchdog.sh
EOF

cat > /etc/systemd/system/forexmind-watchdog.timer <<EOF
[Unit]
Description=Run ForexMind watchdog every minute

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF
chmod +x "$REPO_DIR/vps/linux_watchdog.sh"

echo "==> [6/7] Firewall (ufw if active) - NOTE: also open TCP $PORT in your"
echo "    cloud provider's security group, ufw alone is not enough."
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null && echo "    ufw: TCP $PORT allowed"
else
  echo "    ufw not active - skipping (cloud firewall still applies)"
fi

systemctl daemon-reload
systemctl enable --now "${SERVICE}.service" >/dev/null 2>&1 || true
systemctl enable --now forexmind-watchdog.timer >/dev/null 2>&1 || true

echo "==> [7/7] Health check (your running MT5 should answer)"
sleep 10
if curl -sf -m 8 -H "X-Bridge-Token: $TOKEN" "http://127.0.0.1:$PORT/health"; then
  echo ""
  echo "SUCCESS - bridge is UP and attached to your existing MT5."
else
  echo "    not answering yet (Wine/Python first-run can be slow). Check:"
  echo "      journalctl -u forexmind-bridge -n 50"
  echo "    then re-test:"
  echo "      curl -s -H 'X-Bridge-Token: <token>' http://127.0.0.1:$PORT/health"
fi
echo ""
echo "No secrets to send anywhere - the cloud already has the same token."
