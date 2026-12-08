# SquidWings: notes for Claude Code

SquidWings is an AI agent harness (terminal + web) that runs on Windows, macOS and Linux. It is written in **three languages by job** (owner's decision, 2026-12-01): **Rust** for all heavy logic (`rust/`), **Python 3.12+** for machine learning and the agent, **Go** for the web (`go/` gateway, routes, WebSocket). Heavy parts move from Python to Rust one by one, measured before and after (`docs/RUST_MIGRATION.md`); web routes move to Go (`docs/GO_MIGRATION.md`). Until a part has moved, the Python code is the source of truth. The UI, prompts and docs are in **Indonesian**; keep new user-facing text in Indonesian, code and comments in English.

## How to work (always)

@.claude/rules/plan-first.md

@.claude/rules/quality-bar.md

@.claude/rules/references-first.md

@.claude/rules/video-script-first.md

@.claude/rules/lessons.md

## Agent settings: `.claude/` and `.codex/`

| Path | For | What |
|---|---|---|
| `CLAUDE.md` + `.claude/rules/*.md` | both | The rules. Edit these; they are the one source. |
| `.claude/settings.json` | Claude Code | Shared permissions: the check commands are allowed, reading `.env`, credentials and router keys is denied. Personal overrides go in `.claude/settings.local.json` (git-ignored). |
| `.claude/skills/` | Claude Code | `super-plan`, `quality-gate`, `video-script` |
| `.claude/agents/` | Claude Code | `quality-reviewer`: independent six-aspect review of a diff |
| `.codex/config.toml` | Codex | Reasoning effort and room for `AGENTS.md` |
| `AGENTS.md`, `.codex/skills/` | Codex | **Generated**: run `.venv/bin/python scripts/sync_agent_config.py` after editing the rules or skills. A test fails when they drift. |

The harness has the same rules for the models it runs: `brain/system_prompt/` (plan first, six-aspect bar) and the built-in skills `bar-kualitas`, `video-audio` and `voice-over`.

## Run it

```bash
./linux.sh setup                        # tools check, .venv + requirements (uv when present), builds the Rust core, worker and Go gateway (scripts/setup.py; Windows: windows.bat setup)
./linux.sh check                        # tools and versions (scripts/toolchain.py: Rust >= rust-version in rust/Cargo.toml, C linker, Go, git, build room) and what is built
./linux.sh                              # stop the old session, pull SquidWings + skills, build the Rust core (required: stops with install steps when it cannot), Go and the worker, run the web UI through the gateway (Windows: windows.bat); no Go: Python alone. This checkout is the developer's (git config squidwings.dev true): no pull
./linux.sh --tunnel                     # plus a Cloudflare link for the phone to the gateway (sent to Telegram)
.venv/bin/python main.py tunnel         # keep one phone link across app restarts (systemd: squidwings-tunnel); --tunnel adopts it
./linux.sh web                          # the Python server alone; other commands (chat, addon ...) go to main.py
.venv/bin/python main.py web            # http://127.0.0.1:8080  (Windows: .venv\Scripts\python)
.venv/bin/python main.py chat           # terminal chat
.venv/bin/python -m pytest -q           # offline test suite, ~3 min
bash scripts/check_all.sh               # ruff, mypy, compile, pytest, import, gofmt/vet/test for go/, fmt/clippy/test for rust/
```

Pass `--no-update` to `main.py` while developing, or it fast-forwards from GitHub on start. Do not run long live-model sessions to test a change: the suite is offline on purpose.

## Layout (each folder has its own README.md)

| Folder | What |
|---|---|
| `brain/` | The brain and harness. `agent/` (orchestrator, agent loop, sessions, teams), `harness/` (autopilot, tool and skill selection, tiers, verifier, guards, relevance ranking, model errors), `classifier/`, `memory/`, `model/` (provider client, registry, router), `system_prompt/`, `config/` (settings, paths, add-on switch), `utils/` (cache, platform_compat, workspace, ...), `security/` (sandbox, policy) |
| `input/` | What reaches the model: `context/context_assembler.py` (glue, moves with brain/memory) and the data files (think prompts, design styles, lenses); token counting, budgets, ranking and caching are Rust (`rust/core/src/input/`) |
| `skills/` | `builtin/` own skills, `sources.json` GitHub skills (cloned to `.sources/`, never edited), `adapters/` our adjustments |
| `tools/` | Every AI tool, one folder per segment; `toolbox/` holds the hidden on-demand tools |
| `web/` | FastAPI server and chat page |
| `addons/` | Optional, **off by default**: `trading/`, `studio/` (`python main.py addon install <name>`) |
| `go/` | The web in Go: `cmd/squidwings` gateway, `internal/` packages; `./linux.sh` runs it (the default), `go test ./...` tests it |
| `rust/` | Heavy logic in Rust: `squidwings worker` (Office documents, PDF pages, file search, web pages), started by `brain/utils/rust_worker.py`; `core/` is `brain/` ported module by module (fase 11), loaded in-process by `brain/utils/rust_core.py`; `cargo test --workspace` tests it |
| `site/` | Public website (squidwings.pages.dev): static HTML in `public/` (Indonesian `/`, English `/en/`), SEO files, `_headers` for Cloudflare Pages (deploy and the old Vercel redirect: `site/README.md`); content follows README.md, `tests/test_site.py` keeps it consistent |
| `data/` | Runtime output (logs, audit chain, reports), git-ignored |

## Rules that keep it working

- **Model modes.** A model the user picks (`model_locked=True`) is used as it is; when it fails, `brain/harness/model_errors.py` explains why and the turn ends. Never add a fallback, advisor or recovery model for a locked pick. **Auto** goes through `brain/harness/autopilot.py` (`ROUTING_QUALITY=smart`): cheapest reliable model for the tier, one tier up after a bad turn.
- **Limits on cost, not capability** (2026-11-28, replaces "no limits"). History may fill the provider's window (1M tokens, `DEFAULT_CONTEXT_WINDOW` for unreported models). One tool result is clipped to 120k characters (head and tail; the model re-reads a range), a turn has a token budget (`AGENT_TURN_TOKEN_BUDGET`, default 3M; `off` lifts it), and guides over 12k characters arrive as an outline (`load_skill(name, section=...)`). Do not cap what the agent can do.
- **Scale.** Skills and tools will keep growing. Rank with the Rust core's `Index` and `TriggerWeights` (`rust/core/src/relevance.rs`, IDF-weighted triggers, BM25) so the most relevant come first; hidden toolbox tools stay on demand (`find_tools`).
- **Caches** go through `brain/utils/cache.py` (named, bounded, TTL, `clear_session` on chat delete, stats at `/api/cache`). Anything built from files uses `FileWatch` so edits apply without a restart. No new unbounded module-level dicts.
- **Per-chat isolation.** State, caches and installed kits are keyed by the session (`get_active_session()`); a chat never sees another chat's data.
- **Security is not optional.** Shell commands go through `brain/security/command_risk.py` (parsed, not regex: recursive deletes outside the work folder, piping fetched text into a shell, key material, root shells are refused; `sudo <one command>` is allowed). `terminal_run` is guarded like `execute_command`; the guard fails closed. Remote web access needs the access PIN (`brain/security/access_gate.py`) unless the owner sets `REMOTE_PIN=off`; on this machine the owner chose `REMOTE_PIN=off` (2026-12-01), so keep it and do not re-suggest a PIN. Outside content taints the chat (`brain/security/taint.py`): sudo, fetched installers and `git push` then wait for the user's yes.
- **Stay in sync.** The checkout fast-forwards to GitHub by itself (`AUTO_UPDATE`, default `apply`; `notify` only reports) and installs changed packages held to `requirements.lock`. GitHub skills follow upstream daily too, each source pinned to the commit in use in `skills/sources.json`, every move logged (`python main.py skills history`); `SKILL_SOURCES_AUTO_APPROVE=0` holds them for `skills approve`.
- **Runtime data lives outside the checkout** (`brain/config/paths.py` `MOVABLE` → `~/.local/share/squidwings`, links left behind). New runtime folders join `MOVABLE` and `.gitignore`.
- **Uploads and shared files are one path everywhere.** Web, terminal (`/upload`) and Telegram go through `brain/utils/intake.py` (ZIPs checked and scanned by `brain/security/file_scan.py`, skills installed by `skills/installer.py` into the user data folder). HTML the agent shares opens as a sandboxed app (`brain/utils/app_links.py`, `/a/<token>/`). Telegram's default chat is the harness flow, made once by `ensure_telegram_harness()`; the owner's on/off on the Tim agent page is final.
- **The harness moves to Rust, one module at a time** (owner, 2026-12-03; `docs/RUST_MIGRATION.md` fase 11). Everything becomes Rust and Rust is required. A ported `brain/` module lives in `rust/core/src/`; its Python answers are recorded to `tests/eval_data/<module>_golden.json` and checked exactly in `tests/test_rust_core.py` (floats with `==`; Python's `sum()` is compensated, see `pysum.rs`), callers use `rust_core.core()`, and the Python file is deleted. Delete Python files nothing uses. Port bottom-up by the layer table there. The checkout must stay under 15 GB (`scripts/disk_budget.py` in `check_all.sh`): builds run in temporary folders, pick lean crates.
- **Heavy work goes to the Rust worker** (`brain/utils/rust_worker.py` on `brain/utils/native_worker.py`, `rust/`): Office documents, file search, web page extraction, and PDF text from bytes to Markdown blocks (`rust/src/pdfread`: pdfminer, pdfplumber and extract.py's page logic ported to the character; a page it cannot match exactly comes back null and pdfminer reads it). Machine learning (OCR, whisper, trading models) stays in Python. Measure first; move a part only when the native code wins, keep a test that compares its answer with the Python code, and keep the Python path for machines without the toolchain. The worker is a child process over stdin/stdout, so the app stays one run.
- **Every render goes through `brain/utils/render_hub.py`**: threads and Chrome workers sized to the machine, low priority, the tested GPU encoder with a CPU fallback, and one heavy render at a time (`render_slot` / `slot_sync`). New render or encode code asks the hub instead of hard-coding libx264 or worker counts. The Studio engine (`squidwings studio`, `rust/src/studio`, with `sqengine.c` as the fallback; keep the two and `render.js` giving the same pixels, `tests/test_studio_rust_engine.py`) draws frames; the hub decides how the machine is used.
- **Cross-platform.** POSIX-only calls (`termios`, `pty`, `os.killpg`, `preexec_fn`, `os.nice`) go through `brain/utils/platform_compat.py`. Runtime files go through `brain/config/paths.py`, never the repo root.
- **GitHub skills stay original.** Adjust one with `skills/adapters/<name>.md`, not by editing `skills/.sources/`.
- **Add-ons** register their tools, skills and pages only when switched on (`brain/config/edition.py`). New optional features become an `addons/<name>/` with an `addon.json`.
- **Tests** must stay offline (`tests/conftest.py` blocks the network and points data at temp folders). Add a test for new logic.
- **Never commit** `.env`, `data/`, `workspace/`, `vault/`, chat stores, or anything in `.gitignore`.
- **Web turns** run as tasks independent of the WebSocket (`web/live_turns.py`): a dropped page never cancels an answer; only `{"type": "stop"}` does.
- **Changelog:** note every user-visible change in `docs/CHANGELOG.md`.
- Writing: no em dashes in user-facing text; plain words over marketing tone.
