"""Published works, looked up where they are registered: DOAJ (strong for Indonesian journals), Crossref,
DataCite (arXiv, datasets), Open Library (books), OpenAlex, and doi.org for whether a DOI exists at all.

All are public and need no key. Only a title, a DOI or search words are sent, never who asks. Reading and
comparing references is Rust (rust/core/src/references.rs).
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote, urlparse

from brain.utils import rust_core
from brain.utils.logger import get_logger
from tools.toolbox import _net
from tools.web_search import web_reader
from tools.web_search.web_search_tool import _doh_resolve as resolve_public

logger = get_logger(__name__)

_SEARCH_SOON = 2.0        # enough results by then: answer
_SEARCH_DEADLINE = 9.0
_LOOKUP_TIMEOUT = 7.0
_SETTLE_TIMEOUT = 11.0    # Crossref takes 3 to 10 s for a title it does not have
_ABSTRACT_CHARS = 900
_CROSSREF_FIELDS = ("DOI,title,subtitle,original-title,author,issued,published-print,published-online,container-title,"
                    "volume,issue,page,publisher,type,abstract,is-referenced-by-count")


class UnreachableError(RuntimeError):
    """No index answered, so nothing can be said about the reference."""


@dataclass(frozen=True)
class Work:
    title: str
    authors: tuple[str, ...] = ()
    years: tuple[str, ...] = ()
    doi: str = ""
    url: str = ""
    container: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    publisher: str = ""
    abstract: str = ""
    book: bool = False
    cited_by: int = 0
    source: str = ""
    kind: str = ""
    other_titles: tuple[str, ...] = field(default=(), compare=False)

    def apa(self) -> str:
        return rust_core.core().references.apa(
            self.title, list(self.authors), self.years[0] if self.years else "", container=self.container,
            volume=self.volume, issue=self.issue, pages=self.pages, publisher=self.publisher, doi=self.doi, url=self.url)

    def judge(self, entry: rust_core.ReferenceEntry) -> tuple[str, list[str]]:
        """Best verdict over the title and its registered translations. A year counts against a reference only
        for something printed once (an article, a preprint): a book has editions no index lists in full."""
        editions = self.book or (self.source == "DataCite" and not self.container and self.publisher != "arXiv")
        years = [] if editions else list(self.years)
        verdicts = [entry.judge(title, list(self.authors), years) for title in (self.title, *self.other_titles) if title]
        return min(verdicts, key=lambda v: ("same", "wrong", "near", "other").index(v[0]), default=("other", []))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "title": self.title, "authors": list(self.authors), "year": self.years[0] if self.years else "",
            "journal": self.container, "doi": self.doi, "url": self.url or (f"https://doi.org/{self.doi}" if self.doi else ""),
            "apa": self.apa(), "abstract": self.abstract[:_ABSTRACT_CHARS], "cited_by": self.cited_by, "index": self.source,
        }
        return {k: v for k, v in out.items() if v}


def _plain(text: Any) -> str:
    """Titles and abstracts come with JATS or HTML tags and entities."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(str(text or "")))).split())


def _unique(items: Iterable[Any]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(i) for i in items if i))


def _first(value: Any) -> str:
    return _plain(value[0]) if isinstance(value, list) and value else _plain(value) if isinstance(value, str) else ""


# ─── one reader per index ─────────────────────────────────────────────


def _from_crossref(item: dict[str, Any]) -> Work:
    dates = [item.get(key) or {} for key in ("issued", "published-print", "published-online")]
    title, subtitle = _first(item.get("title")), _first(item.get("subtitle"))
    people = [" ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name") for a in item.get("author") or []]
    kind = str(item.get("type") or "")
    return Work(
        title=f"{title}: {subtitle}" if subtitle and subtitle.lower() not in title.lower() else title,
        authors=_unique(_plain(p) for p in people),
        years=_unique(d["date-parts"][0][0] for d in dates if d.get("date-parts") and d["date-parts"][0]),
        doi=str(item.get("DOI") or "").lower(), container=_first(item.get("container-title")),
        volume=str(item.get("volume") or ""), issue=str(item.get("issue") or ""), pages=str(item.get("page") or ""),
        publisher=_plain(item.get("publisher")), abstract=_plain(item.get("abstract")),
        book=kind in {"book", "monograph", "edited-book", "reference-book"},
        cited_by=int(item.get("is-referenced-by-count") or 0), source="Crossref", kind=kind,
        other_titles=_unique([title, *(_plain(t) for t in item.get("original-title") or [])]),
    )


