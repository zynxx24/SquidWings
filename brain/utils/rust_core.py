"""The harness in Rust, loaded into this Python process (docs/RUST_MIGRATION.md, fase 11).

``brain/`` moves to Rust one module at a time, and the Python file goes once its module is in Rust (the
owner's decision, 2026-12-03: everything becomes Rust). The ported code lives in ``rust/core`` (crate
``squidwings-core``). Built with its ``python`` feature it is a Python extension, ``squidwings_core``,
which the Python code that is left calls like a Python module: no worker process, no JSON.

    from brain.utils import rust_core
    index = rust_core.core().Index({"id": [("text", 1.0)]})

Rust is therefore required. The library is built like the Rust worker (brain/utils/native_worker.py):
at low priority, in a temporary folder deleted afterwards, so only the 0.5 MB library stays in
``rust/bin/``. The launcher and the web server build it at start; ``core()`` builds it and waits when
it is still missing or older than its sources, and raises ``CoreMissingError`` with what to install when it
cannot be built.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import shutil
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, cast

from brain.utils.logger import get_logger
from brain.utils.native_worker import ROOT, NativeWorker, Spec

logger = get_logger(__name__)

CORE_DIR = ROOT / "rust" / "core"
THINK_DIR = ROOT / "input" / "prompt_must_think"      # for_<task>.txt, read by ThinkPromptManager
PROTOCOL = 29
MODULE = "squidwings_core"
INSTALL_HINT = "pasang Rust dari https://rustup.rs, lalu jalankan ulang SquidWings"


class Index(Protocol):
    """BM25 over weighted fields (rust/core/src/relevance.rs)."""

    def __len__(self) -> int: ...
    def idf(self, term: str) -> float: ...
    def score(self, doc_id: str, query_terms: Iterable[str]) -> float: ...
    def rank(self, query: str, limit: int = 10, min_score: float = 0.0,
             only: Iterable[str] | None = None) -> list[tuple[str, float]]: ...


class TriggerWeights(Protocol):
    """IDF weights of exact trigger phrases (rust/core/src/relevance.rs)."""

    def __contains__(self, doc_id: str) -> bool: ...
    def weight(self, phrase: str) -> float: ...
    def score(self, doc_id: str, text: str) -> float: ...
    def matched(self, doc_id: str, text: str) -> list[str]: ...


Messages = Sequence[Mapping[str, Any]]


class TokenCounter(Protocol):
    """cl100k_base token counts (rust/core/src/input/tokens.rs)."""

    def count(self, text: str, model: str = "") -> int: ...
    def count_messages(self, messages: Messages, model: str = "") -> int: ...
    def count_conversation_tokens(self, system_prompt: str, history: Messages, user_input: str,
                                  model: str = "") -> int: ...


class TokenOptimizer(Protocol):
    """Fit messages into a budget (rust/core/src/input/optimizer.rs)."""

    def optimize(self, messages: list[dict[str, Any]], max_tokens: int, model: str = "",
                 preserve_last_n: int = 4) -> list[dict[str, Any]]: ...
    def estimate_remaining_budget(self, messages: Messages, context_window: int, model: str = "",
                                  output_buffer: int = 512) -> int: ...


class BudgetPlan(Protocol):
    context_window: int
    usable_tokens: int
    input_budget: int
    history_budget: int
    output_budget: int
    base_input_tokens: int
    task_type: str
    ratio_used: float


class InputBudget(Protocol):
    """Input/output split of a window (rust/core/src/input/budget.rs)."""

    def plan(self, context_window: int, task_type: str = "activity", model_max_output: int = 8192,
             base_input_tokens: int = 0, override_output: int | None = None) -> BudgetPlan: ...


class MaxTokenConfig(Protocol):
    """Output limits per model and task (rust/core/src/input/budget.rs)."""

    def load_config(self, config_path: str | Path) -> None: ...
    def get_model_max(self, model_id: str) -> int: ...
    def get_task_default_max(self, task_type: str) -> int: ...
    def get_effective_max(self, model_id: str, task_type: str, override_output: int | None = None) -> int: ...


class MaxTokenCalculator(Protocol):
    config: MaxTokenConfig

    def calculate(self, model_id: str, context_window: int, input_tokens: int, task_type: str = "activity",
                  buffer: int = 512, override: int | None = None) -> int: ...
    def can_fit_request(self, context_window: int, input_tokens: int, min_output: int = 100,
                        buffer: int = 512) -> bool: ...


class ContextRanker(Protocol):
    """History worth keeping (rust/core/src/input/ranker.rs)."""

    def rank(self, context_pieces: Messages, query: str = "", model: str = "") -> list[tuple[int, float, int]]: ...
    def select_top(self, context_pieces: list[dict[str, Any]], token_budget: int, query: str = "",
                   model: str = "") -> list[dict[str, Any]]: ...


class ThinkPromptManager(Protocol):
    """input/prompt_must_think/for_*.txt, reread when edited (rust/core/src/input/think.rs)."""

    def get_think_prompt(self, task_type: str) -> str: ...
    def reload(self) -> None: ...


_MaxTokenConfig = MaxTokenConfig     # Core's method of the same name hides the class inside Core


class Skill(Protocol):
    """One skill guide (rust/core/src/skills/skill.rs), read-only."""

    name: str
    description: str
    triggers: tuple[str, ...]
    body: str
    requires: tuple[str, ...]
    scope: str
    context: tuple[str, ...]
    tasks: tuple[str, ...]
    tools: tuple[str, ...]
    companion: tuple[str, ...]
    pool: str
    wants: tuple[str, ...]
    root: Path | None
    guides: tuple[str, ...]
    origin: str
    upstream_file: Path | None
    adapted: bool
    leads: tuple[str, ...]
    solo: bool

    def missing(self) -> list[str]: ...
    def guide(self, name: str) -> str | None: ...
    def with_scope(self, scope: str) -> Skill: ...


class SkillType(Protocol):
    def __call__(self, *, name: str, description: str, triggers: Sequence[str], body: str,
                 requires: Sequence[str] = ..., scope: str = ..., context: Sequence[str] = ...,
                 tasks: Sequence[str] = ..., tools: Sequence[str] = ..., companion: Sequence[str] = ...,
                 pool: str = ..., wants: Sequence[str] = ..., root: Path | None = ...,
                 guides: Sequence[str] = ..., origin: str = ..., upstream_file: Path | None = ...,
                 adapted: bool = ..., leads: Sequence[str] = ..., solo: bool = ...) -> Skill: ...



class SkillBook(Protocol):
    """Every loaded skill and the choices over them (rust/core/src/skills/book.rs)."""

    def __len__(self) -> int: ...
    def score(self, name: str, text: str) -> float: ...
    def woken(self, user_input: str, task: str = ...) -> list[str]: ...
    def select(self, user_input: str, limit: int = ..., active: Iterable[str] | None = ..., task: str = ...,
               history: Callable[[], list[str]] | None = ...) -> list[Skill]: ...
    def companions(self, text: str, picked: Iterable[str]) -> list[Skill]: ...
    def lead(self, picked: Iterable[str]) -> Skill | None: ...
    def pool_members(self, pool: str, task: str = ...) -> list[Skill]: ...
    def design_partner(self, user_input: str, task: str = ..., active: Iterable[str] | None = ...,
                       history: Callable[[], list[str]] | None = ...) -> Skill | None: ...
    def visible(self, active: Iterable[str] | None = ..., task: str = ...) -> list[Skill]: ...
    def tools_for(self, active: Iterable[str]) -> list[str]: ...
    def index_text(self, active: Iterable[str], task: str, query: str, ranked: Mapping[str, float],
                   limit: int, stored: int) -> str: ...


class SkillBookType(Protocol):
    def __call__(self, skills: Iterable[Skill]) -> SkillBook: ...
    def hits(self, words: Iterable[str], text: str) -> int: ...


class Adapter(Protocol):
    """Our note on top of a GitHub skill (rust/core/src/skills/adapters.rs)."""

    skill: str
    body: str
    upstream: str
    fallback: bool
    path: Path


class Cron(Protocol):
    """A parsed cron expression (rust/core/src/tools/units.rs)."""

    def next_runs(self, expression: Any, start: tuple[int, int, int, int, int], count: Any) -> dict[str, Any]: ...


class Units(Protocol):
    """The pure parts of tools/toolbox/units_time_tools.py in Rust (rust/core/src/tools/units.rs)."""

    def unit_convert(self, value: Any, from_unit: Any, to_unit: Any) -> dict[str, Any]: ...
    def unit_list(self, dimension: Any) -> dict[str, Any]: ...
    def calendar_month(self, year: Any, month: Any) -> dict[str, Any]: ...
    def hijri_date(self, year: int, month: int, day: int) -> dict[str, Any]: ...
    def weton(self, year: int, month: int, day: int) -> dict[str, Any]: ...
    def cron(self, expression: Any) -> Cron: ...


class Db(Protocol):
    """The harness database (rust/core/src/db/): one JSON request in, one JSON answer out."""

    def call(self, root: Path, system_json: str, request_json: str) -> str: ...


class Classifier(Protocol):
    """The rule-based intent classifier (rust/core/src/classifier.rs). A result is (task, confidence,
    [(task, score)], matched_rules)."""

    CONTINUATION_HINT: str

    def classify(self, text: str) -> tuple[str, float, list[tuple[str, float]], list[str]]: ...
    def second_choice(self, task: str, confidence: float, all_scores: list[tuple[str, float]],
                      matched_rules: list[str]) -> tuple[str, float, list[tuple[str, float]], list[str]]: ...
    def keyword_matches(self, text: str) -> list[tuple[str, float]]: ...
    def pattern_matches(self, text: str) -> list[tuple[str, float]]: ...
    def not_a_new_picture(self, text: str) -> bool: ...
    def estimate_difficulty(self, text: str) -> str: ...
    def normalize_input(self, text: str) -> str: ...
    def is_continuation(self, text: str) -> bool: ...


class Time(Protocol):
    """The date tools (rust/core/src/tools/time.rs, on pydt.rs and dateutil.rs). ``now`` is None for the system
    clock, or (UNIX seconds, microseconds, local zone key) to fix it in tests."""

    def date_info(self, value: Any, timezone: Any, now: Any = None) -> dict[str, Any]: ...
    def date_diff(self, start: Any, end: Any, timezone: Any, now: Any = None) -> dict[str, Any]: ...
    def date_add(self, amount: Any, start: Any, unit: Any, holidays: Any, timezone: Any, now: Any = None) -> dict[str, Any]: ...
    def timezone_convert(self, value: Any, from_tz: Any, to_tz: Any, now: Any = None) -> dict[str, Any]: ...
    def unix_time(self, value: Any, timezone: Any, now: Any = None) -> dict[str, Any]: ...
    def age_calc(self, birth_date: Any, on_date: Any, now: Any = None) -> dict[str, Any]: ...
    def countdown(self, target: Any, timezone: Any, now: Any = None) -> dict[str, Any]: ...
    def hijri_date(self, value: Any, now: Any = None) -> dict[str, Any]: ...
    def weton(self, value: Any, now: Any = None) -> dict[str, Any]: ...
    def cron_start(self, start: Any, timezone: Any, now: Any = None) -> tuple[int, int, int, int, int]: ...
    def pregnancy_dates(self, last_period: Any, now: Any = None) -> dict[str, Any]: ...
    def parse_date(self, text_value: Any, timezone: Any, now: Any = None) -> str: ...


class HarnessTiers(Protocol):
    warning: str | None

    def tier_for(self, model_id: str) -> int: ...


ScaffoldRow = tuple[int, str, int | None, int, int, int, int, int, int, int, int]


class MarkdownCore(Protocol):
    """markdown-it-py's commonmark parser with tables and strikethrough, and markdown_compact (rust/core/src/markdown/)."""
    def tokens_json(self, text: str, html: bool) -> str: ...
    def render(self, text: str, html: bool = False, breaks: bool = False) -> str: ...
    def compact(self, text: str) -> tuple[str, str | None]: ...
    def fit(self, text: str, limit: int, query: str = "") -> tuple[str, str | None]: ...


