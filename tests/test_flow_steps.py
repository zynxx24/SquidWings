"""The step view of Tim agent: lines to steps and back, the questions at the start, and what reaches a step."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from brain.agent.team_flow import normalize_inputs, read_inputs, task_with_inputs
from brain.agent.team_orchestrator import team_templates
from tests.test_teams_flow import make
from web.team_api import template_view

STATIC = Path(__file__).resolve().parents[1] / "web" / "static"
STEPS = STATIC / "js" / "flowsteps.js"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def node(script: str, data: Any = None) -> Any:
    code = f"const T = require({json.dumps(str(STEPS))}); const data = JSON.parse(require('fs').readFileSync(0));\n{script}"
    done = subprocess.run(["node", "-e", code], input=json.dumps(data), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


LINES = "const E = f => T.edgesOf(f).map(T.edgeKey).sort();"


@needs_node
def test_every_template_reads_as_steps_and_back() -> None:
    flows = [template_view(t) for t in team_templates(["m-flash", "claude-sonnet"])]
    result = node(LINES + """
        console.log(JSON.stringify(data.map(f => {
          const tree = T.read(f);
          const out = T.write(tree, f.members, f.loops || []);
          return { key: f.key, same: JSON.stringify(E(f)) === JSON.stringify(E(out)), loose: tree.loose.length, loops: [(f.loops || []).length, out.loops.length] };
        })));""", flows)
    assert len(result) > 15
    for item in result:
        assert item["same"] and item["loose"] == 0 and item["loops"][0] == item["loops"][1], item


@needs_node
def test_flows_drawn_by_hand_lose_no_line() -> None:
    """3000 random graphs, also odd ones: reading and writing gives back exactly the same lines."""
    wrong = node(LINES + """
        let seed = 7; const rnd = n => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed % n; };
        let wrong = 0;
        for (let t = 0; t < 3000; t++) {
          const ms = [];
          for (let i = 0, n = 1 + rnd(9); i < n; i++) {
            const deps = []; for (let j = 0; j < i; j++) if (rnd(3) === 0) deps.push('n' + j);
            const gates = deps.map(d => ms[+d.slice(1)]).filter(m => T.LETTERS[m.kind]);
            const ways = gates.some(m => m.kind === 'gate') ? 2 : 4;
            const k = gates.length ? rnd(ways + 1) : ways;
            ms.push({ id: 'n' + i, kind: ['agent', 'agent', 'gate', 'switch', 'set', 'merge'][rnd(6)], depends_on: deps, branch: k === ways ? '' : 'ABCD'[k] });
          }
          const f = { members: ms, starts: ms.filter(m => !m.depends_on.length || rnd(8) === 0).filter(() => rnd(10) > 0).map(m => m.id) };
          if (JSON.stringify(E(f)) !== JSON.stringify(E(T.write(T.read(f), ms)))) wrong++;
        }
        console.log(wrong);""")
    assert wrong == 0


@needs_node
def test_changing_steps() -> None:
    flow = {"starts": ["a"], "members": [
        {"id": "a", "kind": "agent", "depends_on": [], "branch": ""}, {"id": "g", "kind": "gate", "depends_on": ["a"], "branch": ""},
        {"id": "x", "kind": "agent", "depends_on": ["g"], "branch": "A"}, {"id": "y", "kind": "agent", "depends_on": ["g"], "branch": "B"},
        {"id": "z", "kind": "agent", "depends_on": ["x", "y"], "branch": ""}]}
    result = node("""
        const tree = T.read(data);
        const shape = JSON.stringify(tree.seq);
        tree.seq.splice(1, 0, { parallel: [{ seq: [{ id: 'p' }] }, { seq: [{ id: 'q' }] }] });
        const extra = ['p', 'q'].map(id => ({ id, kind: 'agent', depends_on: [], branch: '' }));
        const added = T.write(tree, [...data.members, ...extra]).members;
        T.remove(tree, 'q');
        const one = T.write(tree, [...data.members, extra[0]]).members;
        const gone = T.remove(tree, 'g');
        const rest = T.write(tree, [data.members[0], data.members[4], extra[0]]);
        const deps = list => Object.fromEntries(list.map(m => [m.id, m.depends_on]));
        console.log(JSON.stringify({ shape: JSON.parse(shape), added: deps(added), one: deps(one), gone, rest: deps(rest.members), loops: T.write(T.read(data), data.members, [{ from: 'g', branch: 'B', to: 'a', max: 3 }, { from: 'g', branch: 'B', to: 'z' }]).loops }));
        """, flow)
    assert result["shape"] == [{"id": "a"}, {"id": "g", "lanes": [{"key": "A", "seq": [{"id": "x"}]}, {"key": "B", "seq": [{"id": "y"}]}]}, {"id": "z"}]
    assert result["added"]["g"] == ["p", "q"] and result["added"]["p"] == result["added"]["q"] == ["a"]
    assert result["one"]["g"] == ["p"]                       # one AI left: no "bersamaan" any more
    assert sorted(result["gone"]) == ["g", "x", "y"] and result["rest"] == {"a": [], "p": ["a"], "z": ["p"]}
    assert result["loops"] == [{"from": "g", "branch": "B", "to": "a", "max": 3}]   # only back to an earlier step


def test_questions_are_checked() -> None:
    asked = normalize_inputs([{"label": "Topik  makalah", "required": True}, {"label": "Jumlah", "type": "number", "default": "3"},
                              {"label": "Gaya", "type": "choice", "options": "Formal, Santai, Formal", "default": "Aneh"}])
    assert [q["key"] for q in asked] == ["topik_makalah", "jumlah", "gaya"]
    assert asked[2]["options"] == ["Formal", "Santai"] and asked[2]["default"] == ""
    assert normalize_inputs([{**asked[0], "label": "Judul baru"}])[0]["key"] == "topik_makalah"   # rewording keeps the name
    for bad, message in [([{"label": ""}], "belum ditulis"), ([{"label": "A"}, {"label": "a"}], "sama dengan"),
                         ([{"label": "A", "type": "x"}], "tidak dikenal"), ([{"label": "A", "type": "choice", "options": ["1"]}], "dua pilihan")]:
        with pytest.raises(ValueError, match=message):
            normalize_inputs(bad)
    values = read_inputs(asked, {"topik_makalah": " Subak ", "gaya": "Santai"})
    assert values == {"topik_makalah": "Subak", "jumlah": "3", "gaya": "Santai"}
    assert task_with_inputs("", asked, values) == "Topik  makalah: Subak\nJumlah: 3\nGaya: Santai".replace("  ", " ")
    for given, message in [({}, "wajib"), ({"topik_makalah": "x", "jumlah": "tiga"}, "angka"), ({"topik_makalah": "x", "gaya": "Lucu"}, "pilihannya")]:
        with pytest.raises(ValueError, match=message):
            read_inputs(asked, given)
    assert read_inputs(asked, None)["topik_makalah"] == ""     # a schedule has nobody to ask


def agent(id_: str, *after: str, branch: str = "", **more: Any) -> dict[str, Any]:
    return {"id": id_, "name": id_, "role": "r", "model_id": "auto", "depends_on": list(after), "branch": branch, **more}


async def run(manager: Any, team: Any, **kwargs: Any) -> Any:
    started = await manager.start_run(team.id, "", **kwargs)
    await asyncio.wait_for(manager.run_tasks[started.id], timeout=5)
    return manager.store.get_run(started.id)


async def test_answers_reach_the_steps(tmp_path: Path) -> None:
    manager, fake = make(tmp_path)
    team = manager.create_team("t", "", [agent("a", instructions="Tulis tentang {{form.topik}}, {{bebas}}.")], None, style="flow", starts=["a"],
                               inputs=[{"label": "Topik", "required": True}])
    with pytest.raises(ValueError, match="wajib"):
        await manager.start_run(team.id, "", inputs={})
    done = await run(manager, team, inputs={"topik": "subak"})
    assert done.task == "Topik: subak"
    assert "Tulis tentang subak, {{bebas}}." in fake.calls[0]["user_input"]
    assert fake.calls[0]["override_model"] is None             # Auto
    assert manager.store.get_team(team.id).members[0].instructions.startswith("Tulis tentang {{form.topik}}")


async def test_a_step_reads_only_what_came_its_way(tmp_path: Path) -> None:
    """After an IF both branches meet again: the last step reads the branch that ran, not the IF's own input too."""
    manager, fake = make(tmp_path, {"-a-": ["KATA rahasia"], "-x-": ["dari x"]})
    gate = {"id": "g", "name": "g", "kind": "gate", "depends_on": ["a"], "config": {"combine": "and", "conditions": [{"mode": "contains", "value": "KATA"}]}}
    team = manager.create_team("t", "", [agent("a"), gate, agent("x", "g", branch="A"), agent("y", "g", branch="B"), agent("z", "x", "y", "g")],
                               None, style="flow", starts=["a"])
    done = await run(manager, team)
    assert done.agents["y"]["status"] == "skipped"
    last = next(c for c in fake.calls if "-z-" in c["session_id"])["workspace_context"]
    assert "dari x" in last and "KATA rahasia" not in last


async def test_ais_side_by_side_at_the_end_all_answer(tmp_path: Path) -> None:
    manager, _ = make(tmp_path, {"-a-": ["satu"], "-b-": ["dua"]})
    team = manager.create_team("t", "", [agent("a"), agent("b")], None, style="flow", starts=["a", "b"])
    assert (await run(manager, team)).result == "## a\n\nsatu\n\n## b\n\ndua"


def test_the_page_has_every_part_the_scripts_use() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'\bid="([\w-]+)"', html))
    for name in ("teamsteps.js", "groups.js"):
        script = (STATIC / "js" / name).read_text(encoding="utf-8")
        assert set(re.findall(r"\$\('([\w-]+)'\)", script)) <= ids, name
    order = re.findall(r'src="/static/js/([\w.-]+)"', html)
    assert order.index("flowsteps.js") < order.index("team.js") < order.index("teamsteps.js") and "groups.js" in order
    team = (STATIC / "js" / "team.js").read_text(encoding="utf-8")
    assert "loops: data.loops || [], inputs: data.inputs || []" in team, "an exported flow keeps its loops and questions"
