"""The reference gate: no invented source reaches the user, in an answer or in a file.

Cheap models write references that look right and are not. This module does not ask the model to be careful; it
checks. Every source a text claims must be one the turn really read (a search result, an opened page, the user's
own words) or one a public index confirms with the same title, people and year. What is wrong goes back to the
model with the real data; what cannot be checked is said to the user as unchecked, never passed off as true.

It also holds "search first, then write" for work that needs sources, and reads a paper for what makes it an
argument: a discussion that uses its sources, novelty shown against earlier studies, and a contribution.

Reading and comparing text is Rust (rust/core/src/references.rs); the lookups are tools/web_search/scholar.py.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.utils import rust_core
from brain.utils.cache import cache
from brain.utils.logger import get_logger
from brain.utils.workspace_context import get_active_session
from tools.web_search import scholar

from .guards import tool_failed

logger = get_logger(__name__)

_DEADLINE = 25.0
_AT_ONCE = 6
_MAX_CHECKED = 60
# A source the indexes do not have may still exist (an old book, a local report). The model is asked twice to
# replace it or show it; after that it goes out, marked as unconfirmed. One proven wrong never goes into a file.
_ASKS_FOR_UNCONFIRMED = 2

SEARCH_TOOLS = frozenset({"reference_search", "web_research", "web_search", "web_read"})
_FILE_READERS = frozenset({
    "read_file", "file_read_many", "extract_files", "doc_read", "doc_search", "doc_outline", "doc_extract", "doc_table"})
# What a result of these says was there before the model wrote anything. Not among them: reference_check, which
# repeats the references it was given, and the vault and memory, which hold what models wrote earlier.
_READING_TOOLS = SEARCH_TOOLS | _FILE_READERS | {
    "reach_read", "reach", "browser_open", "browser_view", "browser_click", "browser_scroll", "browser_back"}
# Tools that turn the model's text into something the user hands in.
_DOCUMENT_TOOLS = frozenset({"doc_create", "slides_create"})
_DOCUMENT_FILES = frozenset({".md", ".markdown", ".txt", ".tex", ".html", ".htm", ".rst"})
_WRITERS = frozenset({"file_write", "file_patch", "file_replace_all", "file_copy", "file_move", *_DOCUMENT_TOOLS})

_verdicts = cache("references.verdicts", max_entries=2000, ttl=24 * 3600.0)


@dataclass
class Review:
    """``wrong``: proven not to be what they claim. ``unconfirmed``: nowhere to be found. ``unchecked``: no index
    answered. ``structure``: what the paper itself lacks. ``from_user``: a problem with a reference the user
    brought, which is for them to know and not for the model to remove."""

    wrong: list[str] = field(default_factory=list)
    unconfirmed: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    structure: list[str] = field(default_factory=list)
    from_user: list[str] = field(default_factory=list)
    confirmed: int = 0

    @property
    def issues(self) -> list[str]:
        return [*self.wrong, *self.unconfirmed, *self.structure]


def _core() -> rust_core.References:
    return rust_core.core().references


def kind_of(request: str) -> str:
    """"research", "academic" or "" (rust/core/src/references.rs ``request_kind``)."""
    return _core().request_kind(request)


# ─── what the turn really read ────────────────────────────────────────


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _paths(arguments: Any) -> set[str]:
    names = ("path", "file_path", "output", "destination", "dest", "paths", "files")
    found = {text for name in names for text in _strings((arguments or {}).get(name) if isinstance(arguments, dict) else None)}
    return {Path(p).name for p in found}


def given_texts(messages: list[dict[str, Any]]) -> list[str]:
    """The user's own words, taken before this turn's work began: later the harness speaks as "user" too, and its
    feedback quotes the very references it refuses."""
    return ["\n".join(_strings(m.get("content"))) for m in messages if m.get("role") == "user"]


def evidence_docs(history: list[dict[str, Any]], sources: Iterable[str] = ()) -> list[str]:
    """One text per source read. A file this turn wrote is the model's own text, also when it reads it back."""
    written: set[str] = set()
    docs = [text for text in sources if text.strip()]
    for entry in history:
        call = entry.get("tool_call") or {}
        name, arguments = str(call.get("name") or ""), call.get("arguments")
        outcome = entry.get("result") or {}
        if name in _WRITERS:
            written |= _paths(arguments)
        if name not in _READING_TOOLS or tool_failed(outcome):
            continue
        if name in _FILE_READERS and _paths(arguments) & written:
            continue
        payload = outcome.get("result")
        # Each page or work on its own: a title from one and a year from another prove nothing.
        parts = next((payload[k] for k in ("sources", "works", "results") if isinstance(payload.get(k), list)), None) \
            if isinstance(payload, dict) else None
        docs.extend("\n".join(_strings(part)) for part in parts or [payload])
    return [d for d in docs if d.strip()]


