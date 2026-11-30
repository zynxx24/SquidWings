#!/usr/bin/env bash
# Start SquidWings on Linux or macOS, without activating the venv. The Go gateway is the default:
# it serves the page itself and passes the rest to Python (docs/GO_MIGRATION.md).
#   ./linux.sh                 web UI on http://127.0.0.1:8080 through the Go gateway
#   ./linux.sh --tunnel        the same plus a public link for your phone (Cloudflare); the link also goes to Telegram
#   ./linux.sh --port 9000     any gateway option (./linux.sh -h for the list)
#   ./linux.sh web [options]   the Python server alone, without the gateway (./linux.sh web --help)
#   ./linux.sh chat            terminal chat
#   ./linux.sh addon list      any other main.py command and its options
# Without Go (and no built gateway) the Python server runs alone. The first run makes .venv and
# installs requirements (scripts/setup.py).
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

# No command, only options (--tunnel, --port 9000), or `go`: the gateway.
gateway=0
if [[ "${1:-}" == "go" ]]; then
    shift
    gateway=1
elif [[ $# -eq 0 || "$1" == -* ]]; then
    gateway=1
fi

if [[ $gateway -eq 1 ]]; then
    BIN=go/bin/squidwings
    if command -v go >/dev/null 2>&1; then
        if [[ ! -x "$BIN" ]] || [[ -n "$(find go -name '*.go' -newer "$BIN" -print -quit)" ]] || [[ go/go.mod -nt "$BIN" ]]; then
            echo "Membangun gateway Go..."
            (cd go && go build -trimpath -o bin/squidwings ./cmd/squidwings)
        fi
    fi
    if [[ -x "$BIN" ]]; then
        exec "$BIN" -root "$PWD" "$@"
    fi
    echo "Go belum terpasang, jadi server Python jalan sendiri tanpa gateway. Pasang Go dari https://go.dev/dl supaya lebih cepat." >&2
    set -- web "$@"
fi
exec "$PY" main.py "$@"