class TelegramMessage(Protocol):
    """What to send: each part one message (HTML unless ``html`` is False); ``cut``: offer the web page."""

    parts: list[str]
    html: bool
    cut: bool


class Telegram(Protocol):
    """brain/agent/telegram_format.py and chat_widgets.as_text, ported (rust/core/src/telegram.rs)."""

    MESSAGE_LIMIT: int
    SUMMARY_ROWS: int
    LONG_TEXT: int

    def compose(self, text: str, style: str = "auto", summarize: bool = False) -> TelegramMessage: ...
    def markdown_to_html(self, text: str) -> str: ...
    def json_to_html(self, data: Any, rows: int = 8) -> tuple[str, bool]: ...
    def body_html(self, text: str) -> str: ...
    def page_html(self, title: str, subtitle: str, text: str) -> str: ...
    def drop_local_links(self, text: str) -> str: ...
    def as_text(self, markdown: str) -> str: ...
    def fit(self, html: str, limit: int = 4000) -> list[str]: ...


class TerminalOutput(Protocol):
    """What a shell printed: the last ``BUFFER_BYTES``, every byte counted, the prompt's marker found."""

    total: int

    def feed(self, data: bytes) -> int | None: ...
    def screen(self) -> bytes: ...
    def since(self, offset: int) -> bytes: ...


