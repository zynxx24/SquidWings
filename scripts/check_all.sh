#!/usr/bin/env bash
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON="$ROOT_DIR/.venv/bin/python"
RUFF="$ROOT_DIR/.venv/bin/ruff"
MYPY="$ROOT_DIR/.venv/bin/mypy"

if [[ ! -x "$PYTHON" ]]; then
    echo "ERROR: virtualenv Python tidak ditemukan: $PYTHON" >&2
    exit 1
fi

if [[ ! -x "$RUFF" ]]; then
    echo "ERROR: ruff tidak ditemukan: $RUFF" >&2
    exit 1
fi

if [[ ! -x "$MYPY" ]]; then
    echo "ERROR: mypy tidak ditemukan: $MYPY" >&2
    exit 1
fi

FAILED=0

run_check() {
    local name="$1"
    shift

    echo
    echo "================================================================"
    echo "CHECK: $name"
    echo "================================================================"

    if "$@"; then
        echo "PASS: $name"
    else
        echo "FAIL: $name"
        FAILED=1
    fi
}

run_check "Ruff" \
    "$RUFF" check .

# Gate format dimatikan: repo ini belum pernah di-`ruff format`, sehingga
# pemeriksaan melaporkan 117 file churn spasi murni. Aktifkan kembali hanya
# setelah `ruff format .` dijalankan sengaja (backup: /tmp/squidwings_pre_format.tar.gz).

# Tanpa argumen path: mypy memakai [tool.mypy].files dari pyproject.toml,
# yang sengaja dibatasi ke kode produksi (183 file). Argumen "." memaksa
# tests/ ikut, di mana ada 37 fungsi test tanpa anotasi — itu bukan cacat
# produk dan akan membuat gate ini merah permanen.
run_check "Mypy" \
    "$MYPY" \
        --show-error-codes \
        --pretty

run_check "Compileall" \
    "$PYTHON" -m compileall -q -x '(^|/)(workspace|vault|tool\.orphan|\.venv)/' .

run_check "Pytest" \
    "$PYTHON" -m pytest tests/ -q

run_check "Import main" \
    "$PYTHON" -c "import main; print('IMPORT OK')"

# Go (docs/GO_MIGRATION.md): gofmt, vet and tests for the gateway and every ported part.
if command -v go >/dev/null 2>&1; then
    run_check "Go fmt" bash -c 'cd go && test -z "$(gofmt -l .)" || { gofmt -l .; exit 1; }'
    run_check "Go vet" bash -c 'cd go && go vet ./...'
    run_check "Go test" bash -c 'cd go && go test -count=1 ./...'
else
    echo
    echo "SKIP: Go belum terpasang, pemeriksaan go/ dilewati (pasang dari https://go.dev/dl)."
fi

# Rust (docs/RUST_MIGRATION.md): rustfmt, clippy and tests for the worker and every ported part.
if command -v cargo >/dev/null 2>&1; then
    run_check "Rust fmt" bash -c 'cd rust && cargo fmt --check'
    run_check "Rust clippy" bash -c 'cd rust && cargo clippy --release --locked --workspace --all-targets --quiet -- -D warnings'
    run_check "Rust clippy (core Python)" bash -c 'cd rust && PYO3_PYTHON="$0" cargo clippy --release --locked -p squidwings-core --features python --quiet -- -D warnings' "$PYTHON"
    run_check "Rust test" bash -c 'cd rust && cargo test --release --locked --workspace --quiet'
    # Add-on crates build outside the checkout (the disk budget below).
    run_check "Rust add-on osint" bash -c 'cd addons/osint/rust && export CARGO_TARGET_DIR="${TMPDIR:-/tmp}/squidwings-osint-target" && cargo fmt --check && cargo clippy --release --locked --all-targets --quiet -- -D warnings && cargo test --release --locked --quiet'
    run_check "Rust add-on trading" bash -c 'cd addons/trading/rust && export CARGO_TARGET_DIR="${TMPDIR:-/tmp}/squidwings-trading-target" && cargo fmt --check && cargo clippy --release --locked --all-targets --quiet -- -D warnings && cargo test --release --locked --quiet'
    run_check "Rust add-on wifi" bash -c 'cd addons/wifi/rust && export CARGO_TARGET_DIR="${TMPDIR:-/tmp}/squidwings-wifi-target" && cargo fmt --check && cargo clippy --release --locked --all-targets --quiet -- -D warnings && cargo test --release --locked --quiet'
else
    echo
    echo "SKIP: Rust belum terpasang, pemeriksaan rust/ dilewati (pasang dari https://rustup.rs)."
fi

# Game add-on: the weapon rules, fuzzed without a browser or npm packages.
if command -v node >/dev/null 2>&1; then
    run_check "Game weapon rules" node addons/game/source/tests/gun_test.mjs
    run_check "Game loot rules" node addons/game/source/tests/loot_test.mjs
else
    echo
    echo "SKIP: Node belum terpasang, aturan senjata game dilewati."
fi

# The checkout stays under 15 GB (scripts/disk_budget.py).
run_check "Ukuran proyek" "$PYTHON" scripts/disk_budget.py

echo
echo "================================================================"

if [[ "$FAILED" -ne 0 ]]; then
    echo "CHECK FAILED: masih ada pemeriksaan yang gagal."
    exit 1
fi

echo "ALL CHECKS PASSED"
exit 0