def _from_doaj(item: dict[str, Any]) -> Work:
    bib = item.get("bibjson") or {}
    journal = bib.get("journal") or {}
    ids = {str(i.get("type")).lower(): str(i.get("id") or "") for i in bib.get("identifier") or []}
    pages = "-".join(str(p) for p in (bib.get("start_page"), bib.get("end_page")) if p)
    return Work(
        title=_plain(bib.get("title")), authors=_unique(_plain(a.get("name")) for a in bib.get("author") or []),
        years=_unique([bib.get("year")]), doi=re.sub(r"^https?://(dx\.)?doi\.org/", "", ids.get("doi", "").lower()),
        url=next((str(link["url"]) for link in bib.get("link") or [] if link.get("url")), ""),
        container=_plain(journal.get("title")), volume=str(journal.get("volume") or ""), issue=str(journal.get("number") or ""),
        pages=pages, abstract=_plain(bib.get("abstract")), source="DOAJ",
    )


def _from_datacite(item: dict[str, Any]) -> Work:
    data = item.get("attributes") or {}
    titles = [_plain(t.get("title")) for t in data.get("titles") or []]
    people = [" ".join(p for p in (c.get("givenName"), c.get("familyName")) if p) or c.get("name") for c in data.get("creators") or []]
    issued = [str(d.get("date"))[:4] for d in data.get("dates") or [] if str(d.get("dateType")) in {"Issued", "Available", "Submitted"}]
    publisher = data.get("publisher")
    return Work(
        title=titles[0] if titles else "", authors=_unique(_plain(p) for p in people),
        years=_unique([data.get("publicationYear"), *issued]), doi=str(data.get("doi") or "").lower(),
        publisher=_plain(publisher.get("name") if isinstance(publisher, dict) else publisher),
        abstract=_plain(next((d.get("description") for d in data.get("descriptions") or []), "")),
        cited_by=int(data.get("citationCount") or 0), source="DataCite", other_titles=_unique(titles[1:]),
    )


def _from_openlibrary(item: dict[str, Any]) -> Work:
    title, subtitle = _plain(item.get("title")), _plain(item.get("subtitle"))
    return Work(
        title=f"{title}: {subtitle}" if subtitle else title,
        authors=_unique(_plain(a).rstrip(".") for a in item.get("author_name") or []),
        years=_unique([item.get("first_publish_year")]), publisher=_first(item.get("publisher")), book=True,
        url=f"https://openlibrary.org{item['key']}" if item.get("key") else "", source="Open Library", other_titles=(title,),
    )


def _from_openalex(item: dict[str, Any]) -> Work:
    biblio = item.get("biblio") or {}
    place = ((item.get("primary_location") or {}).get("source") or {}).get("display_name")
    words = sorted((at, word) for word, spots in (item.get("abstract_inverted_index") or {}).items() for at in spots)
    return Work(
        title=_plain(item.get("title")),
        authors=_unique(_plain((a.get("author") or {}).get("display_name")) for a in item.get("authorships") or []),
        years=_unique([item.get("publication_year")]), doi=str(item.get("doi") or "").lower().removeprefix("https://doi.org/"),
        container=_plain(place), volume=str(biblio.get("volume") or ""), issue=str(biblio.get("issue") or ""),
        pages="-".join(str(p) for p in (biblio.get("first_page"), biblio.get("last_page")) if p),
        abstract=_plain(" ".join(word for _, word in words)), cited_by=int(item.get("cited_by_count") or 0),
        book=item.get("type") == "book", source="OpenAlex",
    )


async def _crossref(query: str, rows: int, since: int, exact: bool) -> list[Work]:
    params = {"query.bibliographic": query, "rows": rows, "select": _CROSSREF_FIELDS}
    if since:
        params["filter"] = f"from-pub-date:{since}"
    found = await _net.get_json("api.crossref.org", "/works", params, timeout=_SETTLE_TIMEOUT)
    return [_from_crossref(i) for i in (found.get("message") or {}).get("items") or []]


def _words(query: str) -> str:
    """Search words without the characters the indexes read as operators."""
    return " ".join(re.sub(r"[^\w\s-]", " ", query).split())