class TerminalShell(Protocol):
    """A shell on a pty (ConPTY on Windows); ``read`` waits without holding the GIL."""

    pid: int

    def read(self, limit: int = 65536) -> bytes: ...
    def write(self, data: bytes) -> None: ...
    def resize(self, rows: int, cols: int) -> None: ...
    def alive(self) -> bool: ...
    def close(self) -> None: ...
    def sudo_asking(self) -> bool | None: ...


class Terminal(Protocol):
    """brain/utils/web_terminal.py's shell and text, ported (rust/core/src/terminal.rs), and Telegram Mini App
    data checked (rust/core/src/webapp.rs)."""

    BUFFER_BYTES: int
    RC: str
    RC_PS: str

    def clean(self, raw: bytes) -> str: ...
    def waiting_for_password(self, text: str) -> bool: ...
    def forbidden(self, command: str) -> str: ...
    def verify_webapp(self, init_data: str, bot_token: str, now: int, max_age: int) -> tuple[int | None, str]: ...
    def Output(self) -> TerminalOutput: ...  # noqa: N802
    def Shell(self, argv: list[str], cwd: str, env: list[tuple[str, str]], rows: int = 30,  # noqa: N802
              cols: int = 110) -> TerminalShell: ...


class Repair(Protocol):
    """Tool arguments and JSON as models write them (rust/core/src/repair.rs). Each answer is
    ``(value or None, fixes, problem)``; ``problem`` is empty when the value was read."""

    MAX_DEPTH: int

    def arguments(self, text: str) -> tuple[dict[str, Any] | None, list[str], str]: ...
    def loads(self, text: str) -> tuple[Any, list[str], str]: ...
    def fix(self, text: str, indent: int | None = None) -> tuple[str | None, list[str], str]: ...