def result_texts(history: list[dict[str, Any]]) -> list[str]:
    """Everything tools returned. An address in there was not made up by the model."""
    return ["\n".join(_strings((e.get("result") or {}).get("result"))) for e in history
            if tool_failed(e.get("result") or {}) is None
            and str((e.get("tool_call") or {}).get("name") or "") not in _WRITERS | {"reference_check"}]


def searched(history: list[dict[str, Any]]) -> tuple[bool, bool]:
    """(a search or a page was read, one was tried)."""
    tried = [tool_failed(e.get("result") or {}) is None for e in history
             if str((e.get("tool_call") or {}).get("name") or "") in SEARCH_TOOLS]
    return any(tried), bool(tried)


# ─── checking ─────────────────────────────────────────────────────────


def _name(entry: rust_core.ReferenceEntry) -> str:
    return f"\"{entry.title or ' '.join(entry.raw.split())[:120]}\""


async def _check_entry(entry: rust_core.ReferenceEntry) -> tuple[str, str]:
    """(confirmed | wrong | unconfirmed | unchecked, what to tell the model) for one reference nobody has seen."""
    label = _name(entry)
    try:
        if entry.doi:
            work = await scholar.lookup_doi(entry.doi)
            if work is None:
                return "wrong", f"{label}: DOI {entry.doi} tidak terdaftar di doi.org."
            if not work.title or not entry.title:
                return "confirmed", ""
            verdict, why = work.judge(entry)
            if verdict == "same" or _translated(entry, work):
                return "confirmed", ""
            if verdict == "wrong":
                return "wrong", f"{label}: {'; '.join(why)}. Yang benar: {work.apa()}"
            return "wrong", f"{label}: DOI {entry.doi} milik karya lain, yaitu {work.apa()}"
        if entry.url:
            state, reason = await scholar.page_state(entry.url, entry.title)
            if state == "ok":
                return "confirmed", ""
            if state == "dead":
                return "wrong", f"{label}: {entry.url} tidak bisa dipakai, {reason}."
        verdict, found, why = await scholar.find_entry(entry)
    except scholar.UnreachableError as exc:
        return "unchecked", f"{label} ({exc})"
    if verdict == "same":
        return "confirmed", ""
    if verdict == "wrong" and found:
        return "wrong", f"{label}: {'; '.join(why)}. Yang benar: {found.apa()}"
    hint = f" Karya yang judulnya paling mirip: {found.apa()}" if found else ""
    return "unconfirmed", f"{label}: tidak ditemukan di indeks ilmiah dan tidak ada di sumber yang dibaca.{hint}"


_ID_WORDS = frozenset(["yang", "dan", "di", "pada", "untuk", "dengan", "terhadap", "dalam", "dari", "pengaruh", "analisis", "hubungan", "studi", "oleh", "sebagai"])
_EN_WORDS = frozenset(["the", "of", "and", "in", "on", "for", "with", "to", "from", "effect", "analysis", "study", "between", "using", "by", "as"])


def _translated(entry: rust_core.ReferenceEntry, work: scholar.Work) -> bool:
    """Indonesian journals often register the English title. Same DOI, people and year, and a title in the other
    language, is that paper."""
    ours, theirs = set(_core().tokens(entry.title)), set(_core().tokens(work.title))
    crossed = (ours & _ID_WORDS and theirs & _EN_WORDS) or (ours & _EN_WORDS and theirs & _ID_WORDS)
    if not crossed or not entry.authors or not work.authors:
        return False
    years = list(work.years)
    people = set(_core().tokens(" ".join(work.authors)))
    known = all(people & {t for t in _core().tokens(a) if len(t) > 2} for a in entry.authors)
    return known and (not entry.year or not years or entry.year in years)


