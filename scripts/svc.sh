#!/usr/bin/env bash
set -euo pipefail

PREFIX="com.personal."
AGENTS_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs/personal"
UID_NUM="$(id -u)"

usage() {
  cat <<'EOF'
svc — 统一管理本机所有 com.personal.* launchd 服务

用法:
  svc status [name|all]     查看所有或指定服务状态（默认 all）
  svc start <name|all>      启动指定或全部服务
  svc stop <name|all>       停止指定或全部服务
  svc restart <name|all>    重启指定或全部服务
  svc logs <name> [lines]   实时跟踪日志（默认最近 50 行）
  svc list                  列出所有已注册的 com.personal.* 服务名

新增服务只需在 ~/Library/LaunchAgents/ 下放置 com.personal.<name>.plist，svc 自动纳管。
EOF
}

discover_services() {
  local f base
  shopt -s nullglob
  for f in "${AGENTS_DIR}/${PREFIX}"*.plist; do
    base="$(basename "$f" .plist)"
    echo "${base#${PREFIX}}"
  done
  shopt -u nullglob
}

plist_for() {
  echo "${AGENTS_DIR}/${PREFIX}${1}.plist"
}

label_for() {
  echo "${PREFIX}${1}"
}

log_for() {
  local plist="$1"
  local log_path
  log_path="$(/usr/libexec/PlistBuddy -c 'Print :StandardOutPath' "$plist" 2>/dev/null || true)"
  if [[ -n "$log_path" ]]; then
    echo "$log_path"
  else
    local base
    base="$(basename "$plist" .plist)"
    echo "${LOG_DIR}/${base#${PREFIX}}.log"
  fi
}

require_service() {
  local name="$1"
  local plist
  plist="$(plist_for "$name")"
  if [[ ! -f "$plist" ]]; then
    echo "❌ 未找到服务 '${name}'（缺少 ${plist}）" >&2
    exit 1
  fi
}

show_status_one() {
  local name="$1"
  local label plist info state pid exit_code log_path
  label="$(label_for "$name")"
  plist="$(plist_for "$name")"
  log_path="$(log_for "$plist")"
  info="$(launchctl print "gui/${UID_NUM}/${label}" 2>/dev/null || true)"
  if [[ -z "$info" ]]; then
    state="stopped"
    pid="-"
    exit_code="-"
  else
    state="$(echo "$info" | awk -F' = ' '/^\tstate =/{print $2; exit}')"
    pid="$(echo "$info" | awk -F' = ' '/^\tpid =/{print $2; exit}')"
    exit_code="$(echo "$info" | awk -F' = ' '/^\tlast exit code =/{print $2; exit}')"
    [[ -z "$state" ]] && state="loaded"
    [[ -z "$pid" ]] && pid="-"
    [[ -z "$exit_code" ]] && exit_code="-"
  fi
  printf "%-16s %-10s %-8s %-16s %s\n" "$name" "$state" "$pid" "$exit_code" "$log_path"
}

do_start_one() {
  local name="$1"
  local label plist
  require_service "$name"
  label="$(label_for "$name")"
  plist="$(plist_for "$name")"
  mkdir -p "$LOG_DIR"
  if launchctl print "gui/${UID_NUM}/${label}" >/dev/null 2>&1; then
    launchctl kickstart -k "gui/${UID_NUM}/${label}"
    echo "🔄 已重启 ${label}"
  else
    launchctl bootstrap "gui/${UID_NUM}" "$plist"
    echo "▶️  已启动 ${label}"
  fi
}

do_stop_one() {
  local name="$1"
  local label
  require_service "$name"
  label="$(label_for "$name")"
  launchctl bootout "gui/${UID_NUM}/${label}" 2>/dev/null || true
  echo "⏹️  已停止 ${label}"
}

do_restart_one() {
  local name="$1"
  local label plist
  require_service "$name"
  label="$(label_for "$name")"
  plist="$(plist_for "$name")"
  if launchctl print "gui/${UID_NUM}/${label}" >/dev/null 2>&1; then
    launchctl kickstart -k "gui/${UID_NUM}/${label}"
    echo "🔄 已重启 ${label}"
  else
    mkdir -p "$LOG_DIR"
    launchctl bootstrap "gui/${UID_NUM}" "$plist"
    echo "▶️  已启动 ${label}"
  fi
}

resolve_targets() {
  local target="${1:-all}"
  if [[ "$target" == "all" ]]; then
    discover_services
  else
    require_service "$target"
    echo "$target"
  fi
}

cmd="${1:-status}"
target="${2:-all}"

case "$cmd" in
  -h|--help|help)
    usage
    ;;
  list)
    discover_services
    ;;
  status)
    printf "%-16s %-10s %-8s %-16s %s\n" "SERVICE" "STATE" "PID" "LAST_EXIT" "LOG"
    printf "%-16s %-10s %-8s %-16s %s\n" "-------" "-----" "---" "---------" "---"
    while IFS= read -r svc; do
      [[ -n "$svc" ]] && show_status_one "$svc"
    done < <(resolve_targets "$target")
    ;;
  start)
    while IFS= read -r svc; do
      [[ -n "$svc" ]] && do_start_one "$svc"
    done < <(resolve_targets "$target")
    ;;
  stop)
    while IFS= read -r svc; do
      [[ -n "$svc" ]] && do_stop_one "$svc"
    done < <(resolve_targets "$target")
    ;;
  restart)
    while IFS= read -r svc; do
      [[ -n "$svc" ]] && do_restart_one "$svc"
    done < <(resolve_targets "$target")
    ;;
  logs)
    if [[ "$target" == "all" || -z "$target" ]]; then
      echo "请指定服务名，例如：svc logs bot" >&2
      exit 1
    fi
    require_service "$target"
    lines="${3:-50}"
    log_path="$(log_for "$(plist_for "$target")")"
    touch "$log_path"
    tail -n "$lines" -f "$log_path"
    ;;
  *)
    usage >&2
    exit 1
    ;;
esac