async def _doaj(query: str, rows: int, since: int, exact: bool) -> list[Work]:
    words = _words(query)
    wanted = f'bibjson.title:"{words}"' if exact else words
    if since:
        wanted = f"({wanted}) AND bibjson.year:[{since} TO 2100]"
    found = await _net.get_json("doaj.org", f"/api/search/articles/{quote(wanted, safe='')}", {"pageSize": rows},
                                timeout=_SEARCH_DEADLINE)
    return [_from_doaj(i) for i in found.get("results") or []]


async def _datacite(query: str, rows: int, since: int, exact: bool, who: str = "") -> list[Work]:
    words = _words(query)
    wanted = f'titles.title:"{words}"' if exact else f"titles.title:({' AND '.join(words.split()[:8])})"
    if who:
        wanted += f" AND creators.name:({_words(who)})"
    if since:
        wanted += f" AND publicationYear:[{since} TO *]"
    params = {"query": wanted, "page[size]": rows}
    if not exact:
        # Anyone can upload to Zenodo or figshare; as search results only arXiv's preprints are worth reading.
        params["client-id"] = "arxiv.content"
    found = await _net.get_json("api.datacite.org", "/dois", params, timeout=_SEARCH_DEADLINE)
    return [_from_datacite(i) for i in found.get("data") or []]


async def _openlibrary(query: str, rows: int, since: int, exact: bool, who: str = "") -> list[Work]:
    params = {"title" if exact else "q": _words(query), "limit": rows,
              "fields": "title,subtitle,author_name,first_publish_year,publisher,key"}
    if who:
        params["author"] = _words(who)
    found = await _net.get_json("openlibrary.org", "/search.json", params, timeout=_SEARCH_DEADLINE)
    books = [_from_openlibrary(i) for i in found.get("docs") or []]
    return [b for b in books if not since or (b.years and int(b.years[0]) >= since)]


async def _openalex(query: str, rows: int, since: int, exact: bool) -> list[Work]:
    params = {"search": _words(query), "per-page": rows}
    if since:
        params["filter"] = f"from_publication_date:{since}-01-01"
    found = await _net.get_json("api.openalex.org", "/works", params, timeout=_SEARCH_DEADLINE)
    return [_from_openalex(i) for i in found.get("results") or [] if not i.get("is_retracted")]


_Index = Callable[[str, int, int, bool], Awaitable[list[Work]]]


# ─── searching ────────────────────────────────────────────────────────


# Crossref also registers homework on preprint servers, reviewers' reports and figures.
_NOT_PUBLISHED = frozenset({"posted-content", "component", "peer-review", "grant", "dataset"})
_COMMON = frozenset(["yang", "dan", "atau", "pada", "dari", "untuk", "dengan", "terhadap", "dalam", "oleh", "the", "and", "for", "from", "with", "of", "in", "on", "to"])


def _usable(work: Work) -> bool:
    """Something a reader can look up: a title, people or an institution, a year. Never a retracted paper."""
    return bool(work.title and work.authors and work.years) and work.kind not in _NOT_PUBLISHED and not re.match(
        r"(?i)\W*(?:retracted|withdrawn|retraction note|erratum|corrigendum)\b", work.title)


def _merge(found: list[list[Work]], query: str, limit: int) -> list[Work]:
    """One list, best first: how much of the question a work covers, then how high its index put it."""
    core = rust_core.core().references
    wanted = {w for w in core.tokens(query) if len(w) > 2 and w not in _COMMON}
    best: dict[str, tuple[float, Work]] = {}
    keys: dict[str, str] = {}
    for works in found:
        for place, work in enumerate(works):
            if not _usable(work):
                continue
            title = " ".join(core.tokens(work.title))
            key = keys.get(work.doi or title) or keys.get(title) or title
            keys[title] = key
            if work.doi:
                keys[work.doi] = key
            in_title, in_text = set(core.tokens(work.title)), set(core.tokens(work.abstract))
            cover = len(wanted & in_title) + 0.5 * len((wanted & in_text) - in_title)
            if cover < 0.6 * len(wanted) or len(wanted & in_title) < 0.4 * len(wanted):
                continue   # shares a word or two with the question, but is about something else
            score = cover / max(1, len(wanted)) + 0.3 / (place + 1) + (0.1 if work.abstract else 0)
            known = best.get(key)
            if known:
                # The same paper from two indexes: keep the fuller record, with whatever the other adds.
                a, b = (known[1], work) if len(known[1].abstract) >= len(work.abstract) else (work, known[1])
                work = replace(a, doi=a.doi or b.doi, url=a.url or b.url, container=a.container or b.container,
                               volume=a.volume or b.volume, issue=a.issue or b.issue, pages=a.pages or b.pages,
                               cited_by=max(a.cited_by, b.cited_by))
                score = max(score, known[0]) + 0.1
            best[key] = (score, work)
    ranked = sorted(best.values(), key=lambda item: -item[0])
    return [work for _, work in ranked[:limit]]