async def _check_doi(doi: str) -> tuple[str, str]:
    try:
        found = await scholar.lookup_doi(doi)
    except scholar.UnreachableError as exc:
        return "unchecked", f"DOI {doi} ({exc})"
    return ("confirmed", "") if found else ("wrong", f"DOI {doi} tidak terdaftar di doi.org.")


_API = re.compile(r"^https?://(?:[\w-]+\.)*api\.|/(?:api|v\d+)(?:/|$)", re.IGNORECASE)


async def _check_url(url: str, must_be_read: bool) -> tuple[str, str]:
    state, why = await scholar.page_state(url)
    if state == "dead" and _API.search(url) and "404" in why:
        return "confirmed", ""   # the base of an API has no page of its own
    if state == "dead":
        return "wrong", f"{url}: {why}."
    if state == "unknown":
        return ("unconfirmed", f"{url}: belum pernah dibuka, dan tidak bisa dibuka sekarang ({why}).") if must_be_read \
            else ("unchecked", f"{url} ({why})")
    return "confirmed", ""


def _key(entry: rust_core.ReferenceEntry) -> str:
    """The same for one reference however it is laid out: the next turn may turn APA into IEEE, or chat into Word."""
    words = _core().tokens
    if not (entry.title and entry.authors):
        return "ref " + " ".join(words(entry.raw))[:400]
    people = " ".join(sorted(t for a in entry.authors for t in words(a) if len(t) > 2))
    return f"ref {' '.join(words(entry.title))}|{people}|{entry.year}|{entry.doi or entry.url}"[:400]


def _known(key: str) -> tuple[str, str] | None:
    answer: tuple[str, str] | None = _verdicts.get((get_active_session(), key))
    return answer


def _prove(key: str) -> None:
    """Read in this chat: still proven in the next turn, when the page itself is no longer in view."""
    _verdicts.set((get_active_session(), key), ("confirmed", ""))


