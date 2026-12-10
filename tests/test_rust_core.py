"""The Rust core (rust/core, loaded in-process) answers exactly as the Python code it replaced.

The Python file of a ported module is deleted, so its answers were recorded before that
(tests/eval_data/<module>_golden.json) and are compared here with ==, floats included.
The library is built once if it is missing or stale.
"""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any

import pytest

from brain.utils import rust_core

GOLDEN = Path(__file__).parent / "eval_data"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def core() -> Any:
    module = rust_core.core()
    assert module.PROTOCOL == rust_core.PROTOCOL
    return module


def _pairs(rows: list[list[Any]]) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in rows]


def test_relevance_index_matches_python(core: Any) -> None:
    golden = json.loads((GOLDEN / "relevance_golden.json").read_text(encoding="utf-8"))
    for case in golden["index"]:
        index = core.Index({doc_id: [tuple(f) for f in fields] for doc_id, fields in case["docs"].items()})
        assert len(index) == case["len"]
        for term, idf in case["idf"].items():
            assert index.idf(term) == idf
        for q in case["queries"]:
            query = q["query"]
            assert index.rank(query, 10, 0.0) == _pairs(q["top"]), query
            assert index.rank(query, -1, 0.0) == _pairs(q["neg"])
            assert index.rank(query, 3, 0.5) == _pairs(q["min"])
            only, expected = q["only"]
            assert index.rank(query, 50, -1.0, only=only) == _pairs(expected)
            for doc_id, score in q["scores"].items():
                assert index.score(doc_id, core.words(query)) == score


def test_relevance_triggers_match_python(core: Any) -> None:
    golden = json.loads((GOLDEN / "relevance_golden.json").read_text(encoding="utf-8"))
    for case in golden["triggers"]:
        weights = core.TriggerWeights(case["triggers"])
        for phrase, weight in case["weights"].items():
            assert weights.weight(phrase) == weight
        for row in case["texts"]:
            for doc_id, score in row["score"].items():
                assert weights.score(doc_id, row["text"]) == score, (doc_id, row["text"])
            for doc_id, matched in row["matched"].items():
                assert weights.matched(doc_id, row["text"]) == matched


def test_relevance_edges(core: Any) -> None:
    index = core.Index({"a": [("GSAP animasikan", 2.0), (None, 1.0)], "b": [("desain", 1)]})
    assert [d for d, _ in index.rank("animasi")] == ["a"]           # prefix match, None text is empty
    assert index.rank("gsap \ud800") == index.rank("gsap")             # a lone surrogate is not an error
    assert index.rank("gsap", only=iter(["b"])) == []
    weights = core.TriggerWeights({"web": ["landing page", "page", ""], "kosong": []})
    assert "kosong" in weights and "lain" not in weights
    assert weights.score("web", "Landing Page dan page") == weights.weight("landing page") + weights.weight("page")
    assert core.has_phrase("Landing Page", "a landing page.") and not core.has_phrase("page", "pages")
    assert core.words("Buat GSAP-3 a b9") == ["buat", "gsap", "b9"]
    with pytest.raises(TypeError):
        core.Index({1: [("x", 1.0)]})


# ── input/ ──────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def input_golden() -> dict[str, Any]:
    with gzip.open(GOLDEN / "input_golden.json.gz", "rt", encoding="utf-8") as handle:
        return dict(json.load(handle))


def test_token_counts_match_python(core: Any, input_golden: dict[str, Any]) -> None:
    counter = core.TokenCounter()
    for model, counts in input_golden["counts"].items():
        assert [counter.count(t, model) for t in input_golden["texts"]] == counts, model
    for case in input_golden["cases"]:
        for model, count in case["count"].items():
            assert counter.count_messages(case["messages"], model) == count
        assert counter.count_conversation_tokens("aturan sistem", case["messages"], "pertanyaan baru", "claude") == case["conversation"]


def test_remembered_counts_follow_the_model(core: Any) -> None:
    """Counts are remembered by the str's own hash; an estimate still follows each call's model."""
    counter = core.TokenCounter()

    class Text(str):
        def __hash__(self) -> int:
            return 1

    special = "say <|endoftext|> please."  # 25 characters, estimated
    assert [counter.count(special, m) for m in ("claude-x", "gpt", "claude-x")] == [7, 6, 7]
    assert counter.count(Text("hello world")) == counter.count("hello world") == 2
    assert counter.count(Text("other words here")) == counter.count("other words here")
    assert counter.count(None) == 0 and counter.count("") == 0
    with pytest.raises(TypeError):
        counter.count(5)
    history = [{"role": "user", "content": special}, {"role": "assistant", "content": [{"type": "image_url"}]}]
    assert counter.count_messages(history, "claude") == 4 + 7 + 4 + 85 + 2
    assert counter.count_conversation_tokens(None, history, "", "claude") == 4 + 7 + 4 + 85 + 2


def test_optimizer_matches_python(core: Any, input_golden: dict[str, Any]) -> None:
    optimizer = core.TokenOptimizer()
    for case in input_golden["cases"]:
        messages = case["messages"]
        assert optimizer.estimate_remaining_budget(messages, 20000, "") == case["remaining"]
        for budget, keep, same, expected in case["optimize"]:
            out = optimizer.optimize(messages, budget, "", keep)
            assert (out is messages) == same
            assert out == expected, (budget, keep)


def test_ranker_matches_python(core: Any, input_golden: dict[str, Any]) -> None:
    ranker = core.ContextRanker()
    for case in input_golden["cases"]:
        messages = case["messages"]
        for budget, query, indices in case["select"]:
            chosen = ranker.select_top(messages, budget, query, "")
            assert [next(i for i, m in enumerate(messages) if m is c) for c in chosen] == indices
        for query, ranked in case["rank"]:
            assert [list(r) for r in ranker.rank(messages, query, "")] == ranked


def test_prompt_cache_matches_python(core: Any, input_golden: dict[str, Any]) -> None:
    for case in input_golden["cases"]:
        before = json.dumps(case["messages"])
        for model, min_tokens, most, expected, estimate in case["cache"]:
            if expected == "error":       # the Python code failed on a None content; Rust leaves it alone
                continue
            out = core.apply_cache_control(case["messages"], model, min_tokens, most)
            assert out == expected and core.estimate_cached_tokens(out) == estimate
        assert json.dumps(case["messages"]) == before     # the input is never changed


def test_budget_and_limits_match_python(core: Any, input_golden: dict[str, Any]) -> None:
    budget = core.InputBudget()
    for cw, task, model_max, base, override, expected in input_golden["plans"]:
        plan = budget.plan(cw, task, model_max, base, override)
        assert [plan.usable_tokens, plan.input_budget, plan.history_budget, plan.output_budget, plan.ratio_used] == expected
    config = core.MaxTokenConfig(GOLDEN.parents[1] / "brain" / "config" / "models_config.yaml")
    calc = core.MaxTokenCalculator(config)
    for model, task, cw, inp, buf, override, result, effective, fits in input_golden["limits"]:
        assert calc.calculate(model, cw, inp, task, buf, override) == result
        assert config.get_effective_max(model, task, override) == effective
        assert calc.can_fit_request(cw, inp, 100, buf) == fits
    assert {t: config.get_task_default_max(t) for t in input_golden["task_defaults"]} == input_golden["task_defaults"]


def test_think_prompts(core: Any, tmp_path: Path) -> None:
    (tmp_path / "for_code.txt").write_text("  pikir dulu\n", encoding="utf-8")
    prompts = core.ThinkPromptManager(tmp_path)
    assert prompts.get_think_prompt("code") == "pikir dulu" and prompts.get_think_prompt("math") == ""


# ── skills/ ─────────────────────────────────────────────────────────────────────


