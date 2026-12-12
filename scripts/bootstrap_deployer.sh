#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${HOME}/.local/share/cahngge-deployer"
CONFIG_DIR="${HOME}/.config/cahngge-deployer"
RAW_BASE="https://raw.githubusercontent.com/heluofan/cahngge/main"
DEPLOY_ROOT="${DEPLOY_AGENT_ROOT:-/data/heluofan}"
AGENT_BIND="${DEPLOY_AGENT_BIND:-127.0.0.1}"
AGENT_PORT="${DEPLOY_AGENT_PORT:-8099}"
CORS_ORIGINS="${DEPLOY_AGENT_CORS_ORIGINS:-https://heluofan.github.io}"

if [[ ! -d "$DEPLOY_ROOT" || ! -w "$DEPLOY_ROOT" ]]; then
  echo "Deployment root does not exist or is not writable: $DEPLOY_ROOT" >&2
  echo "Run this bootstrap as the normal GPU-server user that owns /data/heluofan." >&2
  exit 1
fi
command -v curl >/dev/null 2>&1 || { echo "curl is required." >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 is required." >&2; exit 1; }
PYTHON_BIN="$(command -v python3)"

mkdir -p "$INSTALL_DIR" "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"

if [[ -n "${DEPLOY_AGENT_SOURCE:-}" ]]; then
  if [[ ! -f "$DEPLOY_AGENT_SOURCE" ]]; then
    echo "DEPLOY_AGENT_SOURCE does not exist: $DEPLOY_AGENT_SOURCE" >&2
    exit 1
  fi
  install -m 600 "$DEPLOY_AGENT_SOURCE" "$INSTALL_DIR/deployer_agent.py"
else
  # 直连 raw.githubusercontent.com 在国内常被中断，逐个镜像回退。
  RAW_PROXIES="${CAHNGGE_GIT_PROXIES:-https://gh-proxy.com/,https://ghfast.top/,https://hub.gitmirror.com/,https://ghproxy.net/}"
  RAW_CANDIDATES=("$RAW_BASE")
  OLD_IFS="$IFS"; IFS=','
  for RAW_PREFIX in $RAW_PROXIES; do
    [[ -n "$RAW_PREFIX" ]] && RAW_CANDIDATES+=("${RAW_PREFIX}${RAW_BASE}")
  done
  IFS="$OLD_IFS"
  FETCHED=0
  for RAW_CANDIDATE in "${RAW_CANDIDATES[@]}"; do
    echo "尝试下载 deployer_agent.py：$RAW_CANDIDATE"
    if curl -fsSL "$RAW_CANDIDATE/scripts/deployer_agent.py" -o "$INSTALL_DIR/deployer_agent.py"; then
      FETCHED=1
      break
    fi
    echo "该地址不可用，切换下一个。" >&2
  done
  if [[ "$FETCHED" -ne 1 ]]; then
    echo "deployer_agent.py 下载失败：所有地址均不可用。" >&2
    exit 1
  fi
  chmod 600 "$INSTALL_DIR/deployer_agent.py"
fi
"$PYTHON_BIN" -m py_compile "$INSTALL_DIR/deployer_agent.py"

TOKEN_FILE="$CONFIG_DIR/token"
if [[ ! -s "$TOKEN_FILE" ]]; then
  "$PYTHON_BIN" -c 'import secrets,sys; open(sys.argv[1],"w").write(secrets.token_urlsafe(48)+"\n")' "$TOKEN_FILE"
fi
chmod 600 "$TOKEN_FILE"

cat > "$CONFIG_DIR/agent.env" <<EOF
DEPLOY_AGENT_TOKEN_FILE=$TOKEN_FILE
DEPLOY_AGENT_ROOT=$DEPLOY_ROOT
DEPLOY_AGENT_BIND=$AGENT_BIND
DEPLOY_AGENT_PORT=$AGENT_PORT
DEPLOY_AGENT_CORS_ORIGINS=$CORS_ORIGINS
EOF
chmod 600 "$CONFIG_DIR/agent.env"

cat > "$INSTALL_DIR/run.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
set -a
source "$CONFIG_DIR/agent.env"
set +a
exec "$PYTHON_BIN" "$INSTALL_DIR/deployer_agent.py"
EOF
chmod 700 "$INSTALL_DIR/run.sh"

UNIT_DIR="$HOME/.config/systemd/user"
UNIT_FILE="$UNIT_DIR/cahngge-deployer.service"
mkdir -p "$UNIT_DIR"
cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Cahngge One-click GPU Deployment Agent
After=network-online.target

[Service]
Type=simple
ExecStart=/bin/bash $INSTALL_DIR/run.sh
Restart=always
RestartSec=3
UMask=0077

[Install]
WantedBy=default.target
EOF

STARTED=0
LINGER_ENABLED=0
if command -v loginctl >/dev/null 2>&1; then
  if loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q "Linger=yes"; then
    LINGER_ENABLED=1
  elif command -v sudo >/dev/null 2>&1 && sudo -n loginctl enable-linger "$USER" >/dev/null 2>&1; then
    LINGER_ENABLED=1
    echo "Enabled systemd user lingering for reboot persistence."
  fi
fi

if [[ "$LINGER_ENABLED" -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
  if systemctl --user daemon-reload >/dev/null 2>&1 &&
     systemctl --user enable --now cahngge-deployer.service >/dev/null 2>&1 &&
     systemctl --user restart cahngge-deployer.service >/dev/null 2>&1 &&
     systemctl --user is-active --quiet cahngge-deployer.service; then
    STARTED=1
    echo "Deployment agent installed as a persistent systemd user service."
  fi
fi

if [[ "$STARTED" -ne 1 ]]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user stop cahngge-deployer.service >/dev/null 2>&1 || true
  fi
  PID_FILE="$INSTALL_DIR/deployer.pid"
  if [[ -s "$PID_FILE" ]]; then
    OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ "$OLD_PID" =~ ^[0-9]+$ ]] && kill -0 "$OLD_PID" 2>/dev/null; then
      if tr '\0' ' ' < "/proc/$OLD_PID/cmdline" 2>/dev/null | grep -Fq "$INSTALL_DIR/deployer_agent.py"; then
        kill "$OLD_PID" || true
        sleep 1
      fi
    fi
  fi
  # pid 文件可能过期或丢失：如果端口仍被本项目自己的旧代理占着，按端口兜底清理，
  # 否则新进程会因 "Address already in use" 启动失败。
  if command -v ss >/dev/null 2>&1; then
    for PORT_PID in $(ss -lntpH "sport = :$AGENT_PORT" 2>/dev/null | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u); do
      [[ -n "$PORT_PID" ]] || continue
      if tr '\0' ' ' < "/proc/$PORT_PID/cmdline" 2>/dev/null | grep -Fq "deployer_agent.py"; then
        kill "$PORT_PID" 2>/dev/null || true
        sleep 1
      fi
    done
  fi
  nohup /bin/bash "$INSTALL_DIR/run.sh" >> "$INSTALL_DIR/deployer.log" 2>&1 </dev/null &
  echo $! > "$PID_FILE"
  chmod 600 "$PID_FILE"
  sleep 1
  if ! kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Deployment agent failed to start. Check $INSTALL_DIR/deployer.log" >&2
    exit 1
  fi
  echo "Deployment agent started in the background (systemd lingering unavailable)."
  if command -v crontab >/dev/null 2>&1; then
    printf -v CRON_LINE '@reboot /bin/bash "%s/run.sh" >> "%s/deployer.log" 2>&1' "$INSTALL_DIR" "$INSTALL_DIR"
    (crontab -l 2>/dev/null | grep -Fv "$INSTALL_DIR/run.sh" || true; echo "$CRON_LINE") | crontab -
    echo "Added an @reboot entry; the agent will restore the last deployed app after a server reboot."
  else
    echo "NOTE: crontab is unavailable; this background agent will need to be started again after a reboot."
  fi
fi

echo
echo "Cahngge deployment agent is ready."
echo "Listen address: $AGENT_BIND:$AGENT_PORT"
echo "Allowed deployment root: $DEPLOY_ROOT"
echo "Use an HTTPS reverse proxy: /deploy/* -> http://127.0.0.1:$AGENT_PORT/*"
echo
echo "Copy this one-time display of your deployment key into the web UI:"
echo "------------------------------------------------------------------"
cat "$TOKEN_FILE"
echo "------------------------------------------------------------------"
echo "Keep this key private. It can deploy/update the cahngge app inside $DEPLOY_ROOT."
