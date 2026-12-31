#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$HOME/nanobot"
unit=nanobot-rag.service
export NANOBOT_RAG_DATA="$HOME/nanobot-data"
py=.venv/bin/python
stopped() {
  if systemctl --user is-active --quiet "$unit"; then
    echo "请先执行 bash deploy/vm.sh stop" >&2
    exit 1
  fi
}
case "${1:-}" in
  install)
    stopped
    python3 -m venv .venv
    "$py" -m pip install --disable-pip-version-check -e '.[rag]'
    mkdir -p "$HOME/.config/systemd/user"
    install -m 600 "deploy/$unit" "$HOME/.config/systemd/user/$unit"
    systemctl --user daemon-reload
    ;;
  admin)
    stopped
    "$py" -m nanobot.rag_api --set-admin
    ;;
  open)
    "$py" -m nanobot.rag_api --init-admin
    bash deploy/vm.sh start
    echo "http://127.0.0.1:8765/  保持窗口打开，输入 exit 结束本次连接。"
    exec bash -i
    ;;
  model)
    stopped
    test "${NANOBOT_RAG_HOST_GUARD:-}" = 1 || { echo "请通过新版 Windows 启动脚本开启模型模式"; exit 1; }
    curl --max-time 5 -fsS http://127.0.0.1:11434/api/tags >/dev/null
    export NANOBOT_RAG_OFFLINE=0
    exec "$py" -m nanobot.rag_api
    ;;
  check-model)
    test "${NANOBOT_RAG_HOST_GUARD:-}" = 1 || { echo "请通过 Windows 启动脚本验收"; exit 1; }
    curl --max-time 5 -fsS http://127.0.0.1:11434/api/tags >/dev/null
    LOGURU_LEVEL=WARNING "$py" -u -m scripts.accept_knowledge --pgvector
    ;;
  start)
    systemctl --user start "$unit"
    for i in {1..30}; do
      if curl -fs --max-time 2 http://127.0.0.1:8765/health; then echo; exit 0; fi
      sleep 1
    done
    journalctl --user -u "$unit" -n 15 --no-pager
    exit 1
    ;;
  stop) systemctl --user stop "$unit" ;;
  health) curl -fsS --max-time 5 http://127.0.0.1:8765/health; echo ;;
  check) "$py" -m scripts.accept_knowledge ;;
  archive)
    stopped
    if [[ "${2:-}" = "--apply" ]]; then
      bash deploy/vm.sh backup
      "$py" -m scripts.archive_rag "$NANOBOT_RAG_DATA" --apply
    else
      "$py" -m scripts.archive_rag "$NANOBOT_RAG_DATA"
    fi
    ;;
  backup)
    stopped
    backup="$HOME/nanobot-backups/$(date -u +%Y%m%dT%H%M%SZ)"
    "$py" -m scripts.vm_data "$NANOBOT_RAG_DATA" "$backup"
    echo "$backup"
    ;;
  restore)
    stopped
    "$py" -m scripts.vm_data "${2:?请指定备份目录}" "$NANOBOT_RAG_DATA"
    ;;
  *) echo "用法: bash deploy/vm.sh install|open|model|admin|start|stop|health|check|check-model|backup|restore" >&2; exit 2 ;;
esac
