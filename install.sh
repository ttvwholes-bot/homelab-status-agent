#!/usr/bin/env bash
# Install the Home Office status agent for the current user (no sudo needed).
#
#   ./install.sh [--host HOST] [--port PORT] [--token-stdin] [--timer] [--no-start]
#   ./install.sh --uninstall
#
#   --host HOST     main PC name or LAN IP (default MAIN_PC)
#   --port PORT     Home Office server port (default 8790)
#   --token-stdin   read the token from stdin instead of prompting
#   --timer         run as a 15 s systemd timer instead of a long-running service
#   --no-start      copy files only; don't touch systemd
#   --uninstall     stop and remove the agent (keeps ~/.config/homeoffice)
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
LOGINCTL="${LOGINCTL:-loginctl}"
LIB="$HOME/.local/lib/homeoffice"
CFG="$HOME/.config/homeoffice"
UNITS="$HOME/.config/systemd/user"
SERVICE=homeoffice-agent.service
TIMER=homeoffice-agent.timer
ONCE=homeoffice-agent-once.service

HOST="" PORT="" TOKEN_STDIN=0 TIMER_MODE=0 START=1 UNINSTALL=0

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; }
warn() { echo "warning: $*" >&2; }
die() { echo "error: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --host) [ $# -ge 2 ] || die "--host needs a value"; HOST="$2"; shift 2 ;;
    --port) [ $# -ge 2 ] || die "--port needs a value"; PORT="$2"; shift 2 ;;
    --token-stdin) TOKEN_STDIN=1; shift ;;
    --timer) TIMER_MODE=1; shift ;;
    --no-start) START=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
done

if [ "$UNINSTALL" = 1 ]; then
  if [ "$START" = 1 ]; then
    "$SYSTEMCTL" --user disable --now "$SERVICE" "$TIMER" 2>/dev/null || true
  fi
  rm -f "$UNITS/$SERVICE" "$UNITS/$TIMER" "$UNITS/$ONCE"
  rm -rf "$LIB"
  if [ "$START" = 1 ]; then "$SYSTEMCTL" --user daemon-reload || true; fi
  echo "Removed the agent. Your token and settings stay in $CFG."
  exit 0
fi

command -v python3 >/dev/null 2>&1 || die "python3 not found (sudo apt install python3)"
python3 -c 'import psutil' 2>/dev/null \
  || warn "psutil missing, CPU/RAM will show 'unavailable'. Fix: sudo apt install python3-psutil"
command -v nvidia-smi >/dev/null 2>&1 \
  || warn "nvidia-smi not found, GPU will show 'unavailable'. Install the NVIDIA driver for the GTX 1060."

umask 077
install -d -m 700 "$CFG"
install -d -m 755 "$LIB" "$UNITS"
install -m 755 "$SRC/homeoffice_agent.py" "$LIB/homeoffice_agent.py"
install -m 644 "$SRC/README.md" "$LIB/README.md" 2>/dev/null || true
for u in "$SERVICE" "$TIMER" "$ONCE"; do
  install -m 644 "$SRC/systemd/$u" "$UNITS/$u"
done

# Settings: rewrite when --host/--port given or no file yet; otherwise keep.
if [ -n "$HOST" ] || [ -n "$PORT" ] || [ ! -f "$CFG/agent.env" ]; then
  old_host="" old_port=""
  if [ -f "$CFG/agent.env" ]; then
    old_host="$(sed -n 's/^HOMEOFFICE_HOST=//p' "$CFG/agent.env" | tail -n1)"
    old_port="$(sed -n 's/^HOMEOFFICE_PORT=//p' "$CFG/agent.env" | tail -n1)"
  fi
  {
    echo "# Home Office agent settings (read by the systemd units and the agent)"
    echo "HOMEOFFICE_HOST=${HOST:-${old_host:-MAIN_PC}}"
    echo "HOMEOFFICE_PORT=${PORT:-${old_port:-8790}}"
  } > "$CFG/agent.env"
  chmod 600 "$CFG/agent.env"
fi

# Token: never echoed, always chmod 600.
write_token() {
  local t="$1"
  [ -n "$t" ] || die "empty token"
  local tmp
  tmp="$(mktemp "$CFG/.token.XXXXXX")"
  printf '%s\n' "$t" > "$tmp"
  chmod 600 "$tmp"
  mv -f "$tmp" "$CFG/token"
}
if [ "$TOKEN_STDIN" = 1 ]; then
  IFS= read -r tok || true
  write_token "$(printf '%s' "$tok" | tr -d '[:space:]')"
  unset tok
elif [ -f "$CFG/token" ]; then
  chmod 600 "$CFG/token"
elif [ -t 0 ]; then
  IFS= read -rs -p "Home Office token (input hidden): " tok; echo
  write_token "$(printf '%s' "$tok" | tr -d '[:space:]')"
  unset tok
else
  warn "no token at $CFG/token. The agent waits until you create it (chmod 600)."
fi

if [ "$START" = 0 ]; then
  echo "Files installed. Start later with: systemctl --user enable --now $SERVICE"
  exit 0
fi

"$SYSTEMCTL" --user daemon-reload
if [ "$TIMER_MODE" = 1 ]; then
  "$SYSTEMCTL" --user disable --now "$SERVICE" 2>/dev/null || true
  "$SYSTEMCTL" --user enable --now "$TIMER"
  unit="$TIMER" logunit="$ONCE"
else
  "$SYSTEMCTL" --user disable --now "$TIMER" 2>/dev/null || true
  "$SYSTEMCTL" --user enable --now "$SERVICE"
  "$SYSTEMCTL" --user restart "$SERVICE"
  unit="$SERVICE" logunit="$SERVICE"
fi
# Keep it running after logout and start it at boot without a login.
"$LOGINCTL" enable-linger "${USER:-$(id -un)}" \
  || warn "could not enable linger; the agent stops when you log out (fix: sudo loginctl enable-linger $USER)"

echo "Installed and started $unit."
echo "Check it:  journalctl --user -u $logunit -f"