class ToolCalls(Protocol):
    """Tool calls written in a reply's text (rust/core/src/toolcall.rs)."""

    def extract(self, text: str, known: Iterable[str] | None = None) -> tuple[list[dict[str, Any]], str]: ...
    def unreadable(self, text: str) -> str | None: ...


class HarnessCore(Protocol):
    """The harness modules (rust/core/src/tiers.rs, design_check.rs, divergence.rs, style_history.rs)."""

    PROVIDER_CONTEXT_CHARS: int
    TOOL_RESULT_CHARS: int
    DEFAULT_TURN_TOKEN_BUDGET: int
    BRIEFING_CHARS: int
    SKILL_CHARS: int
    UNLIMITED_ROUNDS: int

    def Tiers(self, config: str) -> HarnessTiers: ...  # noqa: N802 - a Rust class
    def tier_scaffold(self, tier: int, rounds: int | None = None) -> ScaffoldRow: ...
    def turn_token_budget(self) -> int: ...
    def rounds_override(self) -> int | None: ...
    def protocol_text(self, folder: str, prompt_file: str) -> tuple[str, str | None]: ...
    def env_int(self, raw: str | None, default: int) -> int: ...

    DESIGN_DIRECTION_AGE: float

    def design_findings(self, workspace: str, changed: list[str], now: float | None = None) -> list[str]: ...
    def design_direction(self, workspace: str, now: float | None = None) -> dict[str, Any] | None: ...
    def design_is_ui(self, path: str) -> bool: ...

    STYLE_KEEP: int

    def think_catalog(self, path: str) -> dict[str, dict[str, Any]]: ...
    def think_domains(self, path: str, task_type: str | None, text: str) -> list[str]: ...
    def think_worth_it(self, text: str, domains: list[str]) -> bool: ...
    def think_enabled(self) -> bool: ...
    def think_block(self, path: str, history: str, task_type: str | None, text: str, seed: int | None = None,
                    remember: bool = True) -> str: ...
    def think_temperature(self, domains: list[str], current: float) -> float: ...
    def style_recent(self, path: str, medium: str) -> list[str]: ...
    def style_remember(self, path: str, medium: str, name: str) -> None: ...


