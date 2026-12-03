#!/usr/bin/env bash
# Start SquidWings on Linux or macOS, without activating the venv. Before the web UI or the chat starts,
# scripts/launch.py stops the older SquidWings session on its ports, gets the newest SquidWings and
# skills from GitHub, and builds the Go gateway and the Rust worker; then it runs. On a developer's
# checkout (git config squidwings.dev true, or SQUIDWINGS_DEV=1) nothing is pulled.
#   ./linux.sh                 web UI on http://127.0.0.1:8080 through the Go gateway
#   ./linux.sh --tunnel        the same plus a public link for your phone (Cloudflare); the link also goes to Telegram
#   ./linux.sh --port 9000     any gateway option (./linux.sh -h for the list)
#   ./linux.sh web [options]   the Python server alone, without the gateway (./linux.sh web --help)
#   ./linux.sh chat            terminal chat
#   ./linux.sh addon list      any other main.py command and its options (no update, no build)
# Without Go (and no built gateway) the Python server runs alone. The first run makes .venv and
# installs requirements (scripts/setup.py).
set -euo pipefail

# Everything runs from this function, so bash has read the whole file before an update rewrites it.
main() {
    local self
    self="$(readlink -f "${BASH_SOURCE[0]}")"
    cd "$(dirname "$self")"

    local PY=.venv/bin/python
    if [[ ! -x "$PY" ]]; then
        echo "Belum ada .venv, menyiapkan dulu (sekali saja)..."
        local BASE="" cand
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
    local mode=other
    case "${1:-}" in
        go) shift; mode=gateway ;;
        ""|-*) mode=gateway ;;
        web) mode=web ;;
        chat) mode=chat ;;
    esac

    if [[ $mode != other ]]; then
        local rc=0
        "$PY" scripts/launch.py prepare "$mode" "$@" || rc=$?
        if [[ $rc -eq 3 && -z "${SQUIDWINGS_LAUNCH_UPDATED:-}" ]]; then
            export SQUIDWINGS_LAUNCH_UPDATED=1
            exec "$self" "$@"           # `go` was shifted off: options alone also mean the gateway
        fi
    fi

    # A developer's checkout does not pull from GitHub at start either.
    local noupdate=()
    if "$PY" scripts/launch.py dev; then
        noupdate=(--no-update)
    fi

    if [[ $mode == gateway ]]; then
        local BIN=go/bin/squidwings
        if [[ -x "$BIN" ]]; then
            exec "$BIN" -root "$PWD" ${noupdate[@]+"-no-update"} "$@"
        fi
        set -- web "$@"
    fi
    exec "$PY" main.py ${noupdate[@]+"${noupdate[@]}"} "$@"
}

main "$@"
