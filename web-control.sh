#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOST="${URKO_WEB_HOST:-127.0.0.1}"
PORT="${URKO_WEB_PORT:-8787}"

install_dependencies() {
  npm --prefix "$ROOT/web" install
  npm --prefix "$ROOT/control-server" install
}

build_frontend() {
  npm --prefix "$ROOT/web" run build
}

case "${1:-start}" in
  install)
    install_dependencies
    build_frontend
    ;;
  build)
    build_frontend
    ;;
  test)
    "$ROOT/.venv/bin/python" -m unittest discover -s "$ROOT/tests" -v
    npm --prefix "$ROOT/control-server" test
    npm --prefix "$ROOT/web" test
    ;;
  dev)
    trap 'kill 0 2>/dev/null || true' INT TERM EXIT
    URKO_WEB_HOST="$HOST" URKO_WEB_PORT="$PORT" npm --prefix "$ROOT/control-server" run dev &
    npm --prefix "$ROOT/web" run dev -- --host "$HOST"
    wait
    ;;
  start)
    if [[ ! -d "$ROOT/web/dist" ]]; then
      printf 'Frontend belum dibangun; menjalankan build...\n'
      build_frontend
    fi
    [[ -f "$ROOT/.env" ]] && set -a && source "$ROOT/.env" && set +a
    export NODE_ENV=production URKO_WEB_HOST="$HOST" URKO_WEB_PORT="$PORT"
    exec npm --prefix "$ROOT/control-server" start
    ;;
  *)
    printf 'Usage: %s {install|build|test|dev|start}\n' "$0" >&2
    exit 2
    ;;
esac