class Recovery(Protocol):
    """The error catalog and matcher, and the model error words (rust/core/src/recovery.rs)."""

    ACTIONS: tuple[str, ...]

    def RecoveryCatalog(self, cases_dir: str) -> Any: ...  # noqa: N802 - a Rust class
    def model_error_status(self, attribute: int | None, text: str) -> int: ...
    def model_error_kind(self, text: str, status: int, type_name: str) -> str: ...
    def model_error_explain(self, text: str, type_name: str, status: int, model_id: str, retry: int | None,
                            window: int, known_fix: str | None) -> str: ...
    def model_error_unknown(self, model_id: str) -> str: ...


class ReferenceEntry(Protocol):
    """One reference as it is written in a text (rust/core/src/references.rs)."""

    raw: str
    title: str
    authors: list[str]
    year: str
    doi: str
    url: str
    law: tuple[str, str] | None

    def judge(self, title: str, authors: list[str], years: list[str]) -> tuple[str, list[str]]: ...


class Evidence(Protocol):
    """Texts a turn really read, asked whether a reference comes from them (rust/core/src/references.rs)."""

    def __bool__(self) -> bool: ...
    def has_link(self, link: str) -> bool: ...
    def has_entry(self, entry: ReferenceEntry) -> bool: ...
    def has_cite(self, name: str, year: str) -> bool: ...


CiteRow = tuple[str, str, bool]


class References(Protocol):
    """References in an answer or a paper (rust/core/src/references.rs)."""

    def Evidence(self, docs: list[str]) -> Evidence: ...  # noqa: N802 - a Rust class
    def request_kind(self, text: str) -> str: ...
    def extract(self, text: str) -> tuple[list[str], list[str], list[ReferenceEntry], list[CiteRow], list[CiteRow], bool]: ...
    def paper_findings(self, text: str, kind: str) -> list[str]: ...
    def title_likeness(self, a: str, b: str) -> float: ...
    def tokens(self, text: str) -> list[str]: ...
    def apa(self, title: str, authors: list[str], year: str, *, container: str = ..., volume: str = ...,
            issue: str = ..., pages: str = ..., publisher: str = ..., doi: str = ..., url: str = ...) -> str: ...


RuleSpec = tuple[str, str, list[str], list[tuple[str, str]], str, int]


class Policy(Protocol):
    """Allow / ask / deny rules for tool calls (rust/core/src/policy.rs)."""

    def evaluate(self, tool_name: str, args: dict[str, Any]) -> tuple[str, str, str]: ...
    def __len__(self) -> int: ...


class TaintChat(Protocol):
    """One chat's outside-content taint (rust/core/src/taint.rs)."""

    def mark(self, tool_name: str) -> None: ...
    def new_turn(self, user_text: str, number: int | None = None) -> None: ...
    def wait_for_yes(self, action: str) -> None: ...
    def take_yes(self, action: str) -> bool: ...
    def tainted(self) -> list[str]: ...
    def needs_yes(self, command: str, root: bool, fetches: bool, uploads: bool) -> str: ...


