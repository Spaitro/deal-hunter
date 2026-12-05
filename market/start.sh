#!/usr/bin/env bash
# Start the catalog comparison site (scrapes first only if there is no data yet).
#
# Robust against the classic failure:
#   OSError: [Errno 98] Address already in use
# If the default port is busy, the next free one is picked automatically.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f out/all_products.json ]; then
  echo "No catalogue found — fetching all stores first (takes ~90s)…"
  python3 main.py
fi

port_open() { (echo > /dev/tcp/127.0.0.1/"$1") >/dev/null 2>&1; }

is_ours() {
  # true when something on $1 answers like our own API
  curl -s -m 3 "http://127.0.0.1:$1/api/sourcing/stores" 2>/dev/null \
    | python3 -c "import sys,json; sys.exit(0 if 'stores' in json.load(sys.stdin) else 1)" 2>/dev/null
}

PORT="${PORT:-8770}"
if port_open "$PORT"; then
  if is_ours "$PORT"; then
    echo "Site is already running → http://127.0.0.1:$PORT  (sourcing: /sourcing)"
    if command -v xdg-open >/dev/null; then xdg-open "http://127.0.0.1:$PORT/sourcing" >/dev/null 2>&1 & fi
    exit 0
  fi
  echo "Port $PORT is busy — looking for a free one…"
  while port_open "$PORT"; do PORT=$((PORT + 1)); done
  echo "Using port $PORT instead."
fi

exec python3 webapp/serve.py --open --port "$PORT" "$@"