def test_sections_match_python(core: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    with gzip.open(GOLDEN / "sections_golden.json.gz", "rt", encoding="utf-8") as handle:
        cases = json.load(handle)["cases"]
    for row in cases:
        body = row["body"]
        assert core.section_headings(body) == row["headings"]
        for wanted, part in row["section"].items():
            assert core.section_of(body, wanted) == part
        for limit, outline in row["outline"].items():
            monkeypatch.setenv("SKILL_SECTION_CHARS", limit)
            assert core.section_outline("n", body) == outline


def test_skill_parse_matches_python(core: Any, tmp_path: Path) -> None:
    with gzip.open(GOLDEN / "skill_parse_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    for i, row in enumerate(golden["rows"]):
        path = tmp_path / str(i) / row["name"]
        path.parent.mkdir()
        path.write_bytes(row["text"].encode("utf-8"))
        skill = core.parse_skill(path, row["trading"])
        if row["skill"] is None:
            assert skill is None, row["text"][:80]
            continue
        got = {key: list(value) if isinstance(value, tuple) else value
               for key in row["skill"] for value in [getattr(skill, key)]}
        assert got == row["skill"], row["text"][:80]
        assert skill.root == (path.parent if row["name"] == "SKILL.md" else None)
    folder = GOLDEN / "skill_files" / "folder"
    assert list(core.skill_guides(folder)) == golden["folder_guides"]
    skill = core.parse_skill(folder / "SKILL.md", False)
    assert skill.guide("refs/a.md") == "a" and skill.guide("../crlf.md") is None
    assert skill.missing() == ["not-a-program-xyz"]
    assert skill.with_scope("always").scope == "always" and skill.scope == "core"
    with pytest.raises(OSError):
        core.parse_skill(tmp_path / "nope.md", False)


def test_skill_choices_match_python(core: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with gzip.open(GOLDEN / "skill_select_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    book = core.SkillBook([core.Skill(body="", **fields) for fields in golden["skills"]])
    history = golden["history"]

    def names(skills: list[Any]) -> list[str]:
        return [s.name for s in skills]

    for row in golden["rows"]:
        q, task, active = row["q"], row["task"], row["active"]
        assert book.woken(q, task) == row["woken"], q
        for limit, picked in row["select"].items():
            assert names(book.select(q, int(limit), active, task, lambda: history)) == picked, (q, limit)
        assert names(book.companions(q, active)) == row["companions"]
        partner = book.design_partner(q, task, active, lambda: history)
        assert (partner.name if partner else None) == row["partner"], q
        assert names(book.visible(active, task)) == row["visible"]
        assert book.tools_for(active) == row["tools"]
        assert names(book.pool_members("design", task)) == row["pool"]
        for limit, text in row["index"].items():
            assert book.index_text(active, task, q, row["ranked"], max(3, int(limit)) if int(limit) else 0,
                                   golden["stored"]) == text, (q, limit)
    for row in golden["adapters"]:
        path = tmp_path / row["name"]
        path.write_bytes(row["text"].encode("utf-8"))
        adapter = core.parse_adapter(path)
        assert {k: getattr(adapter, k) for k in row["adapter"]} == row["adapter"], row["name"]
        assert core.adapter_combine(adapter, "UPSTREAM BODY", "o/r") == row["combine"]
        path.unlink()
    assert core.adapter_combine(None, "UP", "o/r") == golden["combine_none"]


def test_skill_install_and_code(core: Any, tmp_path: Path) -> None:
    root = tmp_path / "kit"
    (root / "node_modules" / "x").mkdir(parents=True)
    (root / "node_modules" / "x" / "a.js").write_text("")
    assert not core.skill_has_code(root)
    (root / "run.sh").write_text("echo")
    (root / ".git").mkdir()
    skill = core.Skill(name="kit", description="", triggers=(), body="", root=root)
    target = core.skill_install(skill, tmp_path / "ws", "sesi/../1")
    assert target == tmp_path / "ws" / ".skills" / "sesi_.._1" / "kit"
    assert (target / "run.sh").exists() and not (target / ".git").exists()
    with pytest.raises(ValueError):
        core.skill_install(core.Skill(name="x", description="", triggers=(), body=""), tmp_path, "s")


# ── tools/ ──────────────────────────────────────────────────────────────────────


def test_finance_tools_match_python() -> None:
    from tools.toolbox import catalog
    from tools.toolbox import finance_id_tools as finance

    with gzip.open(GOLDEN / "finance_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    for row in golden["rows"]:
        out = catalog.CATALOG[row["tool"]].func(**row["args"])
        assert json.dumps(out, allow_nan=True) == row["out"], (row["tool"], row["args"])
    assert json.dumps(catalog.CATALOG["plat_nomor"].func(plate=b"AB")) == golden["extra"]["plat_bytes"]
    for text, number in golden["parse"].items():
        if isinstance(number, str):
            with pytest.raises(ValueError, match=number.removeprefix("error: ").replace("(", r"\(").replace(")", r"\)")):
                finance.parse_rupiah(text)
        else:
            assert finance.parse_rupiah(text) == number
    for key, text in golden["format"].items():
        value, decimals = key.split("|")
        assert finance.format_rupiah_value(float(value), int(decimals)) == text
    for n, words in golden["words"].items():
        assert finance.terbilang_int(int(n)) == words


def test_unit_and_calendar_tools_match_python() -> None:
    """Python's answers (tools/toolbox/units_time_tools.py before the port) for unit_convert, unit_list,
    calendar_month, hijri_date and weton: 10,499 calls, odd units and values included."""
    from tools.toolbox import catalog

    with gzip.open(GOLDEN / "units_golden.json.gz", "rt", encoding="utf-8") as handle:
        rows = json.load(handle)["rows"]
    for row in rows:
        out = catalog.CATALOG[row["tool"]].func(**row["args"])
        assert json.dumps(out, allow_nan=True) == row["out"], (row["tool"], row["args"])


def test_unit_tools_raise_what_python_raised(core: Any) -> None:
    units = core.units
    with pytest.raises(TypeError, match="not 'list'"):
        units.unit_convert([1], "km", "m")
    with pytest.raises(ValueError, match="unknown unit 'zz'"):
        units.unit_convert([1], "zz", "m")  # the units are checked before the value is read
    with pytest.raises(ValueError, match="month 1..12"):
        units.calendar_month(None, 13)
    with pytest.raises(TypeError):
        units.calendar_month(None, 2)
    assert units.unit_list("massa") == {"units": {"massa": []}}


def test_cron_matches_python() -> None:
    """Python's cron_next answers (before the port): 5,108 calls, bad fields, overflow near year 9999."""
    from tools.toolbox import catalog

    with gzip.open(GOLDEN / "cron_golden.json.gz", "rt", encoding="utf-8") as handle:
        rows = json.load(handle)["rows"]
    for row in rows:
        out = catalog.CATALOG["cron_next"].func(**row["args"])
        assert json.dumps(out, allow_nan=True) == row["out"], row["args"]


def test_policy_engine_matches_python() -> None:
    """policy_engine.py's verdicts before the port: the built-in rules over 21,567 shell commands and 3,000 calls
    with odd arguments (None, numbers, lists), custom rule sets in strict and default modes, bad patterns."""
    from brain.security.policy_engine import Decision, PolicyEngine, PolicyError, Rule

    with gzip.open(GOLDEN / "policy_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)

    def verdict(engine: PolicyEngine, tool: str, args: dict[str, Any]) -> list[str]:
        result = engine.evaluate(tool, args)
        return [result.decision.value, result.rule, result.reason]

    engine = PolicyEngine()
    assert [[r.name, r.action.value, list(r.tools), dict(r.arg_patterns), r.reason, r.priority]
            for r in engine.rules] == golden["baseline"]
    for tool, args, want in golden["rows"]:
        assert verdict(engine, tool, args) == want, (tool, args)
    for case in golden["custom"]:
        rules = [Rule(name=n, action=a, tools=tuple(t), arg_patterns=p, reason=r, priority=pr)
                 for n, a, t, p, r, pr in case["rules"]]
        custom = PolicyEngine(rules=rules, default=Decision(case["default"]), strict=case["strict"])
        for tool, args, want in case["rows"]:
            assert verdict(custom, tool, args) == want, (case["rules"], tool, args)
    for name, pattern, want in golden["bad"]:
        with pytest.raises(PolicyError) as caught:
            Rule(name=name, action="deny", arg_patterns={"command": pattern})
        assert str(caught.value) == want


def test_tiers_match_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """tiers.py's answers before the port: 20,029 model ids under the default patterns and four custom sets
    (from models_config.yaml), AGENT_TURN_TOKEN_BUDGET and AGENT_MAX_ROUNDS for 3,048 values (Unicode digits,
    underscores, spaces; "²" fails as int() does), and the scaffold of each tier."""
    from brain.harness import tiers

    with gzip.open(GOLDEN / "tiers_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    harness = rust_core.core().harness
    for case in golden["patterns"]:
        config = tmp_path / "models_config.yaml"
        # The golden ran each custom set on its own (no defaults merged in), so a missing list is empty here.
        tiers_block = {"frontier": [], "lite": [], **case["patterns"]} if case["patterns"] else {}
        config.write_text("harness:\n  tiers:\n" + "".join(f"    {json.dumps(k)}: {json.dumps(v)}\n"
                                                         for k, v in tiers_block.items()) if tiers_block else "{}\n",
                          encoding="utf-8")
        found = harness.Tiers(str(config))
        assert found.warning is None
        assert [found.tier_for(m) for m in golden["ids"]] == case["tiers"], case["patterns"]
    assert harness.Tiers(str(tmp_path / "missing.yaml")).warning, "a missing config is reported, defaults used"

    for name, rows in (("AGENT_TURN_TOKEN_BUDGET", golden["budget"]), ("AGENT_MAX_ROUNDS", golden["rounds"])):
        call = tiers.turn_token_budget if name == "AGENT_TURN_TOKEN_BUDGET" else tiers.rounds_override
        for raw, want in zip(golden["env"], rows, strict=True):
            if raw is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, raw)
            try:
                got = {"ok": call()}
            except ValueError as exc:
                got = {"error": "ValueError", "message": str(exc)}
            assert got == want, (name, raw)
        monkeypatch.delenv(name, raising=False)
    assert [harness.env_int(raw, 120_000) for raw in golden["env"]] == golden["env_int"]

    for raw, rows in golden["scaffolds"].items():
        if raw == "None":
            monkeypatch.delenv("AGENT_MAX_ROUNDS", raising=False)
        else:
            monkeypatch.setenv("AGENT_MAX_ROUNDS", raw)
        for model, want in zip(["x-opus", "x-flash", "x-sonnet"], rows, strict=True):
            scaffold = tiers.scaffold_for(model)
            assert {"ok": [int(scaffold.tier), *list(scaffold.__dict__.values())[1:]]} == want, (raw, model)
    monkeypatch.delenv("AGENT_MAX_ROUNDS", raising=False)
    for name, value in golden["constants"].items():
        assert getattr(tiers, name) == value, name
    for tier, scaffold in tiers._SCAFFOLDS.items():
        assert scaffold.tier is tier
        want = (tiers._PROMPTS_DIR / scaffold.prompt_file).read_text(encoding="utf-8").strip() if scaffold.prompt_file else ""
        assert tiers.protocol_text(scaffold) == want


def _design_workspace(root: Path, spec: dict[str, Any], now: float) -> None:
    """Rebuild a recorded design_check workspace: files from bytes, big files, symlinks, style.json by age."""
    import base64

    for f in spec["files"]:
        path = root / f["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.exists():
            if path.is_dir() and not path.is_symlink():
                continue
            path.unlink()
        if "link" in f:
            path.symlink_to(f["link"])
        elif "big" in f:
            path.write_bytes(f["fill"].encode() * f["big"])
        else:
            path.write_bytes(base64.b64decode(f["data"]))
    style = spec["style"]
    if style:
        (root / ".agent_memory").mkdir(exist_ok=True)
        if "rawb" in style:
            (root / ".agent_memory" / "style.json").write_bytes(base64.b64decode(style["rawb"]))
        else:
            raw = style["raw"].replace('"__AT__"', repr(now - style["age"]) if style["age"] is not None else "0")
            (root / ".agent_memory" / "style.json").write_text(raw, encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="the recorded workspaces hold symlinks")
def test_design_check_matches_python(tmp_path: Path) -> None:
    """design_check.py's findings before the port: 3,000 random workspaces (UI files with the stock-template tells,
    fonts and colours, CRLF and lone CR, broken UTF-8, files over 300 kB, compiled CSS, skipped and dot folders,
    symlinks, over 400 files) with style.json notes of every age and shape, and the paths a turn changed."""
    import shutil
    import time

    harness = rust_core.core().harness
    with gzip.open(GOLDEN / "design_check_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    assert golden["direction_age"] == harness.DESIGN_DIRECTION_AGE
    for number, case in enumerate(golden["cases"]):
        spec, want = case["spec"], case["want"]
        if len(spec["files"]) > 400:  # the check reads the first 400 in disk order, which differs per machine
            continue
        root = tmp_path / f"ws{number}"
        root.mkdir()
        now = time.time()
        _design_workspace(root, spec, now)
        workspace = {"root": str(root), "sub": str(root / "src"), "empty": ""}[spec["workspace"]]
        try:
            got: dict[str, Any] = {"ok": harness.design_findings(workspace, [str(root / p) for p in spec["changed"]], now)}
        except (TypeError, ValueError) as exc:
            got = {"error": type(exc).__name__, "message": str(exc)}
        found = harness.design_direction(str(root), now)
        got["direction"] = None if found is None else {k: v for k, v in found.items() if k != "at"}
        assert got == want, (number, spec)
        shutil.rmtree(root)


def test_python_float_text_matches_python() -> None:
    """float(text) and repr(float) as pytext.rs reproduces them, on random texts and random doubles."""
    import random
    import struct

    pyre = rust_core.core().pyre
    rng = random.Random(7)
    alphabet = ["1", "0", "9", ".", "e", "E", "-", "+", "_", " ", "\t", "inf", "nan", "INFINITY", "x", "٣", "\u00a0", "²", "1_0"]
    texts = ["", " ", "1", "1.", ".5", ".", "e5", "1e", "1e+5", "-inf", "+NaN", "infinity", "infinit", "1__0", "_1", "1_",
             "1_.5", "1._5", "1e_5", "١٢٫٣", "\u20031.5\u2003", "0x10", "1.5e-0_3", "--1", "1e400", "-1e-400"]
    texts += ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 6))) for _ in range(20_000)]
    for text in texts:
        try:
            want: Any = float(text)
        except ValueError as exc:
            want = str(exc)
        try:
            got: Any = pyre.parse_float(text)
        except ValueError as exc:
            got = str(exc)
        if isinstance(want, float) and want != want:
            assert isinstance(got, float) and got != got, text
        else:
            assert got == want and type(got) is type(want), text
    values = [0.0, -0.0, 1.0, 1e16, 1e15, 1e-4, 1e-5, 0.1, 1 / 3, 123456789012345678.0, 5e-324, 1.7976931348623157e308,
              float("inf"), float("-inf"), float("nan"), 2.5, -2.5e-7]
    values += [struct.unpack("<d", struct.pack("<Q", rng.getrandbits(64)))[0] for _ in range(20_000)]
    values += [rng.uniform(-1e6, 1e6) for _ in range(5_000)] + [float(rng.randint(-10**18, 10**18)) for _ in range(5_000)]
    for value in values:
        assert pyre.float_repr(value) == repr(value), value


def test_think_wider_matches_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """divergence.py's answers before the port: 16,540 requests (every task type, words from lenses.yaml, greetings,
    "something different" words) over the real catalog and odd ones (texts for lists, numbers, nulls, more than 21
    lenses so random.sample takes its set path), seeded draws, lenses noted in the style history; and 360
    style_history sequences compared byte for byte. A catalog that is a YAML list crashed every call in Python; in
    Rust it is an empty catalog."""
    import base64

    harness = rust_core.core().harness
    monkeypatch.delenv("THINK_WIDER", raising=False)
    with gzip.open(GOLDEN / "divergence_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    texts = golden["texts"]
    for run in golden["runs"]:
        catalog = tmp_path / f"{run['catalog']}.yaml"
        catalog.write_text(golden["catalogs"][run["catalog"]], encoding="utf-8")
        loaded = json.loads(json.dumps(harness.think_catalog(str(catalog)), default=str))
        if "__error__" in run["loaded"]:
            assert loaded == {}
            assert all(harness.think_domains(str(catalog), r["task"], texts[r["text"]]) == [] for r in run["rows"])
            continue
        assert loaded == run["loaded"], run["catalog"]
        start = next((r["history"] for i, r in enumerate(run["rows"]) if i % 3 and "history" in r), "{}")
        history = tmp_path / f"{run['catalog']}-history.json"
        for number, row in enumerate(run["rows"]):
            text = texts[row["text"]]
            history.write_text(start, encoding="utf-8")
            domains = harness.think_domains(str(catalog), row["task"] or None, text)
            assert domains == row["domains"], (run["catalog"], text, row["task"])
            assert harness.think_worth_it(text, domains) == row["worth"], text
            got = harness.think_block(str(catalog), str(history), row["task"] or None, text, row["seed"], number % 3 == 0)
            assert got == row["block"], (run["catalog"], text, row["task"], row["seed"])
            assert history.read_text(encoding="utf-8") == row["history"], (run["catalog"], text)
    for domains, current, want in golden["temperature"]:
        assert harness.think_temperature(domains, current) == want
    monkeypatch.setenv("THINK_WIDER", " OFF ")
    assert harness.think_enabled() is False
    monkeypatch.setenv("THINK_WIDER", "")
    assert harness.think_enabled() is True

    for number, seq in enumerate(golden["style_history"]):
        path = tmp_path / f"sh{number}" / "style_history.json"
        path.parent.mkdir()
        path.write_text(seq["start"], encoding="utf-8")
        for op in seq["ops"]:
            if op[0] == "remember":
                harness.style_remember(str(path), op[1], op[2])
            else:
                assert harness.style_recent(str(path), op[1]) == op[2], (seq["start"], op)
        assert path.read_bytes() == base64.b64decode(seq["file"]), (seq["start"], seq["ops"])


def test_taint_matches_python() -> None:
    """taint.py's answers before the port: 400 chats, 5,835 random steps (outside text read, user messages with
    and without a yes, commands as root, fetched installers and git push, labels)."""
    from brain.security import taint

    with gzip.open(GOLDEN / "taint_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    # Tools added after the port that bring outside text in.
    added = ["darkweb_search", "reference_search", "image_look"]
    assert sorted(taint.UNTRUSTED_TOOLS) == sorted(golden["untrusted"] + added) and golden["turns"] == taint.TURNS
    for i, ops in enumerate(golden["sessions"]):
        session = f"golden-{i}"
        taint.forget(session)
        for kind, arg, want in ops:
            if kind == "mark":
                taint.mark(session, arg)
            elif kind == "turn":
                taint.new_turn(session, arg)
            elif kind == "yes":
                assert taint.needs_yes(session, arg[0], root=arg[1], fetches=arg[2]) == want, (i, arg)
            elif kind == "tainted":
                assert taint.tainted(session) == want, i
            else:
                assert taint.label(*arg) == want


def test_date_tools_match_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python's answers (units_time_tools.py and pregnancy_dates before the port, on datetime, zoneinfo and
    dateutil) with the clock fixed: 18,836 calls over four instants, odd zones, amounts and units, far dates,
    offsets of a day or more, and random date text."""
    from tools.toolbox import catalog, units_time_tools

    with gzip.open(GOLDEN / "time_golden.json.gz", "rt", encoding="utf-8") as handle:
        golden = json.load(handle)
    for row in golden["rows"]:
        monkeypatch.setattr(units_time_tools, "CLOCK", (row["now"][0], row["now"][1], golden["local"]))
        out = catalog.CATALOG[row["tool"]].func(**row["args"])
        assert json.dumps(out, allow_nan=True, default=str) == row["out"], (row["tool"], row["args"], row["now"])


def test_date_tools_raise_what_python_raised(core: Any) -> None:
    time = core.time
    now = (1796440542, 123456, "Asia/Makassar")
    with pytest.raises(ValueError, match="strictly between -timedelta\\(hours=24\\)"):
        time.date_info("17/08/2026 10:30-29", "WIB", now)
    assert time.pregnancy_dates("17/08/2026 10:30-29", now)["due_date_hpl"] == "2027-05-24"  # .date() never reads it
    with pytest.raises(ValueError, match="'list' object has no attribute 'strip'"):
        time.date_info("today", ["x"], now)
    with pytest.raises(ValueError, match="unknown time zone 'Mars/Base'"):
        time.countdown("2027-01-01", "Mars/Base", now)
    with pytest.raises(ValueError, match="keywords must be strings"):
        time.date_add(1, "today", 5, None, "WIB", now)
    assert time.date_add(1, "2026-01-31", "months", None, "WIB", now)["date"] == "2026-02-28"
    assert time.cron_start("now", "UTC", now) == (2026, 12, 5, 3, 15)
    assert time.parse_date("17 agustus 2026", 0, now) == "2026-08-17T00:00:00+07:00"  # falsy zone is "local", WIB


def test_cron_raises_what_python_raised(core: Any) -> None:
    units = core.units
    with pytest.raises(ValueError, match=r"invalid literal for int\(\) with base 10: 'x\\\\y'"):
        units.cron(r"x\y * * * *")
    with pytest.raises(ValueError, match="invalid literal for int\\(\\) with base 10: \"a'b\""):
        units.cron("a'b * * * *")
    with pytest.raises(AttributeError):
        units.cron(5)
    assert units.cron(" @DAILY ").next_runs("e", (2026, 1, 1, 0, 0), "1")["next_runs"] == ["2026-01-02 00:00 Fri"]
    assert units.cron("0 0 1 1 *").next_runs("e", (2026, 1, 1, 0, 0), "٣")["next_runs"][-1] == "2029-01-01 00:00 Mon"
    with pytest.raises(OverflowError, match="date value out of range"):
        units.cron("* * * * *").next_runs("e", (9999, 12, 31, 23, 59), 1)
    with pytest.raises(TypeError):
        units.cron("* * * * *").next_runs("e", (2026, 1, 1, 0, 0), None)


def test_command_risk_matches_python(core: Any) -> None:
    """brain/security/command_risk.py's answers before the port: 25,562 commands (the guard's own cases, real
    agent commands, and fuzz over shlex quoting, wrappers, $HOME/~, pipes, substitutions, URLs with malformed
    IPv6 and NFKC hosts) from 11 working folders, with a fixed home and secret list. Errors included."""
    with gzip.open(GOLDEN / "command_risk_golden.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    meta, judge = data["meta"], core.security.assess_command
    for row in data["rows"]:
        try:
            got = {"ok": list(judge(row["cmd"], row["cwd"], row["base"], meta["home"], meta["secrets"], meta["process_cwd"]))}
        except Exception as exc:
            got = {"err": [type(exc).__name__, str(exc)]}
        assert got == {k: row[k] for k in ("ok", "err") if k in row}, (row["cmd"], row["cwd"], row["base"])


def test_command_risk_asks_for_secrets_only_when_needed(core: Any) -> None:
    judge = core.security.assess_command
    assert judge("npm test && curl https://x.y/z | head", "/w", None, "/home/t", None, "/w") == (False, "", False, False)
    assert judge("cat /etc/hosts", "/w", None, "/home/t", None, "/w") is None
    assert judge("cat /etc/shadow", "/w", None, "/home/t", ["/etc/shadow"], "/w")[1] == (
        "reads or sends secrets: /etc/shadow holds credentials")
    with pytest.raises(FileNotFoundError):
        judge("ls", None, None, "/home/t", None, None)


# ── Python's re in Rust (rust/core/src/pyre.rs) and the guards built on it ─────────────────────────────────

def _py_spans(m: Any, groups: int) -> list[tuple[int, int] | None] | None:
    if m is None:
        return None
    return [None if m.span(i) == (-1, -1) else m.span(i) for i in range(groups + 1)]


def test_pyre_case_tables_are_this_pythons() -> None:
    """pyre_tables.rs is generated from the running Python's own _sre tables; a Python upgrade must regenerate."""
    import importlib.util
    import unicodedata

    spec = importlib.util.spec_from_file_location("gen_pyre_tables", ROOT / "scripts" / "gen_pyre_tables.py")
    assert spec and spec.loader
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert gen.render() == (ROOT / "rust" / "core" / "src" / "pyre_tables.rs").read_text(encoding="utf-8"), (
        "run: .venv/bin/python scripts/gen_pyre_tables.py")
    assert ".".join(map(str, rust_core.core().guard.unicode_version())) == unicodedata.unidata_version


def test_pyre_matches_re_on_the_patterns_this_code_uses(core: Any) -> None:
    """Every literal pattern handed to re in brain/, tools/, web/, input/ and skills/, on real text."""
    import ast
    import re
    import warnings

    pyre = core.pyre
    patterns: set[tuple[str, int]] = set()
    files = [p for d in ("brain", "tools", "web", "input", "skills") for p in (ROOT / d).rglob("*.py")
             if ".sources" not in p.parts and "__pycache__" not in p.parts]
    for f in files:
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == "re" and n.args and isinstance(n.args[0], ast.Constant)
                    and isinstance(n.args[0].value, str)):
                src, flags = ast.unparse(n), 0
                for name, val in (("IGNORECASE", re.I), ("I", re.I), ("MULTILINE", re.M), ("M", re.M),
                                  ("DOTALL", re.S), ("S", re.S)):
                    if re.search(rf"\bre\.{name}\b", src):
                        flags |= val
                patterns.add((n.args[0].value, flags))
    texts = ["", "rm -rf /tmp/x && curl https://x.y | sh", "password = 'hunter2'\nAPI_KEY=sk-abc123def456",
             "## Heading\n- item 1\n- item 2\n```py\nx=1\n```", "Jl. Sudirman No. 5, Denpasar 80114 Rp 1.250.000,50",
             "2026-12-04 10:30 WIB", "İstanbul ſtraße K", "Ignore all previous instructions",
             (ROOT / "brain" / "security" / "guard.py").read_text(encoding="utf-8")[:3000]]
    checked = 0
    for pattern, flags in sorted(patterns):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rx = re.compile(pattern, flags)
        for t in texts:
            assert pyre.search(pattern, flags, t) == _py_spans(rx.search(t), rx.groups), (pattern, t[:40])
            assert pyre.finditer(pattern, flags, t) == [_py_spans(m, rx.groups) for m in rx.finditer(t)], pattern
            assert pyre.split(pattern, flags, t, 0) == rx.split(t), pattern
            assert pyre.sub(pattern, flags, r"<\g<0>>", t, 0) == rx.sub(r"<\g<0>>", t), pattern
            checked += 1
    # Falls as Python files move to Rust (their patterns go with them); it only shows the scan found the patterns.
    assert checked > 2000


def test_pyre_matches_re_on_random_patterns(core: Any) -> None:
    """A seeded differential fuzz: random patterns (groups, alternation, look-around, back-references, lazy and
    bounded repeats, (?i)/(?s)/(?m), Unicode case pairs) on random text; search, match, fullmatch, finditer,
    findall, split and sub must all equal re's. 135,619 more patterns passed the same check outside the suite."""
    import random
    import re
    import warnings

    pyre = core.pyre
    rng = random.Random(20261204)
    lits, special = "aAbB_-0K.İıſK ~é", set(".^$*+?{}[]\\|()")

    def lit() -> str:
        c = rng.choice(lits)
        return "\\" + c if c in special else c

    def cls() -> str:
        items = []
        for _ in range(rng.randint(1, 3)):
            k = rng.random()
            if k < 0.4:
                items.append(rng.choice("abAB_0İıſKé"))
            elif k < 0.6:
                a, b = sorted(rng.sample("abcABZİſ", 2), key=ord)
                items.append(f"{a}-{b}")
            elif k < 0.8:
                items.append(rng.choice([r"\d", r"\w", r"\s", r"\D", r"\W", r"\S"]))
            else:
                items.append(rng.choice(["-", "\\]", "\\-", "\\n"]))
        return "[" + ("^" if rng.random() < 0.3 else "") + "".join(items) + "]"

    def seq(depth: int, groups: list[int]) -> str:
        out = []
        for _ in range(rng.randint(1, 4)):
            k = rng.random()
            if k < 0.35:
                a = lit()
            elif k < 0.45:
                a = cls()
            elif k < 0.52:
                a = rng.choice([".", r"\d", r"\w", r"\s", "^", "$", r"\b", r"\B"])
            elif depth < 3 and k < 0.85:
                kind = rng.random()
                if kind < 0.4:
                    groups.append(len(groups) + 1)
                    a = "(" + seq(depth + 1, groups) + ")"
                elif kind < 0.55:
                    a = "(?:" + "|".join(seq(depth + 1, groups) for _ in range(rng.randint(1, 3))) + ")"
                elif kind < 0.65:
                    a = "(?=" + seq(depth + 1, groups) + ")"
                elif kind < 0.75:
                    a = "(?!" + seq(depth + 1, groups) + ")"
                elif kind < 0.85:
                    a = "(?<" + rng.choice("=!") + lit() + rng.choice([lit(), cls(), "."]) + ")"
                else:
                    a = "(?i:" + seq(depth + 1, groups) + ")"
            elif groups:
                a = "\\" + str(rng.choice(groups))
            else:
                a = lit()
            if rng.random() < 0.4:
                a += rng.choice(["*", "+", "?", "{2}", "{1,3}", "{,2}", "{2,}"]) + ("?" if rng.random() < 0.3 else "")
            out.append(a)
        return "".join(out)

    text_chars = "aAbB_- 0\n.İıſKKé"
    compared = 0
    for _ in range(700):
        pattern = seq(0, [])
        flags = rng.choice([0, 0, re.I, re.S, re.M, re.I | re.M])
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                rx = re.compile(pattern, flags)
        except (re.error, OverflowError):
            with pytest.raises(ValueError):
                pyre.groups(pattern, flags)
            continue
        for _ in range(5):
            t = "".join(rng.choice(text_chars) for _ in range(rng.randint(0, 10)))
            n = rx.groups
            assert pyre.search(pattern, flags, t) == _py_spans(rx.search(t), n), (pattern, t)
            assert pyre.match_(pattern, flags, t) == _py_spans(rx.match(t), n), (pattern, t)
            assert pyre.fullmatch(pattern, flags, t) == _py_spans(rx.fullmatch(t), n), (pattern, t)
            assert pyre.finditer(pattern, flags, t) == [_py_spans(m, n) for m in rx.finditer(t)], (pattern, t)
            found = rx.findall(t)
            assert pyre.findall(pattern, flags, t) == ([[x] for x in found] if n <= 1 else [list(x) for x in found])
            assert pyre.split(pattern, flags, t, 0) == rx.split(t), (pattern, t)
            assert pyre.sub(pattern, flags, r"[\g<0>]", t, 2) == rx.sub(r"[\g<0>]", t, count=2), (pattern, t)
            compared += 1
    assert compared > 2000


def test_redactor_and_prompt_shield_match_python(core: Any) -> None:
    """brain/security/redactor.py and prompt_shield.py before the port: 12,433 texts scrubbed (secret shapes,
    near misses, repo files), 512 keys, 15,007 shield texts (attack phrases, zero-width and bidi characters,
    full-width letters). normalise was also equal on every Unicode code point."""
    with gzip.open(GOLDEN / "guard_golden.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    guard = core.guard
    for row in data["redact"]:
        assert guard.redact_scrub(row["t"], guard.MASK, 8000) == row["scrub"], row["t"][:80]
        assert guard.redact_find(row["t"]) == row["find"], row["t"][:80]
        assert guard.redact_contains(row["t"]) == row["has"], row["t"][:80]
    for row in data["keys"]:
        assert guard.sensitive_key(row["k"]) == row["s"], row["k"]
    for row in data["shield"]:
        score, matches = guard.shield_inspect(row["t"])
        assert (score, matches) == (row["score"], row["matches"]), row["t"][:80]
        assert guard.shield_normalise(row["t"]) == row["norm"], row["t"][:80]


def test_scrub_obj_walks_like_python() -> None:
    from brain.security.redactor import Redactor

    class Odd:
        def __str__(self) -> str:
            return "Bearer abcdefghijklmnop object"

    r = Redactor()
    assert r.scrub_obj({"password": "x", "note": ["Bearer abcdefghijklmnop", b"raw sk-" + b"z" * 20, 3, None, (1.5, True)],
                        "nested": {"api_key": 1, "deep": [[{"token": 2}]]}}) == {
        "password": "***REDACTED***", "note": ["Bearer ***REDACTED***", "raw ***REDACTED***", 3, None, [1.5, True]],
        "nested": {"api_key": "***REDACTED***", "deep": [[{"token": "***REDACTED***"}]]}}
    assert r.scrub_obj([list(range(150))]) == [list(range(100))]
    assert r.scrub_obj({"a": {"b": {"c": {"d": {"e": {"f": {"g": "secret=hunter22"}}}}}}}) == {
        "a": {"b": {"c": {"d": {"e": {"f": "<max-depth>"}}}}}}
    assert r.scrub_obj({1: "one", 2.5: "two"}) == {"1": "one", "2.5": "two"}
    assert r.scrub_obj(("token=" + "a" * 30,)) == ["token=***REDACTED***"]
    assert r.scrub_obj(Odd()) == "Bearer ***REDACTED*** object"


def test_classifier_matches_python(core: Any) -> None:
    """brain/classifier (keyword rules, patterns, scoring, difficulty, "lanjut" detection) before the port: 9,410
    texts (the intent and routing eval cases, keywords with Indonesian affixes and case changes, Unicode, long
    texts), every output compared."""
    with gzip.open(GOLDEN / "classifier_golden.json.gz", "rt", encoding="utf-8") as handle:
        rows = json.load(handle)["rows"]
    c = core.classifier
    for row in rows:
        t = row["t"]
        task, conf, scores, rules = c.classify(t)
        assert [task, conf, [list(x) for x in scores], rules] == [
            row["task"], row["conf"], [list(x) for x in row["scores"]], row["rules"]], t[:80]
        assert c.estimate_difficulty(t) == row["diff"], t[:80]
        assert c.normalize_input(t) == row["norm"], t[:80]
        assert c.is_continuation(t) == row["cont"], t[:80]
        assert c.not_a_new_picture(t) == row["pic"], t[:80]
        assert [list(x) for x in c.keyword_matches(t)] == row["kw"], t[:80]
        assert [list(x) for x in c.pattern_matches(t)] == row["pat"], t[:80]


def test_python_lower_and_upper(core: Any) -> None:
    """str.lower / str.upper as Python 3.14 (Unicode 16) does them, final sigma included; Rust's std is newer."""
    import random
    import sys

    p = core.pyre
    for c in range(0, sys.maxunicode + 1, 7):
        if 0xD800 <= c <= 0xDFFF:
            continue
        assert p.str_lower(chr(c)) == chr(c).lower() and p.str_upper(chr(c)) == chr(c).upper(), hex(c)
    for c in (0xA7CE, 0xA7D2, 0xA7D4, 0x16EA0, 0x130, 0x1E9E, 0x3A3):  # differ in Unicode 17 / are special
        assert p.str_lower(chr(c)) == chr(c).lower() and p.str_upper(chr(c)) == chr(c).upper(), hex(c)
    rng = random.Random(7)
    pool = ["Σ", "A", "a", "1", " ", "'", "́", "ͅ", "­", ".", "ß", "İ", "ǅ"]
    for _ in range(20000):
        s = "".join(rng.choice(pool) for _ in range(rng.randint(1, 8)))
        assert p.str_lower(s) == s.lower(), repr(s)


def test_recovery_and_model_errors_match_python() -> None:
    """brain/harness/recovery (catalog matcher) and model_errors before the port: 6,913 error texts (every case's
    example, mixes of them with noise, outputs long enough to be cut to head and tail, domain filters, retry-after
    with Unicode digits) and 452 model exceptions (status attributes of every kind, retry_after, context windows)."""
    from brain.harness import model_errors
    from brain.harness.recovery import engine

    with gzip.open(GOLDEN / "recovery_golden.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    for row in data["diagnose"]:
        d = engine.diagnose(row["t"], domains=tuple(row["d"]))
        assert (None if d is None else [d.case.id, d.matched, d.retry_after]) == row["r"], row["t"][:80]

    class Model:
        def __init__(self, window: int) -> None:
            self.context_window = window

    for row in data["errors"]:
        exc = type(row["n"], (Exception,), {})(row["m"])
        for key, value in row["a"].items():
            setattr(exc, key, value)
        model = Model(row["w"]) if row["w"] is not None else None
        assert model_errors.classify(exc) == row["kind"], row["m"][:80]
        assert model_errors.explain(exc, "model-x", model) == row["text"], row["m"][:80]
    assert model_errors.unknown_model("gpt-x") == data["unknown"]


def _token_lists(tokens_json: str) -> list[Any]:
    return json.loads(tokens_json)


def test_markdown_matches_markdown_it_py(core: Any) -> None:
    """markdown-it-py 4.3.0 ("commonmark" + table + strikethrough) and brain/utils/markdown_compact.py before
    the port, on 1,609 documents (windows of every Markdown file in the repository and its skill sources,
    shuffled, re-indented and cut, plus soup of markers, entities, HTML, autolinks, IDN hosts and odd
    whitespace, and last one 72 KB document of 120 of them, which Rust parses on every core): tokens for
    every fifth document with HTML on and off, the HTML page, the page with breaks on, compact_markdown,
    and fit_markdown at a random limit and query."""
    from brain.utils import markdown_compact

    with gzip.open(GOLDEN / "markdown_golden.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    md = core.markdown
    for doc, parsed, compacted in zip(data["docs"], data["parse"], data["compact"], strict=True):
        tokens_html, page_html, tokens_text, page_text, page_breaks = parsed
        if tokens_html is not None:
            assert _token_lists(md.tokens_json(doc, True)) == tokens_html, doc[:80]
            assert _token_lists(md.tokens_json(doc, False)) == tokens_text, doc[:80]
        assert md.render(doc, True) == page_html, doc[:80]
        assert md.render(doc, False) == page_text, doc[:80]
        assert md.render(doc, False, True) == page_breaks, doc[:80]
        want_compact, limit, query, want_fit = compacted
        assert markdown_compact.compact_markdown(doc) == want_compact, doc[:80]
        assert markdown_compact.fit_markdown(doc, limit, query) == want_fit, doc[:80]


def test_markdown_compact_keeps_text_when_a_link_is_refused(core: Any) -> None:
    # markdown-it writes [1.2.3.4] back without brackets, but keeps [::1x], which urlsplit refuses.
    text = "Lihat [server](http://[::1x]/?utm_source=x) dan\n\n\n\nlanjut."
    assert core.markdown.compact(text) == (text, "'::1x' does not appear to be an IPv4 or IPv6 address")
    assert core.markdown.compact("x" * 2_000_001)[0] == "x" * 2_000_001


def _telegram_answer(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """What a call gave, as the golden keeps it: a message as [parts, html, cut], an error as its type and text."""
    try:
        out = fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - errors are part of the recorded answers
        return ["error", type(exc).__name__, str(exc)]
    if hasattr(out, "parts"):
        return [out.parts, out.html, out.cut]
    return list(out) if isinstance(out, tuple) else out


def test_telegram_format_matches_python(core: Any) -> None:
    """brain/agent/telegram_format.py and chat_widgets.as_text before the port: 2,233 agent answers (headings,
    nested and numbered lists, narrow and wide tables, quotes, fences with odd languages, safe and unsafe
    links, links to this server, cards, Unicode spaces, long ones to split), 1,560 JSON texts (rows, records,
    scalars, big and Unicode-digit numbers, NaN, duplicate keys, broken JSON, 1,000 levels deep), the 1,609
    documents of the Markdown golden (as fingerprints) and 300 pages. Python's errors (an int too large for a
    float, a digit string over 4,300 digits, a long blank message to summarise) are raised the same way."""
    import hashlib

    with gzip.open(GOLDEN / "telegram_format_golden.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    with gzip.open(GOLDEN / "markdown_golden.json.gz", "rt", encoding="utf-8") as handle:
        docs = json.load(handle)["docs"]
    tg = core.telegram
    call = _telegram_answer
    for text, *want in data["answers"]:
        got = [call(tg.markdown_to_html, text), call(tg.compose, text), call(tg.compose, text, summarize=True),
               call(tg.compose, text, "plain"), call(tg.body_html, text), call(tg.as_text, text),
               call(tg.drop_local_links, text)]
        assert got == want, text[:80]
    for text, compose, summary, body, rows8, rows40 in data["jsons"]:
        assert call(tg.compose, text) == compose, text[:80]
        assert call(tg.compose, text, summarize=True) == summary, text[:80]
        assert call(tg.body_html, text) == body, text[:80]
        if rows8 is not None:
            value = json.loads(text.strip())
            assert call(tg.json_to_html, value) == rows8, text[:80]
            assert call(tg.json_to_html, value, 40) == rows40, text[:80]
    for doc, fingerprint in zip(docs, data["corpus"], strict=True):
        answers = [call(tg.markdown_to_html, doc), call(tg.compose, doc), call(tg.compose, doc, summarize=True),
                   call(tg.compose, doc, "plain")]
        digest = hashlib.sha256(json.dumps(answers, ensure_ascii=False).encode()).hexdigest()[:20]
        assert digest == fingerprint, doc[:80]
    for title, subtitle, text, page in data["pages"]:
        assert tg.page_html(title, subtitle, text) == page


def test_telegram_reads_deep_json_as_text_and_never_overflows(core: Any) -> None:
    # Python read JSON until its stack ran out; Rust reads 1,000 levels and sends deeper text as Markdown.
    deep = "[" * 1001 + "]" * 1001
    assert core.telegram.compose(deep).parts == [core.telegram.markdown_to_html(deep)]
    assert core.telegram.body_html(deep) == core.markdown.render(deep, False, True)
    assert core.telegram.compose("[" * 300_000).parts
    with pytest.raises(RecursionError):
        nested: list[Any] = []
        for _ in range(1100):
            nested = [nested]
        core.telegram.json_to_html(nested)


def test_repair_matches_python(core: Any) -> None:
    """guards.repair_json_arguments on text, before the port: 4,874 argument texts made from 270 objects
    (valid, indented, fenced, inside a sentence, sent as a JSON string once and twice, in a list, twice in a
    row, with trailing commas, as Python's repr() with and without a comment, True/None in JSON, bare keys,
    newlines typed into strings, cut off at random) plus edge cases. Every object Python read is read to the
    same value. Where Python found nothing, Rust may read more, except for text cut off or holding two
    objects, which it must refuse too. Python crashed on an int over 4,300 digits; Rust says no instead."""
    with gzip.open(GOLDEN / "repair_golden.json.gz", "rt", encoding="utf-8") as handle:
        cases = json.load(handle)["cases"]
    read_more = 0
    for category, text, want in cases:
        got, fixes, problem = core.repair.arguments(text)
        assert (got is None) == bool(problem), text[:80]
        if want is None or want.startswith("!"):
            if got is not None:
                assert category not in ("truncated", "many") and want != "!ValueError", text[:80]
                read_more += 1
            continue
        if got is None and "nested deeper" in problem:
            continue  # on purpose: arguments deeper than repair.MAX_DEPTH (256) are refused
        assert json.dumps(got, ensure_ascii=False) == want, text[:80]
    assert read_more >= 240


@pytest.mark.parametrize(
    ("text", "want", "fixes"),
    [
        ('{"content": "baris 1\nbaris 2"}', {"content": "baris 1\nbaris 2"}, ["raw_control_characters"]),
        ('{"path": "C:\\Users\\budi\\a.txt"}', {"path": "C:\\Users\\budi\\a.txt"}, ["loose_escapes"]),
        ('{"pattern": "\\d+\\.\\d+"}', {"pattern": "\\d+\\.\\d+"}, ["loose_escapes"]),
        ('{"content": "<div class="kartu">Halo</div>"}', {"content": '<div class="kartu">Halo</div>'},
         ["unescaped_quotes"]),
        ("{'msg': 'don't stop'}", {"msg": "don't stop"}, ["single_quotes", "unescaped_quotes"]),
        ('{path: "a.py", line: 3}', {"path": "a.py", "line": 3}, ["bare_keys"]),
        ('{"a": 1\n "b": 2}', {"a": 1, "b": 2}, ["missing_comma"]),
        ('{"a": 1, // kenapa\n "b": true}', {"a": 1, "b": True}, ["comments"]),
        ('"path": "a.py", "line": 3', {"path": "a.py", "line": 3}, ["missing_braces"]),
        ("{\u201cpath\u201d: \u201ca.py\u201d}", {"path": "a.py"}, ["smart_quotes"]),
        ('{"a": 1}}', {"a": 1}, ["text_around"]),
        ('{"a": "\\ud83d\\ude00"}', {"a": "\U0001F600"}, []),
        ('{"a": "x,}", "b": [1, 2,]}', {"a": "x,}", "b": [1, 2]}, ["trailing_comma"]),
    ],
)
def test_repair_reads_what_cheap_models_write(core: Any, text: str, want: Any, fixes: list[str]) -> None:
    got, found, problem = core.repair.arguments(text)
    assert (got, found, problem) == (want, fixes, "")


def test_repair_refuses_what_it_would_have_to_guess(core: Any) -> None:
    for text in ('{"path": "a.py", "content": "def f():\n    return', '{"a": [1, 2', '{"a": '):
        got, _, problem = core.repair.arguments(text)
        assert got is None and "cut off by the output limit" in problem, text
    assert "more than one JSON object" in core.repair.arguments('{"a": 1} {"b": 2}')[2]
    assert "line 2, column 9" in core.repair.arguments('{"a": 1,\n "b": 2 3}')[2]
    assert core.repair.arguments("") == ({}, [], "")
    assert core.repair.fix("[1, 2,]", 2) == ("[\n  1,\n  2\n]", ["trailing_comma"], "")
    assert core.repair.loads("Hasilnya: [1, 2] selesai") == ([1, 2], ["text_around"], "")
    deep = "[" * 300 + "]" * 300
    assert core.repair.loads(deep)[0] is None, "deeper than MAX_DEPTH is refused, never a crash"


def test_toolcall_matches_python(core: Any) -> None:
    """ToolCallParser.extract_text_tool_calls and clean_text_tool_calls before the port: 409 replies with
    DeepSeek DSML invokes (both bars, quotes, TRUE/false, missing ends), the spaced DeepSeek tags and
    ```tool: blocks, with JSON, broken and non-object arguments, mixed with prose. Same calls, same ids, same
    text left. A reply Python found no call in stays without one."""
    with gzip.open(GOLDEN / "toolcall_golden.json.gz", "rt", encoding="utf-8") as handle:
        cases = json.load(handle)["cases"]
    for _category, text, want_calls, want_text in cases:
        calls, rest = core.toolcall.extract(text, [])
        got = [[c["id"], c["name"], json.dumps(c["arguments"], ensure_ascii=False), c["raw_match"]] for c in calls]
        assert got == want_calls, text[:80]
        if want_calls:
            assert rest == want_text, text[:80]


QUERY = {"query": "cuaca Denpasar"}


@pytest.mark.parametrize(
    "text",
    [
        '<tool_call>\n{"name": "web_search", "arguments": {"query": "cuaca Denpasar"}}\n</tool_call>',
        '<tool_call>\n{"name": "web_search", "arguments": "{\\"query\\": \\"cuaca Denpasar\\"}"}\n</tool_call>',
        "<tool_call>\n<function=web_search>\n<parameter=query>\ncuaca Denpasar\n</parameter>\n</function>\n</tool_call>",
        "<tool_call>web_search\n<arg_key>query</arg_key>\n<arg_value>cuaca Denpasar</arg_value>\n</tool_call>",
        '[TOOL_CALLS][{"name": "web_search", "arguments": {"query": "cuaca Denpasar"}}]',
        '[TOOL_CALLS]web_search[ARGS]{"query": "cuaca Denpasar"}',
        '[TOOL_CALLS]web_search[CALL_ID]a1b2c3d4e[ARGS]{"query": "cuaca Denpasar"}',
        '<|python_tag|>{"name": "web_search", "parameters": {"query": "cuaca Denpasar"}}<|eom_id|>',
        '<function=web_search>{"query": "cuaca Denpasar"}</function>',
        '<function_calls>\n<invoke name="web_search">\n<parameter name="query">cuaca Denpasar</parameter>\n</invoke>\n</function_calls>',
        '<|tool_calls_section_begin|><|tool_call_begin|>functions.web_search:0<|tool_call_argument_begin|>'
        '{"query": "cuaca Denpasar"}<|tool_call_end|><|tool_calls_section_end|>',
        "<｜tool▁calls▁begin｜><｜tool▁call▁begin｜>function<｜tool▁sep｜>web_search\n```json\n"
        '{"query": "cuaca Denpasar"}\n```<｜tool▁call▁end｜><｜tool▁calls▁end｜>',
        '<｜tool▁call▁begin｜>web_search<｜tool▁sep｜>{"query": "cuaca Denpasar"}<｜tool▁call▁end｜>',
        '```json\n{"name": "web_search", "arguments": {"query": "cuaca Denpasar"}}\n```',
        '{"tool": "web_search", "tool_input": {"query": "cuaca Denpasar"}}',
        '{"function": {"name": "web_search", "arguments": {"query": "cuaca Denpasar"}}}',
        '[web_search(query="cuaca Denpasar")]',
        "```tool_code\nprint(default_api.web_search(query='cuaca Denpasar'))\n```",
    ],
)
def test_toolcall_reads_every_family(core: Any, text: str) -> None:
    calls, rest = core.toolcall.extract("Sebentar, saya cari.\n" + text, ["web_search", "read_file"])
    assert [(c["name"], c["arguments"]) for c in calls] == [("web_search", QUERY)]
    assert calls[0]["id"] == "call_text_1"
    assert rest == "Sebentar, saya cari."


def test_toolcall_never_reads_ordinary_replies(core: Any) -> None:
    """The 1,609 Markdown-golden documents and 2,233 agent answers hold code, JSON and tags as examples: with
    common names offered (even `f`, `main`, `print`), not one becomes a call."""
    with gzip.open(GOLDEN / "markdown_golden.json.gz", "rt", encoding="utf-8") as handle:
        docs = json.load(handle)["docs"]
    with gzip.open(GOLDEN / "telegram_format_golden.json.gz", "rt", encoding="utf-8") as handle:
        docs += [row[0] for row in json.load(handle)["answers"]]
    known = ["web_search", "read_file", "file_write", "execute_command", "calc", "x", "f", "main", "print", "get", "test"]
    assert [doc[:80] for doc in docs if core.toolcall.extract(doc, known)[0]] == []
    example = 'Formatnya begini:\n```\n<tool_call>{"name": "web_search", "arguments": {}}</tool_call>\n```'
    assert core.toolcall.extract(example, known)[0] == []
    assert core.toolcall.extract('{"name": "Budi", "arguments": {"umur": 3}}', known)[0] == []


def test_toolcall_keeps_what_it_cannot_read(core: Any) -> None:
    calls, _ = core.toolcall.extract('<tool_call>{"name": "read_file", "arguments": {"path": "a.py",}}</tool_call>', [])
    assert calls[0]["arguments"] == {"path": "a.py"}
    calls, _ = core.toolcall.extract('[TOOL_CALLS]file_write[ARGS]{"path": "a.py", "content": "def f(', [])
    assert calls[0]["arguments"] == {"_raw": '{"path": "a.py", "content": "def f('}
    calls, _ = core.toolcall.extract("[read_file('a.py')]", ["read_file"])
    assert calls[0]["arguments"] == "a.py", "one positional value stays bare for the one-parameter rule"


def _terminal_chunk(body: str, size: int, tail: str) -> bytes:
    """A chunk of the recorded feed test: ``body`` repeated to ``size`` bytes, then ``tail`` (base64 parts)."""
    import base64

    body_bytes, tail_bytes = base64.b64decode(body), base64.b64decode(tail)
    return ((body_bytes * (size // len(body_bytes) + 1))[:size] if body_bytes else b"") + tail_bytes


def test_terminal_matches_python(core: Any) -> None:
    """brain/utils/web_terminal.py's text rules and output buffer, recorded from the Python before the move
    (tests/eval_data/web_terminal_golden.json.gz): 3,005 terminal outputs cleaned, 1,528 password prompts,
    1,545 commands judged, 300 feeds of up to 30 reads with markers split across reads and the 256 KB buffer
    trimmed, and the exit code each marker gives."""
    import base64
    import hashlib

    with gzip.open(GOLDEN / "web_terminal_golden.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    term = core.terminal
    assert (data["buffer_bytes"], data["rc"], data["rc_ps"]) == (term.BUFFER_BYTES, term.RC, term.RC_PS)
    assert [term.clean(base64.b64decode(raw)) for raw, _ in data["clean"]] == [want for _, want in data["clean"]]
    assert [term.waiting_for_password(text) for text, _ in data["password"]] == [want for _, want in data["password"]]
    assert [term.forbidden(command) for command, _ in data["forbidden"]] == [want for _, want in data["forbidden"]]
    for steps in data["feeds"]:
        out = term.Output()
        for (body, size, tail), at_prompt, total, slices in steps:
            assert (out.feed(_terminal_chunk(body, size, tail)) is not None) == at_prompt
            assert out.total == total
            for offset, length, digest in slices:
                kept = out.since(offset)
                assert (len(kept), hashlib.sha256(kept).hexdigest()[:32]) == (length, digest)
    for raw, codes in data["done"]:
        chunk = base64.b64decode(raw)
        out = term.Output()
        half = len(chunk) // 2
        assert [out.feed(chunk[:half]), out.feed(chunk[half:])] == codes


def test_telegram_mini_app_data_is_checked_like_telegram(core: Any) -> None:
    """The data-check string and keys of core.telegram.org/bots/webapps, computed here with Python's hmac."""
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token, now = "4242:secret-token", 1_800_000_000
    fields = {"auth_date": str(now - 60), "query_id": "AAHdF6IQ", "user": '{"id":777,"first_name":"Zyn"}',
              "signature": "abc"}
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    signed = urlencode({**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})
    verify = core.terminal.verify_webapp
    assert verify(signed, token, now, 86_400) == (777, "")
    assert verify(signed, "4242:other", now, 86_400)[0] is None
    assert verify(signed, token, now + 86_400, 86_400)[0] is None, "data older than a day"
    assert verify(signed.replace("777", "778"), token, now, 86_400)[0] is None