async def search(query: str, limit: int = 8, since: int = 0, books: bool = False) -> tuple[list[Work], list[str]]:
    """Works about ``query``, and the indexes that did not answer. Raises UnreachableError when none did."""
    indexes: dict[str, _Index] = {"DOAJ": _doaj, "Crossref": _crossref, "DataCite": _datacite}
    if books:
        indexes = {"Open Library": _openlibrary, "Crossref": _crossref}
    rows = max(8, limit * 2)
    tasks = {asyncio.ensure_future(index(query, rows, since, False)): name for name, index in indexes.items()}
    waited = 0.0
    found: list[list[Work]] = []
    while tasks:
        done, _ = await asyncio.wait(tasks, timeout=_SEARCH_SOON if not waited else _SEARCH_DEADLINE - waited)
        waited += _SEARCH_SOON
        found = [t.result() for t in tasks if t.done() and not t.exception()]
        if len(done) == len(tasks) or waited > _SEARCH_SOON or len(_merge(found, query, limit)) >= limit:
            break
    silent = [name for task, name in tasks.items() if not task.done() or task.exception()]
    for task in tasks:
        if not task.done():
            task.cancel()
    works = _merge(found, query, limit)
    if len(works) < limit and not books:
        # Its free daily budget is small, so it is asked only when the others leave a gap.
        try:
            found.append(await asyncio.wait_for(_openalex(query, rows, since, False), _LOOKUP_TIMEOUT))
            works = _merge(found, query, limit)
        except (_net.NetError, TimeoutError) as exc:
            logger.info(f"[scholar] OpenAlex: {exc}")
            silent.append("OpenAlex")
    if not found:
        raise UnreachableError(f"tidak ada indeks yang menjawab ({', '.join(silent)})")
    return works, silent


# ─── checking one reference ───────────────────────────────────────────


async def lookup_doi(doi: str) -> Work | None:
    """The work behind a DOI; None when doi.org does not know it. Raises UnreachableError when it cannot be told."""
    path = quote(doi, safe="/:;()._-")

    async def registered() -> bool:
        try:
            await _net.get_json("doi.org", f"/api/handles/{path}", timeout=_LOOKUP_TIMEOUT)
        except _net.NetError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    async def described(host: str, where: str, read: Callable[[Any], Work]) -> Work | None:
        try:
            return read(await _net.get_json(host, where, timeout=_LOOKUP_TIMEOUT))
        except _net.NetError as exc:
            if exc.status == 404:
                return None
            raise

    exists, crossref = await asyncio.gather(
        registered(), described("api.crossref.org", f"/works/{quote(doi, safe='')}", lambda d: _from_crossref(d["message"])),
        return_exceptions=True)
    if exists is False:
        return None
    if isinstance(crossref, Work):
        return crossref
    if isinstance(exists, BaseException):
        raise UnreachableError(str(exists))
    with suppress(_net.NetError):
        work = await described("api.datacite.org", f"/dois/{path}", lambda d: _from_datacite(d["data"]))
        if work:
            return work
    if isinstance(crossref, BaseException):
        raise UnreachableError(str(crossref))
    return Work(title="", doi=doi, source="doi.org")   # registered elsewhere (mEDRA, KISTI ...): it exists, no more is known


_ORDER = ("same", "wrong", "near", "other")


