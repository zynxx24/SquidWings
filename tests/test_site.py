"""The public site (site/public): every page a search engine reads is complete, consistent, and on one domain.

Moving to another host means changing the domain in one go; these tests fail when one place is left behind.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
PUBLIC = SITE / "public"
# Each Indonesian page and its English twin: the hreflang pairs, the sitemap and the language links follow this.
PAIRS = {"/": "/en/", "/cara-pasang/": "/en/install/", "/cara-pakai/": "/en/usage/",
         # topic pages: what people search for, each answered plainly with SquidWings as the example
         "/agent-ai/": "/en/ai-agent/", "/harness-ai/": "/en/agent-harness/", "/ai-murah/": "/en/cheap-ai/",
         "/alternatif-claude-code/": "/en/claude-code-alternative/", "/ai-lokal/": "/en/local-ai/"}
TOPICS = {path for pair in list(PAIRS.items())[3:] for path in pair}
PAGES = {path: PUBLIC / path.strip("/") / "index.html" for pair in PAIRS.items() for path in pair}
HOME_GRAPH = {"WebSite", "SoftwareApplication", "SoftwareSourceCode"}
GUIDE_GRAPH = {"TechArticle", "BreadcrumbList"}


class Page(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.links: list[dict[str, str]] = []
        self.ids: set[str] = set()
        self.hrefs: list[str] = []
        self.srcs: list[str] = []
        self.ld: list[str] = []
        self.lang = ""
        self.h1 = 0
        self.title = ""
        self.imgs_without_alt = 0
        self.imgs_without_size = 0
        self._in: str = ""
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "meta":
            key = a.get("name") or a.get("property")
            if key:
                self.meta[key] = a.get("content", "")
        elif tag == "link":
            self.links.append(a)
            self.srcs.append(a.get("href", ""))
        elif tag == "a":
            self.hrefs.append(a.get("href", ""))
        elif tag == "script":
            if a.get("type") == "application/ld+json":
                self._in = "ld"
            elif a.get("src"):
                self.srcs.append(a["src"])
        elif tag == "img":
            self.srcs.append(a.get("src", ""))
            self.srcs.extend(part.split()[0] for part in a.get("srcset", "").split(",") if part.strip())
            self.imgs_without_alt += not a.get("alt")
            self.imgs_without_size += not (a.get("width") and a.get("height"))   # sizes keep the layout still
        elif tag == "h1":
            self.h1 += 1
        elif tag == "title":
            self._in = "title"

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "title"}:
            self._in = ""

    def handle_data(self, data: str) -> None:
        if self._in == "ld":
            self.ld.append(data)
        elif self._in == "title":
            self.title += data


def page(path: str) -> Page:
    return Page(PAGES[path].read_text(encoding="utf-8"))


def canonical(p: Page) -> str:
    return next(link["href"] for link in p.links if link.get("rel") == "canonical")


def domain() -> str:
    return "https://" + urlparse(canonical(page("/"))).netloc


def twins(path: str) -> tuple[str, str]:
    """(Indonesian path, English path) of the pair a page belongs to."""
    return next((id_path, en_path) for id_path, en_path in PAIRS.items() if path in (id_path, en_path))


@pytest.mark.parametrize("path", list(PAGES))
def test_every_page_has_what_search_engines_and_link_previews_read(path: str) -> None:
    p = page(path)
    id_path, en_path = twins(path)
    assert p.lang == ("id" if path == id_path else "en")
    assert p.h1 == 1 and p.imgs_without_alt == 0 and p.imgs_without_size == 0
    assert 30 <= len(p.title) <= 60, p.title
    description = p.meta["description"]
    assert 110 <= len(description) <= 160, len(description)
    assert canonical(p) == domain() + path
    alternates = {link["hreflang"]: link["href"] for link in p.links if link.get("rel") == "alternate"}
    assert alternates == {"id": domain() + id_path, "en": domain() + en_path, "x-default": domain() + id_path}
    for key in ("og:title", "og:description", "og:url", "og:image", "og:image:alt", "twitter:card", "twitter:image"):
        assert p.meta.get(key), key
    assert p.meta["og:url"] == canonical(p) and p.meta["og:title"] == p.title
    assert p.meta["og:description"] == description == p.meta["twitter:description"]
    assert "noindex" not in p.meta.get("robots", "")
    assert p.meta["og:image"] == domain() + ("/og-id.png" if p.lang == "id" else "/og-en.png")
    graph = json.loads("".join(p.ld))["@graph"]
    if path in {"/", "/en/"}:
        assert {node["@type"] for node in graph} == HOME_GRAPH
    else:
        assert {node["@type"] for node in graph} == GUIDE_GRAPH | ({"FAQPage"} if path in TOPICS else set())
        crumbs = next(node for node in graph if node["@type"] == "BreadcrumbList")["itemListElement"]
        assert crumbs[-1]["item"] == canonical(p) and crumbs[0]["item"] == domain() + ("/" if p.lang == "id" else "/en/")


def test_every_page_has_its_own_title_and_description() -> None:
    pages = [page(path) for path in PAGES]
    assert len({p.title for p in pages}) == len({p.meta["description"] for p in pages}) == len(PAGES)


def test_one_domain_everywhere() -> None:
    """Every absolute link to the site itself uses the canonical domain (pages, sitemap, robots)."""
    files = [*PAGES.values(), PUBLIC / "sitemap.xml", PUBLIC / "robots.txt", PUBLIC / ".well-known" / "security.txt"]
    own = re.compile(r"https://[a-z0-9.-]+\.[a-z]{2,}(?=/)")
    for file in files:
        for found in own.findall(file.read_text(encoding="utf-8")):
            host = urlparse(found).netloc
            if host.endswith(("github.com", "schema.org", "gnu.org", "openai.com", "openrouter.ai", "groq.com",
                              "sitemaps.org", "w3.org", "go.dev", "rustup.rs", "ollama.com")):
                continue
            assert found == domain(), f"{file.name}: {found}"


def test_the_sitemap_lists_exactly_the_pages_and_robots_points_at_it() -> None:
    tree = ElementTree.parse(PUBLIC / "sitemap.xml")
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    assert sorted(loc.text or "" for loc in tree.findall(".//s:loc", ns)) == sorted(domain() + path for path in PAGES)
    robots = (PUBLIC / "robots.txt").read_text(encoding="utf-8")
    assert f"Sitemap: {domain()}/sitemap.xml" in robots and "Disallow: /\n" not in robots


def test_links_and_files_on_the_pages_exist() -> None:
    for path in PAGES:
        p = page(path)
        for href in p.hrefs:
            if href.startswith("#"):
                assert href[1:] in p.ids, f"{path}: {href}"
            elif href.startswith("/") and not href.startswith("//"):
                target, _, anchor = href.partition("#")
                assert target in PAGES or (PUBLIC / target.lstrip("/")).exists(), f"{path}: {href}"
                if anchor:
                    assert anchor in page(target).ids, f"{path}: {href}"
        for src in p.srcs:
            if src.startswith("/"):
                assert (PUBLIC / src.lstrip("/")).is_file(), f"{path}: {src}"
    for name in ("favicon.ico", "favicon.svg", "apple-touch-icon.png", "og-id.png", "og-en.png", "404.html"):
        assert (PUBLIC / name).is_file(), name


def test_pages_stay_light() -> None:
    """A page and its pictures stay small: fast on a phone, and cheap on any host that counts transfer."""
    for path, file in PAGES.items():
        p = page(path)
        weight = file.stat().st_size + sum((PUBLIC / s.lstrip("/")).stat().st_size for s in p.srcs if s.startswith("/"))
        assert weight < 400_000, f"{path}: {weight} bytes"


def test_security_txt_names_a_private_contact_and_has_not_expired() -> None:
    fields = dict(line.split(": ", 1) for line in (PUBLIC / ".well-known" / "security.txt").read_text(encoding="utf-8").splitlines()
                  if line and not line.startswith("#"))
    assert fields["Contact"].startswith("https://") and fields["Canonical"] == domain() + "/.well-known/security.txt"
    assert datetime.fromisoformat(fields["Expires"].replace("Z", "+00:00")) > datetime.now(UTC)


def test_the_indexnow_key_is_served_under_its_own_name() -> None:
    keys = [f for f in PUBLIC.glob("*.txt") if f.name != "robots.txt"]
    assert len(keys) == 1 and re.fullmatch(r"[0-9a-f]{32}", keys[0].stem)
    assert keys[0].read_text(encoding="utf-8") == keys[0].stem


def test_copy_has_no_em_dashes_and_fonts_stay_local() -> None:
    for file in [*PUBLIC.rglob("*.html"), PUBLIC / "style.css", PUBLIC / "site.js", SITE / "README.md"]:
        text = file.read_text(encoding="utf-8")
        assert "—" not in text, file
        assert "fonts.googleapis.com" not in text and "fonts.gstatic.com" not in text, file


def headers_for(path: str) -> dict[str, str]:
    """The headers public/_headers gives a path on Cloudflare Pages: every rule whose pattern matches, in order."""
    found: dict[str, str] = {}
    pattern = ""
    for line in (PUBLIC / "_headers").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if not line.startswith(" "):
            pattern = line.strip()
        elif re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), path):
            key, _, value = line.strip().partition(": ")
            found[key] = value
    return found


def test_cloudflare_pages_sends_the_security_headers_on_every_page() -> None:
    for path in [*PAGES, "/404.html", "/style.css"]:
        headers = headers_for(path)
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"], path
        assert "'unsafe-inline'" not in headers["Content-Security-Policy"], path
        assert {"Strict-Transport-Security", "X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options",
                "Permissions-Policy", "X-Permitted-Cross-Domain-Policies"} <= set(headers), path
    assert headers_for("/fonts/ibm-plex-mono-700.woff2")["Cache-Control"].endswith("immutable")
    assert "max-age" in headers_for("/shots/web-riset-hp.webp")["Cache-Control"]
    rules = (PUBLIC / "_headers").read_text(encoding="utf-8")
    assert "https://:version.:project.pages.dev/*\n  X-Robots-Tag: noindex" in rules   # per-deploy previews


def test_the_uptime_check_watches_every_page_by_its_title() -> None:
    """.github/workflows/site-uptime.yml runs every hour: each page is on its list, matched by the start of its title."""
    import yaml

    workflow = SITE.parent / ".github" / "workflows" / "site-uptime.yml"
    script = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["check"]["steps"][0]["run"]
    watched = dict(re.findall(r"^check (\S+) '([^']+)'$", script, flags=re.MULTILINE))
    assert set(PAGES) <= set(watched)
    for path in PAGES:
        assert ("<title>" + page(path).title).startswith(watched[path]), path


@pytest.mark.parametrize("path", sorted(TOPICS))
def test_a_topic_page_marks_up_only_the_questions_it_shows(path: str) -> None:
    """FAQPage data must match the visible questions word for word, and every topic links to all the others."""
    html = PAGES[path].read_text(encoding="utf-8")
    faq = next(node for node in json.loads("".join(page(path).ld))["@graph"] if node["@type"] == "FAQPage")
    shown = [re.sub(r"<[^>]+>", "", q) for q in re.findall(r"<summary>(.*?)</summary>", html)]
    assert [q["name"] for q in faq["mainEntity"]] == shown and len(shown) >= 3
    same_lang = {p for p in TOPICS if p.startswith("/en/") == path.startswith("/en/")} - {path}
    article = html[html.index("<article>"):html.index("</article>")]
    assert all(f'href="{other}"' in article for other in same_lang), path


def test_home_and_every_footer_link_the_topic_pages() -> None:
    for path, file in PAGES.items():
        html = file.read_text(encoding="utf-8")
        foot = html[html.index('<footer class="foot">'):]
        lang_topics = {p for p in TOPICS if p.startswith("/en/") == path.startswith("/en/")}
        assert all(f'href="{topic}"' in foot for topic in lang_topics), path
    for home in ("/", "/en/"):
        html = PAGES[home].read_text(encoding="utf-8")
        main = html[html.index("<main"):html.index("</main>")]
        assert all(f'href="{t}"' in main for t in TOPICS if t.startswith("/en/") == (home == "/en/")), home


def test_the_search_console_proof_stays_and_is_served_at_its_exact_address() -> None:
    """Google checks the file again now and then: without it the Search Console property loses its verification.
    Pages answers a .html address with a 308 to the address without it, so _redirects serves this one as is."""
    proof = PUBLIC / "google883e5530b2a11ed9.html"
    assert proof.read_text(encoding="utf-8") == "google-site-verification: google883e5530b2a11ed9.html"
    rules = (PUBLIC / "_redirects").read_text(encoding="utf-8").splitlines()
    assert "/google883e5530b2a11ed9.html /google883e5530b2a11ed9 200" in rules