class Guard(Protocol):
    """brain/security/redactor.py and prompt_shield.py in Rust (rust/core/src/redactor.rs, prompt_shield.rs)."""

    MASK: str

    def redact_scrub(self, text: str, mask: str, max_string: int, keep_code: bool = False) -> str: ...
    def redact_contains(self, text: str) -> bool: ...
    def redact_find(self, text: str) -> list[str]: ...
    def redact_obj(self, value: Any, mask: str, max_depth: int, max_items: int, max_string: int,
                   keep_code: bool = False) -> Any: ...
    def sensitive_key(self, key: str) -> bool: ...
    def shield_inspect(self, text: str) -> tuple[float, list[str]]: ...
    def shield_normalise(self, text: str) -> str: ...
    def unicode_version(self) -> tuple[int, int, int]: ...
    UNTRUSTED_TOOLS: frozenset[str]
    TAINT_TURNS: int

    SHELL_TOOLS: tuple[str, ...]

    def TaintChat(self) -> TaintChat: ...  # noqa: N802
    def Policy(self, rules: list[RuleSpec], default: str, strict: bool) -> Policy: ...  # noqa: N802
    def policy_baseline(self) -> list[RuleSpec]: ...
    def policy_check_rule(self, name: str, patterns: list[tuple[str, str]]) -> None: ...
    def taint_label(self, tool_name: str, text: str) -> str: ...


class Pyre(Protocol):
    """Python's re ported to Rust (rust/core/src/pyre.rs); spans are (start, end) in characters, None when a
    group did not take part. Used by the tests that hold the port to the real re."""

    def search(self, pattern: str, flags: int, text: str, pos: int = 0) -> list[tuple[int, int] | None] | None: ...
    def match_(self, pattern: str, flags: int, text: str) -> list[tuple[int, int] | None] | None: ...
    def fullmatch(self, pattern: str, flags: int, text: str) -> list[tuple[int, int] | None] | None: ...
    def finditer(self, pattern: str, flags: int, text: str) -> list[list[tuple[int, int] | None]]: ...
    def findall(self, pattern: str, flags: int, text: str) -> list[list[str]]: ...
    def sub(self, pattern: str, flags: int, repl: str, text: str, count: int) -> str: ...
    def split(self, pattern: str, flags: int, text: str, maxsplit: int) -> list[str | None]: ...
    def groups(self, pattern: str, flags: int) -> int: ...
    def str_lower(self, text: str) -> str: ...
    def str_upper(self, text: str) -> str: ...
    def float_repr(self, value: float) -> str: ...
    def parse_float(self, text: str) -> float: ...


class Security(Protocol):
    """The dangerous-code scanner in Rust (rust/core/src/security.rs); same findings as the redhat
    skill's scan_patterns.py, run on code the harness writes so a generated app is scanned before it ships."""

    SEVERITIES: tuple[str, ...]

    def scan_text(self, text: str, suffix: str, rel: str) -> list[dict[str, Any]]: ...
    def scan_tree(self, root: str, min_sev: str = "low") -> dict[str, Any]: ...
    def assess_command(self, command: str, cwd: str | None, workspace: str | None, home: str,
                       secrets: list[str] | None, process_cwd: str | None) -> tuple[bool, str, bool, bool] | None: ...
    def second_look(self, command: str, cwd: str | None, workspace: str | None, home: str,
                    secrets: list[str], process_cwd: str | None) -> tuple[bool, str, bool]: ...


