#!/usr/bin/env bash
# =============================================================================
# lei-signal-lab 看板进程管理（替代手动 restart / 手动 uvicorn）
#
# 设计原则：所有启停都由 macOS launchd 统一管理，本脚本只是 launchctl 的
#           薄封装。绝不直接 exec uvicorn/vite（会和 launchd 抢 8000/5173 端口）。
#
# 用法：  bash scripts/biao-ctl.sh [命令]
#   缺省（直接打 biao）= restart（★改完代码后用这一条★）
#   status            查看三个 agent 是否已加载 + 探测 8000/5173 端口
#   verify            从两个日常入口核对一页看全和持仓公告
#   restart           干净重启 后端+前端（等同直接打 biao）
#   restart-backend   只重启后端
#   restart-frontend  只重启前端
#   start             启用看板前后端，已经运行则复用
#   stop              暂停看板前后端，定时取数和其他窗口继续运行
#   install          一键安装/重装自启（首次或 plist 改过之后跑一次）
#
# 注意：必须在你本人的「终端.app」里跑（需要 GUI 登录会话）。
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
AGENTS="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"

B=com.lei.backend
F=com.lei.frontend

verify_pages() {
  exec python3 "$SCRIPT_DIR/../web/scripts/verify_daily_pages.py"
}

check_port_owner() {
  local port="$1" label="$2" owners managed pid
  command -v lsof >/dev/null || { echo "无法核对 $port 的使用者。" >&2; return 1; }
  owners="$(lsof -nP -t -iTCP:"$port" -sTCP:LISTEN || [[ $? = 1 ]])" || return 1
  [[ -n "$owners" ]] || return 0
  managed="$(launchctl print "$DOMAIN/$label" 2>/dev/null | awk '$1 == "pid" && $2 == "=" {print $3; exit}' || true)"
  for pid in $owners; do
    if [[ "$pid" != "$managed" ]]; then
      echo "端口 $port 正由其他进程使用，已保留该进程；请核对所在窗口。" >&2
      return 1
    fi
  done
}

check_dashboard_ports() {
  check_port_owner 8000 "$B"
  check_port_owner 5173 "$F"
}

start_service() {
  local label="$1" action="$2" service="$DOMAIN/$1"
  if launchctl print "$service" >/dev/null 2>&1; then
    if [[ "$action" == restart ]]; then
      launchctl kickstart -k "$service"
    else
      launchctl kickstart "$service"
    fi
  else
    [[ -f "$AGENTS/$label.plist" ]] || { echo "$label 尚未安装，请先运行 biao install。" >&2; return 1; }
    launchctl enable "$service"
    launchctl bootstrap "$DOMAIN" "$AGENTS/$label.plist" || launchctl print "$service" >/dev/null
    launchctl kickstart "$service"
  fi
}

list_other_instances() {
  local pid cwd port
  echo "本项目在其他端口运行的服务（只查看）："
  for pid in $(pgrep -f 'lei_signal\.api\.app|vite|npm run dev' || true); do
    cwd="$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' || true)"
    case "$cwd/" in "$PROJECT_ROOT/"*) ;; *) continue ;; esac
    for port in $(lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN -Fn 2>/dev/null |
        sed -n 's/^n.*:\([0-9][0-9]*\)$/\1/p' | sort -u); do
      case "$port" in 8000|5173) ;; *) printf '  %s（进程 %s）\n' "$port" "$pid" ;; esac
    done
  done
}

usage() {
  echo "biao [restart|start|stop|status|verify|restart-backend|restart-frontend|logs|strays|install|install-command]，默认重启日常看板。"
}

if (( $# > 1 )); then
  usage >&2
  exit 2
fi
if [[ "${API_PORT:-8000}" != 8000 || "${WEB_PORT:-5173}" != 5173 ||
      "$(realpath "${BIAO_ROOT:-$PROJECT_ROOT}" 2>/dev/null || true)" != "$PROJECT_ROOT" ]]; then
  echo "biao 管理日常看板的 8000 和 5173；自定义目录或端口请从对应调试窗口管理。" >&2
  exit 2
fi

case "${1:-restart}" in
  status|ps)
    echo "=== launchd agents（loaded 才说明在管）==="
    launchctl list 2>/dev/null | grep -E "com\.lei\.(backend|frontend|ashare|sector|signal)" || echo "  (无 com.lei.* 被 load —— 需先跑 install)"
    echo
    echo "=== 端口探测（HTTP 200 = 活着）==="
    for p in 8000 5173; do
      code=$(curl -s -m4 -o /dev/null -w "%{http_code}" "http://127.0.0.1:$p/" 2>/dev/null) || code=000
      echo "  :$p -> HTTP $code"
    done
    ;;
  restart-backend)
    check_port_owner 8000 "$B"
    start_service "$B" restart
    verify_pages
    ;;
  restart-frontend)
    check_port_owner 5173 "$F"
    start_service "$F" restart
    verify_pages
    ;;
  restart)
    check_dashboard_ports
    start_service "$B" restart
    start_service "$F" restart
    verify_pages
    ;;
  verify)
    verify_pages
    ;;
  start)
    check_dashboard_ports
    start_service "$B" start
    start_service "$F" start
    ;;
  stop)
    for n in "$B" "$F"; do
      if launchctl print "$DOMAIN/$n" >/dev/null 2>&1; then
        launchctl bootout "$DOMAIN/$n"
        echo "  ✓ 停用 $n"
      else
        echo "  - $n 原本就未运行"
      fi
    done
    ;;
  install)
    bash "$SCRIPT_DIR/install_app_autostart.sh"
    ;;
  install-command)
    python3 "$SCRIPT_DIR/launchd/install_biao_command.py"
    ;;
  check-ports) check_dashboard_ports ;;
  log|logs)
    files=()
    for name in backend frontend; do
      for stream in out err; do
        path="$PROJECT_ROOT/logs/$name.$stream.log"
        [[ ! -f "$path" ]] || files+=("$path")
      done
    done
    [[ ${#files[@]} -gt 0 ]] || { echo "暂无看板日志。" >&2; exit 1; }
    exec tail -n 50 -F "${files[@]}"
    ;;
  strays) list_other_instances ;;
  help|-h|--help) usage ;;
  *)
    usage >&2
    exit 2
    ;;
esac
