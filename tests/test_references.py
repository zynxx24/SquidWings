"""The reference gate (brain/harness/references.py) and the index client behind it, offline with fake indexes."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from brain.agent.agent_loop import AgentLoop, LoopResult
from brain.agent.orchestrator import Orchestrator
from brain.agent.pipeline_executor import PipelineExecutor, PipelineResult, _topic_query
from brain.config.constants import TaskType
from brain.harness import references
from brain.harness.runtime import Harness
from brain.harness.tiers import scaffold_for
from brain.harness.tool_select import select_tools
from brain.harness.verifier import verify_turn
from brain.memory.agent_working_memory import AgentWorkingMemory
from tools.registry.tool_registry import ToolRegistry
from tools.registry.tool_schema import ParamType, ToolParameter, ToolSchema
from tools.toolbox import _net
from tools.toolbox.reference_tools import reference_check, reference_search
from tools.web_search import scholar, web_reader

LECUN = {
    "DOI": "10.1038/nature14539", "title": ["Deep learning"], "type": "journal-article", "container-title": ["Nature"],
    "author": [{"given": "Yann", "family": "LeCun"}, {"given": "Yoshua", "family": "Bengio"}, {"given": "Geoffrey", "family": "Hinton"}],
    "issued": {"date-parts": [[2015]]}, "volume": "521", "issue": "7553", "page": "436-444",
}
CRESWELL = {"title": "Research design", "subtitle": "Qualitative, quantitative, and mixed methods approaches",
            "author_name": ["John W. Creswell"], "first_publish_year": 1994, "key": "/works/OL1W"}
STUNTING = {"bibjson": {
    "title": "Determinan Balita Stunting di Jawa Timur", "author": [{"name": "Agung Dwi Laksono"}, {"name": "Hario Megatsari"}],
    "year": "2020", "journal": {"title": "Amerta Nutrition", "volume": "4", "number": "2"}, "start_page": "109", "end_page": "115",
    "identifier": [{"type": "doi", "id": "10.20473/amnt.v4i2.2020.109-115"}], "abstract": "Balita stunting dan determinannya."}}

REAL = "LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. *Nature*, 521(7553), 436-444. https://doi.org/10.1038/nature14539"
WRONG_YEAR = "LeCun, Y., Bengio, Y., & Hinton, G. (2019). Deep learning. *Nature*, 521(7553), 436-444."
STOLEN_DOI = "Santoso, B. (2021). Pengaruh kecerdasan buatan terhadap panen padi. *Nature*. https://doi.org/10.1038/nature14539"
NO_SUCH_DOI = "Putri, A. (2020). Kopi dan tidur remaja. *Jurnal Kesehatan*, 3(1), 1-9. https://doi.org/10.9999/palsu.1"
INVENTED = "Wijaya, K. (2022). Model hibrida blockchain dan subak untuk irigasi kuantum. *Jurnal Teknologi Bali*, 4(2), 11-20."


class Indexes:
    """What each index answers. ``down`` hosts do not."""

    def __init__(self) -> None:
        self.down: set[str] = set()
        self.calls: list[str] = []
        self.pages: dict[str, str] = {}

    async def get_json(self, host: str, path: str, params: dict[str, Any] | None = None, **_: Any) -> Any:
        self.calls.append(f"{host}{path}")
        if host in self.down:
            raise _net.NetError(f"{host} did not answer")
        known = LECUN["DOI"]
        if host == "doi.org":
            if str(known) in path:
                return {"responseCode": 1}
            raise _net.NetError("404", 404)
        if host == "api.crossref.org":
            if path == "/works":
                return {"message": {"items": [LECUN]}}
            if "nature14539" in path:
                return {"message": LECUN}
            raise _net.NetError("404", 404)
        if host == "openlibrary.org":
            return {"docs": [CRESWELL]}
        if host == "doaj.org":
            return {"results": [STUNTING]}
        return {"data": [], "results": []}

    async def probe(self, url: str) -> None:
        self.calls.append(url)
        state = self.pages.get(url, "ok")
        if state != "ok":
            raise web_reader.PageUnavailableError(state)


@pytest.fixture(autouse=True)
def indexes(monkeypatch: pytest.MonkeyPatch) -> Indexes:
    fake = Indexes()
    references._verdicts.clear()
    monkeypatch.setattr(_net, "get_json", fake.get_json)
    monkeypatch.setattr(web_reader, "probe", fake.probe)
    return fake


def listed(*entries: str) -> str:
    return "## Daftar Pustaka\n\n" + "\n\n".join(entries)


def call(name: str, arguments: dict[str, Any], result: Any, success: bool = True) -> dict[str, Any]:
    return {"tool_call": {"name": name, "arguments": arguments}, "result": {"success": success, "result": result}}


# --- what is true, what is not ---------------------------------------------


async def test_a_real_reference_passes_and_a_wrong_one_comes_back_with_the_right_data() -> None:
    good = await references.review(listed(REAL), "academic", [])
    assert good.confirmed == 1 and not good.wrong and not good.unconfirmed

    late = await references.review(listed(WRONG_YEAR), "academic", [])
    assert "2015" in late.wrong[0] and "10.1038/nature14539" in late.wrong[0]

    stolen = await references.review(listed(STOLEN_DOI), "academic", [])
    assert "milik karya lain" in stolen.wrong[0] and "LeCun" in stolen.wrong[0]

    unknown = await references.review(listed(NO_SUCH_DOI), "academic", [])
    assert "tidak terdaftar" in unknown.wrong[0]


async def test_an_invented_paper_is_not_found_but_an_index_that_is_down_never_accuses(indexes: Indexes) -> None:
    found = await references.review(listed(INVENTED), "academic", [])
    assert not found.wrong and "tidak ditemukan" in found.unconfirmed[0]

    references._verdicts.clear()
    indexes.down = {"api.crossref.org", "api.openalex.org", "doi.org", "api.datacite.org"}
    offline = await references.review(listed(INVENTED, NO_SUCH_DOI), "academic", [])
    assert not offline.wrong and not offline.unconfirmed and len(offline.unchecked) == 2


async def test_a_later_edition_of_a_book_is_not_a_wrong_year() -> None:
    book = "Creswell, J. W. (2014). *Research design: Qualitative, quantitative, and mixed methods approaches*. SAGE."
    found = await references.review(listed(book), "academic", [])
    assert found.confirmed == 1 and not found.wrong


async def test_answers_are_kept_for_the_chat_and_failures_are_asked_again(indexes: Indexes) -> None:
    await references.review(listed(REAL), "academic", [])
    before = len(indexes.calls)
    await references.review(listed(REAL), "academic", [])
    assert len(indexes.calls) == before
    indexes.down = {"doi.org", "api.crossref.org", "api.datacite.org"}
    assert (await references.review(listed(NO_SUCH_DOI), "academic", [])).unchecked
    indexes.down = set()
    assert (await references.review(listed(NO_SUCH_DOI), "academic", [])).wrong


@pytest.mark.parametrize("text", [
    "Film Avatar (2009) karya James Cameron laris sekali.",
    "```python\nurl = 'https://tidak-ada.example.org/x'  # (Smith et al., 2021)\n```",
    "Server jalan di http://localhost:8080/ dan http://127.0.0.1:3000.",
    "Harga naik 12% (2024) dibanding tahun lalu.",
])
async def test_ordinary_text_is_left_alone(text: str, indexes: Indexes) -> None:
    found = await references.review(text, "", [])
    assert not found.issues and not indexes.calls


async def test_loose_citations_and_dead_links(indexes: Indexes) -> None:
    claim = await references.review("Menurut Hartono et al. (2021) kopi membantu tidur.", "", [])
    assert "Hartono" in claim.unconfirmed[0]
    read = await references.review("Menurut Hartono et al. (2021) kopi membantu tidur.", "", ["Studi Hartono dkk. 2021 tentang kopi"])
    assert not read.issues

    indexes.pages["https://kampus.ac.id/jurnal/9"] = "kampus.ac.id says the page was not found"
    dead = await references.review("Lihat https://kampus.ac.id/jurnal/9", "", [])
    assert "404" in dead.wrong[0]
    indexes.pages["https://situs.go.id/data"] = "situs.go.id is rate limiting"
    refused = await references.review("Lihat https://situs.go.id/data", "", [])
    assert not refused.issues and refused.unchecked


# --- evidence ---------------------------------------------------------------


def test_only_what_was_read_is_evidence() -> None:
    history = [
        call("reference_search", {}, {"ok": True, "works": [{"title": "Satu", "apa": "A (2020). Satu."}, {"title": "Dua"}]}),
        call("reference_check", {"text": INVENTED}, {"ok": True, "not_found": [INVENTED]}),
        call("file_write", {"path": "bab1.md", "content": INVENTED}, {"ok": True}),
        call("read_file", {"file_path": "bab1.md"}, INVENTED),
        call("web_read", {"url": "x"}, {"ok": False, "error": INVENTED}),
        call("read_file", {"file_path": "dari-dosen.md"}, "Teks dari dosen"),
    ]
    docs = references.evidence_docs(history)
    assert len(docs) == 3 and not any("blockchain" in d for d in docs)
    assert "Teks dari dosen" in docs[-1]


async def test_the_models_own_draft_does_not_prove_itself() -> None:
    gate = references.Gate("buat makalah tentang irigasi dengan referensi", [{"role": "user", "content": "buat makalah"}], ["reference_search"])
    history = [
        call("reference_search", {"query": "irigasi"}, {"ok": True, "works": []}),
        call("file_write", {"path": "a.md"}, {"ok": True}), call("read_file", {"file_path": "a.md"}, INVENTED),
    ]
    issues, _ = await gate.after_answer(listed(INVENTED), history)
    assert any("tidak ditemukan" in i for i in issues)


async def test_a_bad_reference_the_user_brought_is_reported_not_removed() -> None:
    messages = [{"role": "user", "content": f"rapikan daftar pustaka ini:\n\n{INVENTED}"}]
    gate = references.Gate(messages[0]["content"], messages, ["reference_search"])
    issues, _ = await gate.after_answer(listed(INVENTED), [])
    assert not issues
    assert any("Referensi dari kamu" in n for n in gate.notes)


# --- search first, and files --------------------------------------------------


async def test_work_that_needs_sources_is_not_written_blind() -> None:
    ask = "buatkan makalah tentang korupsi dengan referensi"
    messages = [{"role": "user", "content": ask}]
    essay = "Korupsi merugikan negara dan masyarakat luas. " * 30
    gate = references.Gate(ask, messages, ["reference_search", "web_research"])
    assert "Cari dulu" in (await gate.after_answer(essay, []))[0][0]
    assert "Cari dulu" in await gate.before_tool("doc_create", {"output": "a.docx", "markdown": essay}, [])
    tried = [call("web_research", {"query": "korupsi"}, None, success=False)]
    assert not any("Cari dulu" in i for i in (await gate.after_answer(essay, tried))[0])
    assert not (await gate.after_answer("Mau berapa halaman?", []))[0]
    no_tools = references.Gate(ask, messages, ["read_file"])
    assert not any("Cari dulu" in i for i in (await no_tools.after_answer(essay, []))[0])
    chat = references.Gate("halo apa kabar", [{"role": "user", "content": "halo"}], ["reference_search"])
    assert not (await chat.after_answer(essay, []))[0]


async def test_a_document_with_a_wrong_reference_is_never_made_and_an_unproven_one_is_marked() -> None:
    ask = "rapikan tulisan ini jadi word"
    gate = references.Gate(ask, [{"role": "user", "content": ask}], ["reference_search"])
    for _ in range(4):
        refused = await gate.before_tool("doc_create", {"output": "a.docx", "markdown": listed(WRONG_YEAR)}, [])
        assert "belum dibuat" in refused and "2015" in refused
    unproven = {"output": "b.docx", "markdown": listed(INVENTED)}
    assert await gate.before_tool("doc_create", unproven, [])
    assert await gate.before_tool("doc_create", unproven, [])
    assert await gate.before_tool("doc_create", unproven, []) == ""
    assert any("cek sendiri" in n and "b.docx" in n for n in gate.notes)


async def test_what_one_turn_read_still_counts_in_the_next() -> None:
    """"Jadikan word" after a researched answer: the pages are gone from view, the proof is not."""
    report = "BPS. (2024). Statistik Kopi Indonesia 2023. Badan Pusat Statistik."
    ask = "buat makalah tentang kopi dengan referensi"
    body = "Produksi kopi naik menurut Hartono dkk. (2021). " * 20 + "\n\n" + listed(report, INVENTED)
    page = {"ok": True, "text": f"{report} {INVENTED} Hartono dkk. 2021"}
    first = references.Gate(ask, [{"role": "user", "content": ask}], ["web_read"])
    issues, _ = await first.after_answer(body, [call("web_read", {"url": "u"}, page)])
    assert not any("tidak ditemukan" in i or "Sitasi tanpa sumber" in i for i in issues)

    then = "jadikan makalah tadi word dengan referensi"
    second = references.Gate(then, [{"role": "user", "content": then}], ["web_read"])
    refused = await second.before_tool("doc_create", {"output": "a.docx", "markdown": body}, [])
    assert "Cari dulu" not in refused and "tidak ditemukan" not in refused and "Sitasi tanpa sumber" not in refused


def test_only_prose_with_sources_counts_as_a_document() -> None:
    assert references.document_text("file_write", {"path": "app.py", "content": listed(REAL)}) == ""
    assert references.document_text("file_write", {"path": "README.md", "content": "# App\n\nJalankan `npm start`."}) == ""
    assert references.document_text("file_write", {"path": "bab2.md", "content": listed(REAL)})
    slides = [{"title": "Sumber", "bullets": [REAL]}]
    assert "LeCun" in references.document_text("slides_create", {"slides": slides})
    assert "LeCun" in references.document_text("slides_create", {"slides": json.dumps(slides)})


# --- inside the agent loop -----------------------------------------------------


def reply(content: str = "", calls: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = [{"id": f"c{i}", "type": "function",
                                  "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for i, c in enumerate(calls)]
    return {"choices": [{"message": message, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


class Client:
    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies, self.requests = list(replies), []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.replies.pop(0)


@pytest.fixture
def registry() -> Any:
    reg = ToolRegistry()
    kept = dict(reg._tools)
    reg._tools.clear()
    made: list[str] = []

    async def doc_create(output: str, markdown: str) -> dict[str, Any]:
        made.append(markdown)
        return {"ok": True, "path": output}

    def text(name: str) -> ToolParameter:
        return ToolParameter(name=name, param_type=ParamType.STRING, description=name, required=True)

    reg.register(ToolSchema(name="doc_create", description="d", parameters=[text("output"), text("markdown")]), doc_create)
    reg.register(ToolSchema(name="reference_search", description="s", parameters=[text("query")]), reference_search)
    reg.made = made  # type: ignore[attr-defined]
    yield reg
    reg._tools.clear()
    reg._tools.update(kept)


def run(client: Client, reg: ToolRegistry, ask: str, model: str) -> tuple[Harness, Callable[[], Any]]:
    schemas = reg.get_all_schemas()
    messages = [{"role": "user", "content": ask}]
    harness = Harness(
        scaffold=scaffold_for(model), tools=schemas, user_input=ask,
        parameters={s["function"]["name"]: s["function"]["parameters"] for s in schemas},
        references=references.Gate(ask, messages, reg.get_all_names(), reg.resolve_name))
    loop = AgentLoop(client, reg, harness=harness)  # type: ignore[arg-type]
    return harness, lambda: loop.run(model, messages, stream=False)


@pytest.mark.parametrize("model", ["prov/gemini-flash", "prov/claude-opus-4-6"])
async def test_the_loop_sends_a_wrong_reference_back_to_the_same_model(model: str, registry: Any) -> None:
    client = Client(reply(listed(WRONG_YEAR)), reply(listed(REAL)))
    _, go = run(client, registry, "siapa penulis deep learning", model)
    result = await go()
    assert "(2015)" in result.content and not result.notes
    assert "2015" in str(client.requests[1]["messages"][-1]["content"])
    assert {r["model"] for r in client.requests} == {model}


async def test_a_model_that_insists_is_exposed_to_the_user(registry: Any) -> None:
    client = Client(*[reply(listed(WRONG_YEAR))] * 6)
    _, go = run(client, registry, "siapa penulis deep learning", "prov/gemini-flash")
    result = await go()
    assert "Belum terverifikasi" in result.notes and "2015" in result.notes


async def test_the_loop_refuses_the_file_until_its_references_are_right(registry: Any) -> None:
    ask = "buat file word daftar bacaan"
    client = Client(
        reply(calls=[{"name": "doc_create", "arguments": {"output": "a.docx", "markdown": listed(STOLEN_DOI)}}]),
        reply(calls=[{"name": "doc_create", "arguments": {"output": "a.docx", "markdown": listed(REAL)}}]),
        reply("File a.docx sudah saya buat."))
    _, go = run(client, registry, ask, "prov/gemini-flash")
    result = await go()
    assert registry.made == [listed(REAL)] and not result.notes
    assert "milik karya lain" in str(client.requests[1]["messages"][-1]["content"])


async def test_a_broken_check_is_said_and_costs_no_answer(registry: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(references, "review", broken)
    _, go = run(Client(reply(listed(REAL))), registry, "siapa penulis deep learning", "prov/gemini-flash")
    result = await go()
    assert "LeCun" in result.content and "Pemeriksa referensi bermasalah" in result.notes


# --- the research pipeline -------------------------------------------------------


def test_the_pipeline_keeps_what_the_loop_knew() -> None:
    loop = LoopResult(content="x", finish_reason="length", model="prov/b", notes="\n\n> **Belum terverifikasi:**\n- y", shared=["[f](f)"])
    kept = Orchestrator._pipe_to_loop_result(None, PipelineResult(content="x", loop=loop))  # type: ignore[arg-type]
    assert (kept.notes, kept.shared, kept.finish_reason, kept.model) == (loop.notes, ["[f](f)"], "length", "prov/b")


async def test_the_pipeline_searches_published_works_first_and_they_count_as_read(tmp_path: Any, registry: Any) -> None:
    memory = AgentWorkingMemory(workspace_path=str(tmp_path))
    ask = "buat artikel ilmiah tentang determinan balita stunting"
    cite = "Laksono, A. D., & Megatsari, H. (2020). Determinan Balita Stunting di Jawa Timur. *Amerta Nutrition*, *4*(2), 109–115."
    registry.register(ToolSchema(name="web_search", description="s", parameters=[
        ToolParameter(name="query", param_type=ParamType.STRING, description="q", required=True)]), lambda query, max_results=4: {"ok": True, "results": []})
    client = Client(reply('{"steps": ["tulis"], "search_queries": []}'), reply(f"Stunting {cite}"))
    harness, _ = run(client, registry, ask, "prov/gemini-flash")
    pipeline = PipelineExecutor(api_client=client, tool_registry=registry, working_memory=memory)  # type: ignore[arg-type]
    await pipeline.run(session_id="s", turn_id="t", user_input=ask, model_id="prov/gemini-flash",
                       base_messages=[{"role": "system", "content": "s"}, {"role": "user", "content": ask}], harness=harness)
    assert harness.references and any("Amerta Nutrition" in s for s in harness.references.sources)
    assert "Amerta Nutrition" in str(client.requests[-1]["messages"])


def test_topic_of_a_request() -> None:
    assert _topic_query("buat makalah tentang korupsi di Indonesia dengan 5 referensi") == ["korupsi di Indonesia"]
    assert _topic_query("buatkan skripsi") == []


@pytest.mark.parametrize(("ask", "task", "expected"), [
    ("buat makalah tentang korupsi dengan referensi", TaskType.SCHOOL_TASK, True),
    ("buat web untuk skripsi saya", TaskType.CODE, False),
    ("jelaskan fotosintesis", TaskType.SCHOOL_TASK, False),
])
def test_cited_work_takes_the_research_path(ask: str, task: TaskType, expected: bool) -> None:
    assert Orchestrator._should_use_pipeline(None, ask, task, "easy") is expected  # type: ignore[arg-type]


# --- tools -----------------------------------------------------------------------


async def test_reference_search_returns_citable_works(indexes: Indexes) -> None:
    found = await reference_search("determinan balita stunting", limit=1)
    assert found["ok"] and found["works"][0]["apa"].startswith("Laksono, A. D., & Megatsari, H. (2020).")
    indexes.down = {"doaj.org", "api.crossref.org", "api.datacite.org", "api.openalex.org"}
    assert not (await reference_search("topik lain sama sekali"))["ok"]
    assert not (await reference_search("  "))["ok"]


async def test_reference_check_reads_a_bare_list() -> None:
    found = await reference_check(f"{REAL}\n{WRONG_YEAR}\n{INVENTED}")
    assert (found["confirmed"], len(found["wrong"]), len(found["not_found"])) == (1, 1, 1)
    assert not (await reference_check("halo"))["ok"]


def test_cited_work_is_always_offered_the_reference_tools() -> None:
    def schema(name: str) -> dict[str, Any]:
        return {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}}

    schemas = [schema(n) for n in ("read_file", "reference_search", "reference_check")]

    def offered(ask: str) -> set[str]:
        tools = select_tools(schemas, TaskType.SCHOOL_TASK, ask, scaffold_for("x-flash"))
        return {t["function"]["name"] for t in tools}

    assert {"reference_search", "reference_check"} <= offered("buatkan skripsi bab 1")
    assert "reference_search" not in offered("halo")


async def test_a_document_made_with_the_toolbox_is_work_done(tmp_path: Any) -> None:
    """Regression: "sudah saya buat" after doc_create was called a false claim."""
    history = [call("doc_create", {"output": "a.docx", "markdown": "x"}, {"ok": True})]
    issues, _ = await verify_turn("Sudah saya buat laporannya.", history, str(tmp_path), True)
    assert not issues


def test_a_translated_title_under_the_same_doi_is_the_same_paper() -> None:
    entry = references._core().extract(listed(
        "Laksono, A. D. (2020). Pengaruh gizi ibu terhadap stunting pada balita. *Amerta*, 4(2), 1-9. https://doi.org/10.1/x"))[2][0]
    work = scholar.Work(title="The Effect of Maternal Nutrition on Stunting in Toddlers", authors=("Agung Dwi Laksono",), years=("2020",), doi="10.1/x")
    assert references._translated(entry, work)
    other = scholar.Work(title="The Effect of Coffee on Sleep", authors=("Budi Santoso",), years=("2020",), doi="10.1/x")
    assert not references._translated(entry, other)
