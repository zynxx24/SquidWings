#!/usr/bin/env bash
# SquidWings through the Go gateway (docs/GO_MIGRATION.md):
#   ./run-go.sh              gateway on http://127.0.0.1:8080, Python behind it on 8090
#   ./run-go.sh --port 9000  any gateway option (go/cmd/squidwings, -h for the list)
# Builds go/bin/squidwings when the Go sources are newer than the binary.
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

if ! command -v go >/dev/null 2>&1; then
    echo "Go belum terpasang. Pasang dari https://go.dev/dl, atau pakai ./run.sh (Python saja)." >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
    echo "Belum ada .venv: jalankan ./run.sh sekali dulu untuk menyiapkannya." >&2
    exit 1
fi
BIN=go/bin/squidwings
if [[ ! -x "$BIN" ]] || [[ -n "$(find go -name '*.go' -newer "$BIN" -print -quit)" ]] || [[ go/go.mod -nt "$BIN" ]]; then
    echo "Membangun gateway Go..."
    (cd go && go build -trimpath -o bin/squidwings ./cmd/squidwings)
fi
exec "$BIN" -root "$PWD" "$@"
