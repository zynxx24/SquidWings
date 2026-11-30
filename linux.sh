#!/usr/bin/env bash
# Start SquidWings on Linux or macOS, without activating the venv:
#   ./linux.sh                 web UI on http://127.0.0.1:8080
#   ./linux.sh --tunnel        web UI plus a public link for your phone (Cloudflare); the link also goes to Telegram
#   ./linux.sh --port 9000     any web option (./linux.sh web --help for the list)
#   ./linux.sh chat            terminal chat
#   ./linux.sh go              the same app through the Go gateway (docs/GO_MIGRATION.md); go -h for its options
#   ./linux.sh addon list      any other main.py command and its options
# The first run makes .venv and installs requirements (scripts/setup.py).
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

PY=.venv/bin/python
if [[ ! -x "$PY" ]]; then
    echo "Belum ada .venv, menyiapkan dulu (sekali saja)..."
    BASE=""
    for cand in python3.14 python3.13 python3.12 python3 python; do
        if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
            BASE="$cand"; break
        fi
    done
    if [[ -z "$BASE" ]]; then
        echo "Butuh Python 3.12 atau lebih baru. Pasang dulu, lalu jalankan ./linux.sh lagi." >&2
        exit 1
    fi
    "$BASE" scripts/setup.py
fi

if [[ "${1:-}" == "go" ]]; then
    shift
    for arg in "$@"; do
        if [[ "$arg" == "--tunnel" || "$arg" == "-tunnel" ]]; then
            echo "Gateway Go belum mendukung --tunnel (access PIN masih di Python). Pakai: ./linux.sh --tunnel" >&2
            exit 2
        fi
    done
    if ! command -v go >/dev/null 2>&1; then
        echo "Go belum terpasang. Pasang dari https://go.dev/dl, atau pakai ./linux.sh (Python saja)." >&2
        exit 1
    fi
    BIN=go/bin/squidwings
    if [[ ! -x "$BIN" ]] || [[ -n "$(find go -name '*.go' -newer "$BIN" -print -quit)" ]] || [[ go/go.mod -nt "$BIN" ]]; then
        echo "Membangun gateway Go..."
        (cd go && go build -trimpath -o bin/squidwings ./cmd/squidwings)
    fi
    exec "$BIN" -root "$PWD" "$@"
fi

# No command, or only options (--tunnel, --port 9000): they are options of the web UI.
if [[ $# -eq 0 || "$1" == -* ]] && [[ "${1:-}" != "-h" && "${1:-}" != "--help" ]]; then
    set -- web "$@"
fi
exec "$PY" main.py "$@"
