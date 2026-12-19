#!/usr/bin/env bash
set -euo pipefail

LABEL="com.investment.dashboard"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG_FILE="$HOME/Library/Logs/investment-dashboard.log"
UID_NUM="$(id -u)"

case "${1:-status}" in
  status)
    launchctl print "gui/${UID_NUM}/${LABEL}" 2>/dev/null | grep -E "state =|pid =|last exit code =" || echo "未运行"
    ;;
  logs)
    tail -n 50 -f "$LOG_FILE"
    ;;
  restart)
    launchctl kickstart -k "gui/${UID_NUM}/${LABEL}"
    echo "✅ 已重启 ${LABEL}"
    ;;
  stop)
    launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
    echo "⏹️ 已停止 ${LABEL}"
    ;;
  start)
    launchctl bootstrap "gui/${UID_NUM}" "$PLIST"
    echo "▶️ 已启动 ${LABEL}"
    ;;
  *)
    echo "用法: $0 {status|logs|restart|stop|start}"
    exit 1
    ;;
esac