async def _settle(jobs: dict[str, Awaitable[tuple[str, str]]], names: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Every check at once, a few at a time. Answers are kept for this chat; "unchecked" is asked again next time."""
    gate = asyncio.Semaphore(_AT_ONCE)

    async def run(key: str, job: Awaitable[tuple[str, str]]) -> tuple[str, str]:
        async with gate:
            answer = await job
        if answer[0] != "unchecked":
            _verdicts.set((get_active_session(), key), answer)
        return answer

    out: dict[str, tuple[str, str]] = {}
    tasks: dict[asyncio.Task[tuple[str, str]], str] = {}
    for key, job in jobs.items():
        known = _known(key)
        if known is not None:
            out[key] = known
            job.close()  # type: ignore[attr-defined]
        else:
            tasks[asyncio.ensure_future(run(key, job))] = key
    if tasks:
        await asyncio.wait(tasks, timeout=_DEADLINE)
    for task, key in tasks.items():
        if task.done() and not task.exception():
            out[key] = task.result()
            continue
        if task.done():
            logger.warning(f"[references] check failed: {task.exception()}")
        task.cancel()
        out[key] = ("unchecked", f"{names.get(key, key)} (pemeriksaan tidak selesai)")
    return out


async def review(text: str, kind: str, read: list[str], given: list[str] | None = None,
                 known: list[str] | None = None) -> Review:
    """Check every source ``text`` claims.

    ``read``: pages, works and files the turn opened, one text each. ``given``: the user's words. ``known``: other
    tool output, where an address is real but says nothing about a publication."""
    urls, dois, entries, cites, unlisted, _ = await asyncio.to_thread(_core().extract, text)
    result = Review(structure=await asyncio.to_thread(_core().paper_findings, text, kind))
    if not (urls or dois or entries or cites):
        return result
    given = given or []
    seen, theirs, addresses = await asyncio.gather(
        asyncio.to_thread(_core().Evidence, read), asyncio.to_thread(_core().Evidence, given),
        asyncio.to_thread(_core().Evidence, [*read, *given, *(known or [])]))

    jobs: dict[str, Awaitable[tuple[str, str]]] = {}
    names: dict[str, str] = {}
    brought: set[str] = set()
    for entry in entries:
        key = _key(entry)
        if seen.has_entry(entry):
            result.confirmed += 1
            _prove(key)
            continue
        if key in jobs:
            continue   # listed twice
        jobs[key], names[key] = _check_entry(entry), _name(entry)
        if theirs.has_entry(entry):
            brought.add(key)
    in_entries = {e.doi for e in entries} | {e.url for e in entries}
    for doi in dois:
        if doi not in in_entries and not addresses.has_link(doi):
            jobs[doi] = _check_doi(doi)
    for url in urls:
        if url in in_entries:
            continue
        if addresses.has_link(url):
            _prove(url)
        elif _known(url) is None:
            names[f"{bool(kind)} {url}"] = url
            jobs[f"{bool(kind)} {url}"] = _check_url(url, bool(kind))
    if len(jobs) > _MAX_CHECKED:
        extra = list(jobs)[_MAX_CHECKED:]
        for key in extra:
            jobs.pop(key).close()  # type: ignore[attr-defined]
        result.unchecked.append(f"{len(extra)} referensi lain (terlalu banyak untuk satu giliran)")
    for key, (state, why) in (await _settle(jobs, names)).items():
        if state == "confirmed":
            result.confirmed += 1
        elif key in brought and state != "unchecked":
            result.from_user.append(why)
        else:
            getattr(result, state).append(why)

    # "(Smith et al., 2021)" with nothing behind it. In ordinary talk only forms that can be nothing but a citation.
    loose = []
    for name, year, strong in unlisted:
        if seen.has_cite(name, year) or theirs.has_cite(name, year):
            _prove(f"cite {name} {year}")
        elif (strong or kind) and _known(f"cite {name} {year}") is None:
            loose.append(f"{name} ({year})")
    if loose and not any("Disitasi di teks" in s for s in result.structure):
        result.unconfirmed.append(
            f"Sitasi tanpa sumber: {'; '.join(loose[:8])}. Tidak ada di daftar referensi maupun di sumber yang dibaca.")
    return result


# ─── the turn ─────────────────────────────────────────────────────────

HOW_TO_FIX = ("Jangan menebak penggantinya: cari dengan reference_search, pakai data dari hasilnya apa adanya, atau "
              "buang klaim beserta referensinya.")
_SEARCH_FIRST = ("Tugas ini butuh sumber, tetapi ditulis tanpa mencari satu pun. Cari dulu dengan reference_search (dan "
                 "web_research untuk data terbaru), baca hasilnya, lalu tulis dari sana.")
# Below this a reply is a question back or a short remark, not the work itself.
_WORK_CHARS = 600
_LONG_INPUT = 1_500


class Gate:
    """One turn's reference check: for the files it makes, and for the answer it ends with."""

    def __init__(self, request: str, messages: list[dict[str, Any]], tools: Iterable[str],
                 resolve: Callable[[str], str] = str) -> None:
        self.kind = kind_of(request)
        self.sources: list[str] = []        # pages read outside the tool loop (the research pipeline)
        self._given = given_texts(messages)
        self._can_search = bool(SEARCH_TOOLS & {resolve(t) for t in tools})
        self._resolve = resolve
        self._asked: dict[str, int] = {}
        self._file_notes: dict[str, list[str]] = {}
        self._answer_notes: list[str] = []

    @property
    def notes(self) -> list[str]:
        """What the user should know although nothing more can be done about it."""
        return list(dict.fromkeys([n for notes in self._file_notes.values() for n in notes] + self._answer_notes))

    def _history(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The calls under their real names: a model may say "grep" or "search_web"."""
        out = []
        for entry in history:
            call = entry.get("tool_call") or {}
            out.append({**entry, "tool_call": {**call, "name": self._resolve(str(call.get("name") or ""))}})
        return out

    def _written_blind(self, text: str, history: list[dict[str, Any]], read: list[str]) -> bool:
        """Work that needs sources, written without looking for any."""
        if not self.kind or not self._can_search or len(text) < _WORK_CHARS or read:
            return False
        # A search that failed was still the right thing to do, and the user's own text can be the source.
        own_text = any(len(t) >= _LONG_INPUT or _core().extract(t)[2] for t in self._given[-1:])
        if own_text or searched(history)[1]:
            return False
        # "Jadikan Word": the search was a turn ago, and what it found is in the text.
        entries = _core().extract(text)[2]
        proven = [e for e in entries if (_known(_key(e)) or ("", ""))[0] == "confirmed"]
        return not entries or 2 * len(proven) < len(entries)

    async def _review(self, text: str, history: list[dict[str, Any]], read: list[str]) -> Review:
        return await review(text, self.kind, read, self._given, result_texts(history))

    @staticmethod
    def _told(result: Review, where: str = "", told: bool = False) -> list[str]:
        notes = []
        if result.from_user and not told:
            notes.append(f"Referensi dari kamu yang bermasalah{where}: {' '.join(result.from_user[:8])}")
        if result.unchecked:
            notes.append(f"Belum bisa dicek{where}: {'; '.join(result.unchecked[:8])}")
        return notes

    def failed(self, where: str = "") -> None:
        """The check itself broke: say so, instead of letting silence pass for "all correct"."""
        note = "Pemeriksa referensi bermasalah, jadi sumber di sini belum dicek. Cek sendiri sebelum dipakai."
        if where:
            self._file_notes[where] = [note]
        else:
            self._answer_notes = [note]

    async def before_tool(self, name: str, arguments: Any, history: list[dict[str, Any]]) -> str:
        """Why this document must not be made yet, or ""."""
        text = document_text(name, arguments)
        if not text:
            return ""
        history = self._history(history)
        read = evidence_docs(history, self.sources)
        if self._written_blind(text, history, read):
            return _SEARCH_FIRST
        result = await self._review(text, history, read)
        # A book no index has may exist, and a thin discussion is no error of fact: asked for twice, then said aloud.
        soft = [*result.unconfirmed, *result.structure]
        key = next(iter(_paths(arguments)), name)
        self._asked[key] = self._asked.get(key, 0) + 1
        if result.wrong or (soft and self._asked[key] <= _ASKS_FOR_UNCONFIRMED):
            listed = "\n".join(f"- {item}" for item in [*result.wrong, *soft])
            fix = HOW_TO_FIX if result.wrong or result.unconfirmed else "Lengkapi bagian itu dari sumber yang sudah dibaca."
            return f"Dokumen belum dibuat, isinya belum bisa dipertanggungjawabkan:\n{listed}\n{fix}"
        where = f" di {key}"
        self._file_notes[key] = [f"Perlu kamu cek sendiri{where}: {item}" for item in soft] + self._told(result, where)
        return ""

    async def after_answer(self, answer: str, history: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
        """(issues for the model, what was confirmed)."""
        history = self._history(history)
        read = evidence_docs(history, self.sources)
        if self._written_blind(answer, history, read):
            return [_SEARCH_FIRST], []
        result = await self._review(answer, history, read)
        checked = any((e.get("tool_call") or {}).get("name") == "reference_check" for e in history)
        self._answer_notes = self._told(result, told=checked)
        return result.issues, [f"{result.confirmed} referensi terbukti ada"] if result.confirmed else []


def document_text(name: str, arguments: Any) -> str:
    """The prose a call would put in a document, or "" when it makes none."""
    if not isinstance(arguments, dict):
        return ""
    if name == "doc_create":
        return str(arguments.get("markdown") or "")
    if name == "slides_create":
        slides = arguments.get("slides")
        if isinstance(slides, str):
            try:
                slides = json.loads(slides)
            except ValueError:
                return slides
        return "\n\n".join("\n".join(_strings(slide)) for slide in slides or [])
    if name == "file_write" and Path(str(arguments.get("path") or arguments.get("file_path") or "")).suffix.lower() in _DOCUMENT_FILES:
        text = str(arguments.get("content") or "")
        # A README or a web page with links is code's company; a paper has a reference list or cites people.
        _, dois, entries, cites, _, has_list = _core().extract(text)
        return text if has_list or dois or entries or any(strong for *_, strong in cites) else ""
    return ""


__all__ = ["HOW_TO_FIX", "Gate", "Review", "document_text", "evidence_docs", "kind_of", "review"]
