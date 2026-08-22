#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

case "${1:-}" in
  --chess)
    shift
    exec .venv/bin/python -u urko_chess.py "$@"
    ;;
  --all)
    shift
    exec .venv/bin/python -u urko_multi.py "$@"
    ;;
  --stop-all)
    shift
    exec .venv/bin/python -u urko_multi.py --stop-all "$@"
    ;;
esac

exec .venv/bin/python urko_farm.py "$@"