async def find_entry(entry: rust_core.ReferenceEntry) -> tuple[str, Work | None, list[str]]:
    """(verdict, work, what is wrong) for a reference without a DOI: the first index that has the same work settles it.

    One paper can be registered several times (preprint, proceedings, reprint), so a year counts as wrong only
    when no version of the work has it."""
    title = entry.title or " ".join(entry.raw.split())[:200]
    people = rust_core.core().references.tokens(entry.authors[0]) if entry.authors else []
    who = max(people, key=len, default="")
    seen: list[tuple[str, Work, list[str]]] = []
    answered: set[str] = set()

    async def named(name: str, job: Awaitable[list[Work]]) -> list[Work]:
        works = await job
        answered.add(name)
        return works

    async def ask(jobs: dict[str, Awaitable[list[Work]]]) -> Work | None:
        tasks = [asyncio.ensure_future(named(name, job)) for name, job in jobs.items()]
        try:
            for done in asyncio.as_completed(tasks, timeout=_SETTLE_TIMEOUT):
                try:
                    works = await done
                except (_net.NetError, KeyError, TypeError, ValueError) as exc:
                    logger.info(f"[scholar] lookup: {exc}")
                    continue
                for work in works:
                    verdict, why = work.judge(entry)
                    if verdict == "same":
                        return work
                    seen.append((verdict, work, why))
        except TimeoutError:
            logger.info("[scholar] lookup: an index took too long")
        finally:
            for task in tasks:
                task.cancel()
        return None

    same = await ask({"crossref": _crossref(f"{title} {who}".strip(), 6, 0, False), "doaj": _doaj(title, 5, 0, True),
                      "datacite": _datacite(title, 5, 0, True, who), "books": _openlibrary(title, 5, 0, True, who)})
    if same is None:
        # Its free daily budget is small, so it only breaks what the others leave open.
        same = await ask({"openalex": _openalex(f"{title} {who}".strip(), 5, 0, False)})
    if same is not None:
        return "same", same, []
    wrong = [item for item in seen if item[0] == "wrong"]
    if wrong:
        years = sorted({y for _, work, _ in wrong for y in work.years})
        _, work, why = wrong[0]
        if len(why) == 1 and why[0].startswith("tahun"):
            why = [f"tahun tertulis {entry.year}, yang terdaftar {' atau '.join(years)}"]
        return "wrong", work, why
    # "Not found" needs the indexes that would have had it: OpenAlex holds Crossref's articles too, books are elsewhere.
    article = re.search(r"(?i)\b(?:jurnal|journal|prosiding|proceedings|vol)\b|\d+\s*\(\d+\)", entry.raw) is not None
    if not answered & {"crossref", "openalex"} or not (article or "books" in answered):
        raise UnreachableError("sebagian indeks tidak menjawab")
    near = next((item for item in seen if item[0] == "near"), None)
    return ("near", near[1], []) if near else ("other", None, [])


# ─── links ────────────────────────────────────────────────────────────

_GONE = re.compile(r"not found$|\bgone$")


async def page_state(url: str, title: str = "") -> tuple[str, str]:
    """("ok" | "dead" | "unknown", why). With ``title``, "other" means the page opens but does not have it."""
    page = None
    try:
        if title:
            page = await asyncio.wait_for(web_reader.fetch_page(url), _LOOKUP_TIMEOUT)
        else:
            await asyncio.wait_for(web_reader.probe(url), _LOOKUP_TIMEOUT)
    except TimeoutError:
        return "unknown", "tidak menjawab tepat waktu"
    except web_reader.PageUnavailableError as exc:
        why = str(exc)
        if _GONE.search(why):
            return "dead", "halamannya tidak ada (404)"
        if why.startswith("Could not find ") and await _no_such_host(url):
            return "dead", "alamat situsnya tidak terdaftar"
        # A refusal, a login, a bot check or a file that is not text: the address is there.
        return "unknown", why
    if page and not _mentions(f"{page.title}\n{page.text}", title):
        return "other", "halaman itu tidak memuat judul tersebut"
    return "ok", ""


def _mentions(text: str, title: str) -> bool:
    core = rust_core.core().references
    return " ".join(core.tokens(title)) in " ".join(core.tokens(text))


async def _no_such_host(url: str) -> bool:
    """Asked over HTTPS too: this network's DNS hides some sites that exist. False when nobody can be asked."""
    host = urlparse(url).hostname or ""
    return await resolve_public("doi.org") is not None and await resolve_public(host) is None


__all__ = ["UnreachableError", "Work", "find_entry", "lookup_doi", "page_state", "search"]