class Maps(Protocol):
    """What tools/toolbox/geo_maps_tools.py does with map answers, in Rust (rust/core/src/tools/maps.rs)."""

    def kind(self, text: str) -> tuple[str, str] | None: ...
    def kinds(self) -> list[str]: ...
    def overpass_query(self, key: str, lat: float, lon: float, radius_m: int) -> str: ...
    def photon_tags(self, key: str) -> list[str]: ...
    def photon_words(self, key: str, said: str) -> list[str]: ...
    def places(self, answers: list[tuple[str, str]], lat: float | None = None, lon: float | None = None,
               kind: str | None = None, radius_km: float | None = None, limit: int = 15) -> dict[str, Any]: ...
    def travel_mode(self, text: str) -> str: ...
    def route_path(self, mode: str, from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> str: ...
    def route(self, json: str, from_lat: float, from_lon: float, to_lat: float, to_lon: float, mode: str) -> dict[str, Any]: ...
    def route_links(self, from_lat: float, from_lon: float, to_lat: float, to_lon: float, mode: str) -> tuple[str, str]: ...
    def distance_text(self, metres: float) -> str: ...
    def search_url(self, text: str, lat: float | None = None, lon: float | None = None) -> str: ...
    def haversine_km(self, from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> float: ...


class Finance(Protocol):
    """tools/toolbox/finance_id_tools.py in Rust (rust/core/src/tools/finance.rs); arguments as the tools get them."""

    def loan_payment(self, *args: Any) -> dict[str, Any]: ...
    def compound_interest(self, *args: Any) -> dict[str, Any]: ...
    def savings_goal(self, *args: Any) -> dict[str, Any]: ...
    def npv_irr(self, *args: Any) -> dict[str, Any]: ...
    def profit_margin(self, *args: Any) -> dict[str, Any]: ...
    def discount_calc(self, *args: Any) -> dict[str, Any]: ...
    def tax_vat(self, *args: Any) -> dict[str, Any]: ...
    def zakat_calc(self, *args: Any) -> dict[str, Any]: ...
    def inflation_adjust(self, *args: Any) -> dict[str, Any]: ...
    def depreciation(self, *args: Any) -> dict[str, Any]: ...
    def split_bill(self, *args: Any) -> dict[str, Any]: ...
    def salary_net(self, *args: Any) -> dict[str, Any]: ...
    def terbilang(self, *args: Any) -> dict[str, Any]: ...
    def rupiah(self, *args: Any) -> dict[str, Any]: ...
    def phone_id(self, *args: Any) -> dict[str, Any]: ...
    def plat_nomor(self, *args: Any) -> dict[str, Any]: ...
    def bmi_calc(self, *args: Any) -> dict[str, Any]: ...
    def calorie_needs(self, *args: Any) -> dict[str, Any]: ...
    def heart_rate_zones(self, *args: Any) -> dict[str, Any]: ...
    def terbilang_int(self, n: int) -> str: ...
    def format_rupiah_value(self, amount: float, decimals: int = ...) -> str: ...
    def parse_rupiah(self, text: str) -> float: ...


_Skill = Skill  # Core.Skill (the constructor) shadows the name inside Core


class Core(Protocol):
    """What ``squidwings_core`` offers; grows with every ported module."""

    PROTOCOL: int
    TOKEN_BUFFER: int

    def TokenCounter(self) -> TokenCounter: ...  # noqa: N802
    def TokenOptimizer(self, token_counter: Any = None) -> TokenOptimizer: ...  # noqa: N802
    def InputBudget(self) -> InputBudget: ...  # noqa: N802
    def MaxTokenConfig(self, config_path: str | Path | None = None) -> MaxTokenConfig: ...  # noqa: N802
    def MaxTokenCalculator(self, config: _MaxTokenConfig | None = None) -> MaxTokenCalculator: ...  # noqa: N802
    def ContextRanker(self, token_counter: Any = None) -> ContextRanker: ...  # noqa: N802
    def ThinkPromptManager(self, prompts_dir: str | Path, look_every_s: float = 3.0) -> ThinkPromptManager: ...  # noqa: N802
    def apply_cache_control(self, messages: list[dict[str, Any]], model_id: str = "", min_tokens_to_cache: int = 100,
                            max_breakpoints: int = 4) -> list[dict[str, Any]]: ...
    def estimate_cached_tokens(self, messages: Messages) -> int: ...
    def section_headings(self, body: str) -> list[str]: ...
    def section_outline(self, name: str, body: str) -> str: ...
    def section_of(self, body: str, wanted: str) -> str | None: ...
    Skill: SkillType
    def parse_skill(self, path: Path, trading_enabled: bool) -> _Skill | None: ...
    def skill_guides(self, root: Path) -> tuple[str, ...]: ...
    SkillBook: SkillBookType
    classifier: Classifier
    finance: Finance
    guard: Guard
    maps: Maps
    markdown: MarkdownCore
    pyre: Pyre
    recovery: Recovery
    references: References
    harness: HarnessCore
    db: Db
    security: Security
    telegram: Telegram
    terminal: Terminal
    repair: Repair
    toolcall: ToolCalls
    time: Time
    units: Units
    def load_adapters(self, folder: Path) -> dict[str, Adapter]: ...
    def parse_adapter(self, path: Path) -> Adapter: ...
    def adapter_combine(self, adapter: Adapter | None, upstream_body: str, origin: str) -> str: ...
    def skill_has_code(self, root: Path) -> bool: ...
    def skill_install(self, skill: _Skill, workspace: Path, session_id: str) -> Path: ...

    def Index(self, docs: Mapping[str, Sequence[tuple[str | None, float]]]) -> Index: ...  # noqa: N802
    def TriggerWeights(self, triggers: Mapping[str, Sequence[str]]) -> TriggerWeights: ...  # noqa: N802
    def words(self, text: str) -> list[str]: ...
    def has_phrase(self, phrase: str, text: str) -> bool: ...


class CoreMissingError(RuntimeError):
    """The Rust core is not built and cannot be built here."""


def _built_name() -> str:
    """The library cargo writes, by platform."""
    if sys.platform == "win32":
        return "release/squidwings_core.dll"
    if sys.platform == "darwin":
        return "release/libsquidwings_core.dylib"
    return "release/libsquidwings_core.so"


def library_path() -> Path:
    return ROOT / "rust" / "bin" / ("squidwings_core.pyd" if sys.platform == "win32" else "squidwings_core.so")


def _sources() -> Iterator[Path]:
    yield ROOT / "rust" / "Cargo.toml"     # the workspace: release profile, members
    yield ROOT / "rust" / "Cargo.lock"
    yield CORE_DIR / "Cargo.toml"
    yield CORE_DIR / "build.rs"
    yield from (CORE_DIR / "src").rglob("*.rs")


_builder = NativeWorker(Spec(
    label="Rust-core", env="SQUIDWINGS_RUST_CORE", protocol=PROTOCOL, folder=ROOT / "rust",
    binary=library_path(), toolchain="cargo",
    build_args=("build", "--release", "--locked", "--quiet", "-p", "squidwings-core", "--features", "python"),
    sources=_sources, install_hint="https://rustup.rs",
    scratch_env="CARGO_TARGET_DIR", built=_built_name(),
    # PyO3 reads the interpreter it builds for from here: the one running SquidWings.
    build_env=lambda: {"PYO3_PYTHON": sys.executable},
))

_lock = threading.Lock()
_module: Core | None = None


def stale() -> bool:
    return _builder.stale()


def build(wait: bool = True) -> bool:
    """Build the library if it is missing or older than its sources. True when it is ready."""
    return _builder.build(wait=wait)


def last_error() -> str:
    """Why the last build failed: the end of cargo's message, '' after a good build."""
    return _builder.last_error


def warm() -> None:
    """Start a background build at start-up when the library is missing or stale."""
    _builder.build()


def core() -> Core:
    """The loaded ``squidwings_core`` module. Built first, waiting, when missing or stale."""
    global _module
    if _module is not None:
        return _module
    with _lock:
        if _module is not None:
            return _module
        if _builder.stale():
            if shutil.which("cargo") is None:
                raise CoreMissingError(f"Inti Rust SquidWings belum dibangun dan cargo tidak ada: {INSTALL_HINT}.")
            logger.info("[rust-core] membangun inti Rust (sekali, sekitar setengah menit)")
            if not _builder.build(wait=True):
                raise CoreMissingError("Build inti Rust (rust/core) gagal; lihat log di atas, atau jalankan "
                                  "`cd rust && cargo build --release -p squidwings-core --features python`.")
        _module = _load(library_path())
        return _module


def _load(path: Path) -> Core:
    loader = importlib.machinery.ExtensionFileLoader(MODULE, str(path))
    spec = importlib.util.spec_from_file_location(MODULE, path, loader=loader)
    if spec is None:
        raise CoreMissingError(f"{path} tidak bisa dibaca")
    module = importlib.util.module_from_spec(spec)
    try:
        loader.exec_module(module)
    except (ImportError, OSError) as exc:
        raise CoreMissingError(f"{path.name} gagal dimuat: {exc}") from exc
    if getattr(module, "PROTOCOL", None) != PROTOCOL:
        raise CoreMissingError(f"{path.name} protokol {getattr(module, 'PROTOCOL', None)}, perlu {PROTOCOL}: "
                          "hapus file itu supaya dibangun ulang")
    logger.info(f"[rust-core] {path.name} dimuat")
    return cast(Core, module)

