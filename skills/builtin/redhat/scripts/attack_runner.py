#!/usr/bin/env python3
"""Dynamic self-attack runner for the redhat skill.

Attacks an app you own with the modern playbook: classic OWASP plus the bypasses
and recon tricks that AI agents and bot farms actually run today. Stdlib only, no
destructive payloads, no DoS. Only use against a target you own.

Classes covered:
  Recon          api_discovery, js_secret_scrape, user_enum, timing_oracle
  Infra          dotfiles, security_headers, cookie_flags, cors, debug_leak,
                 http_methods, admin_unauth
  Injection      sqli, xss, cmd_injection, path_traversal, ssti, open_redirect, ssrf
  Modern         jwt_weak, graphql_abuse, proto_pollution, cache_poisoning,
                 host_header, mass_assignment
  Authz/Bots     missing_auth, idor, rate_limit, brute_force

  python3 attack_runner.py --target http://127.0.0.1:8080 \\
      [--source /path/to/app] [--endpoints endpoints.txt] \\
      [--auth-a 'Bearer tokA'] [--auth-b 'Bearer tokB'] \\
      [--out security/findings.json] [--md security/findings.md] \\
      [--only class1,class2] [--skip class1,class2] [--rounds 1]

See references/attack-procedure.md for the runbook and
references/modern-attackers.md for who is attacking today.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import socket
import ssl
import statistics
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

UA = "redhat-skill/1.0 (authorised self-test)"
DEFAULT_TIMEOUT = 6
INTER_REQUEST_DELAY = 0.04
SEVERITIES = ("critical", "high", "medium", "low", "info")
_RANK = {s: i for i, s in enumerate(SEVERITIES)}
STATUSES = ("CONFIRMED", "LEAD", "PASS", "SKIP", "ERROR")

PROBE_MARK = "redhat_xss_" + "".join(random.choices(string.ascii_lowercase, k=6))


# --- HTTP primitives --------------------------------------------------------

@dataclass
class Resp:
    status: int
    headers: dict[str, str]
    body: bytes
    elapsed: float
    url: str
    error: str | None = None

    @property
    def text(self) -> str:
        try:
            return self.body.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return ""

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")


def _opener(allow_redirects: bool, cookie_jar: bool) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = []
    if cookie_jar:
        import http.cookiejar
        handlers.append(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    if not allow_redirects:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a: Any, **kw: Any) -> None:  # type: ignore[override]
                return None
        handlers.append(NoRedirect())
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # scanning local/dev targets with self-signed certs
    handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def http(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    allow_redirects: bool = False,
) -> Resp:
    """Single HTTP request with timing. Never raises; always returns a Resp."""
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    body: bytes | None
    if isinstance(data, str):
        body = data.encode("utf-8")
    else:
        body = data
    req = urllib.request.Request(url, data=body, method=method.upper(), headers=h)
    t0 = time.perf_counter()
    try:
        with _opener(allow_redirects, cookie_jar=False).open(req, timeout=timeout) as resp:
            raw = resp.read(4_000_000)
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return Resp(resp.status, hdrs, raw, time.perf_counter() - t0, url)
    except urllib.error.HTTPError as e:
        raw = b""
        try:
            raw = e.read(4_000_000)
        except Exception:  # noqa: BLE001
            pass
        hdrs = {k.lower(): v for k, v in (e.headers or {}).items()}
        return Resp(e.code, hdrs, raw, time.perf_counter() - t0, url, str(e))
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError, ValueError) as e:
        return Resp(0, {}, b"", time.perf_counter() - t0, url, str(e))
    finally:
        time.sleep(INTER_REQUEST_DELAY)


def baseline_timing(method: str, url: str, headers: dict[str, str] | None = None,
                    data: bytes | str | None = None, samples: int = 3) -> float:
    xs: list[float] = []
    for _ in range(samples):
        r = http(method, url, headers=headers, data=data)
        xs.append(r.elapsed)
    return statistics.median(xs)


# --- Finding model ----------------------------------------------------------

@dataclass
class Finding:
    cls: str
    severity: str
    status: str
    target: str
    evidence: str
    recommendation: str
    rid: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def rid(cls: str, counter: list[int]) -> str:
    counter[0] += 1
    return f"redhat-{cls.lower().replace(' ', '-')}-{counter[0]:03d}"


# --- Endpoint discovery -----------------------------------------------------

COMMON_PATHS = (
    "/", "/admin", "/administrator", "/dashboard", "/login", "/register", "/signup",
    "/logout", "/account", "/profile", "/settings", "/users", "/api", "/api/v1",
    "/api/v2", "/api/users", "/api/me", "/api/admin", "/api/auth/login",
    "/api/auth/register", "/api/orders", "/api/products", "/graphql",
    "/api/graphql", "/graphiql", "/search", "/download", "/upload",
    "/files", "/static", "/public", "/health", "/status", "/metrics",
    "/swagger", "/swagger.json", "/openapi.json", "/api-docs", "/docs",
    "/.env", "/.env.local", "/.env.production", "/.git/config", "/.git/HEAD",
    "/.DS_Store", "/composer.json", "/composer.lock", "/package.json",
    "/package-lock.json", "/yarn.lock", "/wp-admin/", "/wp-login.php",
    "/phpinfo.php", "/info.php", "/server-status", "/actuator",
    "/actuator/env", "/actuator/health", "/config.php", "/web.config",
    "/robots.txt", "/sitemap.xml", "/.well-known/security.txt",
)

ROUTE_RX = re.compile(
    # Flask/FastAPI/Django/Starlette/Express/Laravel/Rails common
    r"""@(?:app|router|api|bp)\.(?:get|post|put|patch|delete)\(\s*["']([^"']+)["']"""
    r"""|Route::(?:get|post|put|patch|delete|match|any)\(\s*["']([^"']+)["']"""
    r"""|path\(\s*["']([^"']+)["']"""
    r"""|re_path\(\s*["']([^"']+)["']"""
    r"""|router?\.(?:get|post|put|patch|delete)\(\s*["']([^"']+)["']"""
    r"""|app\.(?:get|post|put|patch|delete)\(\s*["']([^"']+)["']"""
    r"""|map\(\s*["']([^"']+)["']"""
    r"""|url\(\s*["']\^?([^"'$]+)["']""",
    re.IGNORECASE,
)


def discover_from_source(source: Path) -> set[str]:
    out: set[str] = set()
    for p in source.rglob("*"):
        if any(part in {".git", "node_modules", ".venv", "venv", "vendor",
                        "__pycache__", "dist", "build"} for part in p.parts):
            continue
        if not p.is_file() or p.stat().st_size > 1_000_000:
            continue
        if p.suffix.lower() not in {".py", ".js", ".ts", ".php", ".rb", ".go"}:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in ROUTE_RX.finditer(txt):
            path = next((g for g in m.groups() if g), None)
            if not path:
                continue
            path = re.sub(r"<[^>]+>|:\w+|\{[^}]+\}|\(\?P<[^>]+>[^)]+\)", "1", path)
            if not path.startswith("/"):
                path = "/" + path
            if len(path) < 128:
                out.add(path.split("?")[0])
    return out


def crawl_homepage(target: str) -> set[str]:
    out: set[str] = set()
    r = http("GET", target, allow_redirects=True)
    if r.status < 200 or r.status >= 400:
        return out
    base = urllib.parse.urlparse(target)
    for m in re.finditer(r"""href=["']([^"']+)["']|action=["']([^"']+)["']""", r.text, re.IGNORECASE):
        raw = m.group(1) or m.group(2)
        if not raw or raw.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        u = urllib.parse.urlparse(raw)
        if u.netloc and u.netloc != base.netloc:
            continue
        path = u.path or "/"
        if len(path) < 128:
            out.add(path.split("?")[0])
        if len(out) >= 30:
            break
    return out


# --- Attack classes ---------------------------------------------------------
# Each test receives a Context and yields Finding objects.

@dataclass
class Context:
    target: str                           # http://127.0.0.1:8080 (no trailing slash)
    source: Path | None
    endpoints: list[str]
    auth_a: str | None
    auth_b: str | None
    counter: list[int] = field(default_factory=lambda: [0])
    verbose: bool = False

    def url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return self.target.rstrip("/") + ("/" + path.lstrip("/"))


def _fnd(ctx: Context, cls: str, sev: str, status: str, target: str,
         evidence: str, rec: str) -> Finding:
    return Finding(cls=cls, severity=sev, status=status, target=target,
                   evidence=evidence[:1200], recommendation=rec,
                   rid=rid(cls, ctx.counter))


def test_dotfiles(ctx: Context) -> Iterable[Finding]:
    hits = (
        ("/.env", "high", "Environment file (.env) exposed."),
        ("/.env.local", "high", "Local env file exposed."),
        ("/.env.production", "high", "Production env file exposed."),
        ("/.git/config", "high", "Git repo (.git/config) exposed - full source recoverable."),
        ("/.git/HEAD", "high", "Git repo (.git/HEAD) exposed."),
        ("/.DS_Store", "low", ".DS_Store exposed, leaks directory names."),
        ("/composer.json", "low", "composer.json exposed."),
        ("/composer.lock", "medium", "composer.lock exposed, enumerates package versions."),
        ("/package-lock.json", "low", "package-lock.json exposed, enumerates package versions."),
        ("/web.config", "medium", "web.config exposed."),
        ("/phpinfo.php", "high", "phpinfo page reachable - leaks full environment."),
        ("/.git/logs/HEAD", "high", "Git log exposed."),
    )
    for path, sev, msg in hits:
        r = http("GET", ctx.url(path))
        if r.status == 200 and len(r.body) > 0 and not _looks_like_html_fallback(r.text):
            yield _fnd(ctx, "dotfiles", sev, "CONFIRMED", f"GET {path}",
                       f"status={r.status}, {msg} First bytes: {r.text[:120]!r}",
                       "Block dotfiles and VCS folders at the web server/CDN layer. "
                       "Never ship .env; load secrets from the environment.")


def _looks_like_html_fallback(text: str) -> bool:
    t = text.lstrip()[:200].lower()
    return t.startswith("<!doctype html") or t.startswith("<html")


def test_security_headers(ctx: Context) -> Iterable[Finding]:
    r = http("GET", ctx.url("/"), allow_redirects=True)
    if r.status == 0:
        yield _fnd(ctx, "security_headers", "info", "SKIP", "GET /",
                   f"No response: {r.error}", "Start the app and retry.")
        return
    required = {
        "content-security-policy": ("high", "CSP missing: no defence against XSS exfiltration."),
        "x-content-type-options": ("medium", "X-Content-Type-Options missing: MIME-sniffing possible."),
        "referrer-policy": ("low", "Referrer-Policy missing: full URLs leak via Referer."),
        "strict-transport-security": ("medium", "HSTS missing on HTTPS."),
        "permissions-policy": ("low", "Permissions-Policy missing."),
    }
    is_https = ctx.target.startswith("https://")
    for h, (sev, msg) in required.items():
        if h == "strict-transport-security" and not is_https:
            continue
        if not r.header(h):
            yield _fnd(ctx, "security_headers", sev, "CONFIRMED", "GET /",
                       msg, f"Set {h} on every response from the web layer.")
    if "x-powered-by" in r.headers or r.header("server").split("/")[0] in {"nginx", "Apache", "gunicorn"}:
        yield _fnd(ctx, "security_headers", "info", "LEAD", "GET /",
                   f"Server banner present: Server={r.header('server')!r} "
                   f"X-Powered-By={r.header('x-powered-by')!r}",
                   "Strip X-Powered-By and reduce Server to a minimum.")
    if r.header("x-frame-options") == "" and "frame-ancestors" not in r.header("content-security-policy").lower():
        yield _fnd(ctx, "security_headers", "medium", "CONFIRMED", "GET /",
                   "No clickjacking defence: neither X-Frame-Options nor CSP frame-ancestors.",
                   "Set 'X-Frame-Options: DENY' or 'Content-Security-Policy: frame-ancestors none'.")


def test_cookie_flags(ctx: Context) -> Iterable[Finding]:
    r = http("GET", ctx.url("/"), allow_redirects=True)
    cookies = r.headers.get("set-cookie", "")
    if not cookies:
        return
    is_https = ctx.target.startswith("https://")
    for line in cookies.split("\n"):
        name = line.split("=", 1)[0].strip().lower()
        if any(x in name for x in ("session", "sid", "auth", "jwt", "token", "csrf", "xsrf")):
            low = line.lower()
            missing = []
            if "httponly" not in low:
                missing.append("HttpOnly")
            if "samesite" not in low:
                missing.append("SameSite")
            if is_https and "secure" not in low:
                missing.append("Secure")
            if missing:
                yield _fnd(ctx, "cookie_flags", "high", "CONFIRMED", "GET /",
                           f"Cookie '{name}' missing flags: {', '.join(missing)}. Raw: {line.strip()[:200]}",
                           "Set HttpOnly, Secure (TLS), SameSite=Lax or Strict on session cookies.")


def test_cors(ctx: Context) -> Iterable[Finding]:
    probe = "https://evil.test"
    r = http("GET", ctx.url("/"), headers={"Origin": probe})
    ao = r.header("access-control-allow-origin")
    ac = r.header("access-control-allow-credentials").lower()
    if ao == "*" and ac == "true":
        yield _fnd(ctx, "cors", "critical", "CONFIRMED", "GET / with Origin: evil.test",
                   f"ACAO=* with ACAC=true - any site reads authenticated responses.",
                   "Never return '*' with credentials. Use an explicit origin allowlist.")
    elif ao and ao != "*" and probe in ao:
        yield _fnd(ctx, "cors", "critical", "CONFIRMED", "GET / with Origin: evil.test",
                   f"ACAO reflects the attacker origin: {ao!r} (credentials={ac!r})",
                   "Do not reflect arbitrary Origins; validate against an allowlist.")
    elif ao == "null":
        yield _fnd(ctx, "cors", "high", "CONFIRMED", "GET / with Origin: evil.test",
                   f"ACAO=null can be triggered from sandboxed iframes to steal data.",
                   "Never return 'null' as ACAO.")


def test_debug_leak(ctx: Context) -> Iterable[Finding]:
    probes = (
        ("GET", "/" + "a" * 300, None),
        ("GET", "/nonexistent-" + PROBE_MARK, None),
        ("POST", "/api/login", b"{"),
        ("GET", "/?q[]=a&q[]=b&q=c", None),
    )
    needles = ("traceback (most recent call last)", "werkzeug", "stacktrace",
               "at line ", "fatal error:", "symfony\\component", "django version",
               "<title>debug", "debugger pin", "ruby on rails", "whoops\\exception")
    for method, path, body in probes:
        r = http(method, ctx.url(path), data=body,
                 headers={"Content-Type": "application/json"} if body else None)
        low = r.text.lower()[:4000]
        for needle in needles:
            if needle in low:
                yield _fnd(ctx, "debug_leak", "high", "CONFIRMED", f"{method} {path}",
                           f"Error response contains '{needle}'. Snippet: {r.text[:200]!r}",
                           "Disable DEBUG/debug in production. Return a generic error; log the detail server-side.")
                return


def test_http_methods(ctx: Context) -> Iterable[Finding]:
    seen: set[str] = set()
    for path in ("/", *ctx.endpoints[:10]):
        if path in seen:
            continue
        seen.add(path)
        r = http("OPTIONS", ctx.url(path))
        allow = r.header("allow") or r.header("access-control-allow-methods")
        if not allow:
            continue
        if any(m in allow.upper() for m in ("TRACE", "CONNECT")) and path == "/":
            yield _fnd(ctx, "http_methods", "low", "LEAD", f"OPTIONS {path}",
                       f"Allow: {allow}", "Disable TRACE/CONNECT; limit methods to what the route actually needs.")


def test_admin_unauth(ctx: Context) -> Iterable[Finding]:
    for path in ("/admin", "/dashboard", "/api/admin", "/api/users", "/actuator/env",
                 "/actuator", "/.well-known/env", "/wp-admin/", "/administrator"):
        r = http("GET", ctx.url(path), allow_redirects=False)
        if r.status == 200 and len(r.body) > 50 and _looks_sensitive(r.text):
            yield _fnd(ctx, "admin_unauth", "critical", "CONFIRMED", f"GET {path}",
                       f"200 OK without auth; body first 200: {r.text[:200]!r}",
                       "Gate admin and actuator routes behind real authorization; deny by default.")


def _looks_sensitive(text: str) -> bool:
    low = text.lower()[:4000]
    kw = ("user", "email", "password", "token", "role", "admin", "beans", "env",
          "actuator", "credential", "secret", "api_key", "jdbc", "database")
    return sum(1 for k in kw if k in low) >= 3


def test_sqli(ctx: Context) -> Iterable[Finding]:
    """Time-based + error-based SQL injection on endpoints with query params or /:id style."""
    probes_time = (
        "'; SELECT pg_sleep(4)--",
        "' OR SLEEP(4)-- ",
        "';WAITFOR DELAY '0:0:4'--",
        "' AND 1=(SELECT 1 FROM pg_sleep(4))--",
    )
    error_marks = ("sql syntax", "psqlexception", "mysql_fetch", "odbc", "sqlstate",
                   "pg::syntaxerror", "org.postgresql", "unterminated quoted string",
                   "quoted identifier", "ora-0", "syntax error at or near")
    tried = 0
    for ep in ctx.endpoints:
        if tried > 30:
            break
        url = ctx.url(ep)
        # 0) control: fetch baseline so we don't flag markers that are in the normal page
        baseline_resp = http("GET", url)
        baseline_lower = baseline_resp.text.lower()
        # 1) error-based: slip a quote
        r = http("GET", url + ("&" if "?" in url else "?") + "id='")
        for mark in error_marks:
            if mark in r.text.lower() and mark not in baseline_lower:
                yield _fnd(ctx, "sqli", "critical", "CONFIRMED", f"GET {ep}?id='",
                           f"DB error leaked: '{mark}' in response (not present in baseline).",
                           "Use parameterised queries (placeholders + values). Never concatenate SQL with input.")
                break
        # 2) time-based on id= or first path param
        base = baseline_timing("GET", url)
        for p in probes_time:
            payload = urllib.parse.quote(p)
            u = url + ("&" if "?" in url else "?") + f"id={payload}"
            r = http("GET", u, timeout=10)
            if r.elapsed - base > 3.0:
                yield _fnd(ctx, "sqli", "critical", "CONFIRMED", f"GET {ep}?id={p}",
                           f"Response took {r.elapsed:.2f}s vs baseline {base:.2f}s.",
                           "Parameterise every query. Review the handler reaching this parameter.")
                break
        tried += 1


def test_xss_reflected(ctx: Context) -> Iterable[Finding]:
    payload = f"<{PROBE_MARK}>"
    hit_paths: set[str] = set()
    for ep in ctx.endpoints:
        if ep in hit_paths:
            continue
        for param in ("q", "search", "name", "s", "query"):
            url = ctx.url(ep)
            u = url + ("&" if "?" in url else "?") + f"{param}=" + urllib.parse.quote(payload)
            r = http("GET", u)
            if payload in r.text:
                hit_paths.add(ep)
                yield _fnd(ctx, "xss", "high", "CONFIRMED", f"GET {ep}?{param}={payload}",
                           f"Payload reflected unescaped.",
                           "Context-encode output. Build DOM with textContent, not HTML strings.")
                break


def test_path_traversal(ctx: Context) -> Iterable[Finding]:
    probes = (
        "../../../../etc/passwd", "..%2f..%2f..%2fetc%2fpasswd",
        "....//....//etc/passwd", "%2e%2e/%2e%2e/etc/passwd",
        "/etc/passwd", "file:///etc/passwd",
    )
    for ep in ctx.endpoints[:30]:
        if not any(k in ep.lower() for k in ("download", "file", "image", "export", "report",
                                              "attach", "doc", "static", "asset")):
            continue
        for p in probes:
            u = ctx.url(ep) + ("&" if "?" in ep else "?") + "file=" + urllib.parse.quote(p)
            r = http("GET", u)
            if "root:x:" in r.text or "root:!" in r.text:
                yield _fnd(ctx, "path_traversal", "critical", "CONFIRMED", f"GET {ep}?file={p}",
                           f"/etc/passwd returned (first 120): {r.text[:120]!r}",
                           "Resolve the real path and confirm it stays inside the base directory. "
                           "Prefer mapping an id to a stored filename.")
                return


def test_open_redirect(ctx: Context) -> Iterable[Finding]:
    probes = ("https://evil.test/", "//evil.test/", "/\\evil.test/", "https:evil.test/")
    target_host = urllib.parse.urlparse(ctx.target).netloc
    for ep in ctx.endpoints:
        for param in ("next", "url", "redirect", "return", "returnTo", "continue", "redirect_uri", "goto"):
            u = ctx.url(ep) + ("&" if "?" in ep else "?") + f"{param}=" + urllib.parse.quote(probes[0])
            r = http("GET", u, allow_redirects=False)
            loc = r.header("location")
            if not (r.status in (301, 302, 303, 307, 308) and loc):
                continue
            # Only confirm when the *destination host* is the attacker's, not when it
            # merely appears inside the preserved query string.
            try:
                dest = urllib.parse.urlparse(loc if "://" in loc else "http://" + loc.lstrip("/"))
            except ValueError:
                continue
            dest_host = dest.netloc.lower()
            if "evil.test" in dest_host and dest_host != target_host:
                yield _fnd(ctx, "open_redirect", "medium", "CONFIRMED", f"GET {ep}?{param}=https://evil.test/",
                           f"Location: {loc} (destination host: {dest_host})",
                           "Only redirect to relative paths or an explicit host allowlist.")
                return


def test_ssrf(ctx: Context) -> Iterable[Finding]:
    probes = ("http://127.0.0.1:1/", "http://169.254.169.254/latest/meta-data/",
              "http://[::1]:1/", "http://localhost:2375/version")
    for ep in ctx.endpoints[:30]:
        if not any(k in ep.lower() for k in ("webhook", "fetch", "preview", "screenshot",
                                              "pdf", "import", "url", "proxy", "hook")):
            continue
        for p in probes:
            for param in ("url", "target", "host", "image", "link"):
                u = ctx.url(ep) + ("&" if "?" in ep else "?") + f"{param}=" + urllib.parse.quote(p)
                r = http("GET", u, timeout=4)
                if r.elapsed > 2.5 or "meta-data" in r.text.lower() or "instance-id" in r.text.lower():
                    yield _fnd(ctx, "ssrf", "high", "LEAD", f"GET {ep}?{param}={p}",
                               f"status={r.status}, elapsed={r.elapsed:.2f}s. Server may have reached {p}.",
                               "Allowlist destination hosts; block private/loopback/link-local ranges; "
                               "disable or re-validate redirects; never return raw fetched body.")
                    return


def test_cmd_injection(ctx: Context) -> Iterable[Finding]:
    probes = ("; sleep 4", "| sleep 4", "&& sleep 4", "`sleep 4`", "$(sleep 4)")
    for ep in ctx.endpoints[:20]:
        if not any(k in ep.lower() for k in ("ping", "lookup", "dns", "trace", "exec",
                                              "run", "cmd", "convert", "render")):
            continue
        base = baseline_timing("GET", ctx.url(ep))
        for p in probes:
            u = ctx.url(ep) + ("&" if "?" in ep else "?") + "host=example.com" + urllib.parse.quote(p)
            r = http("GET", u, timeout=10)
            if r.elapsed - base > 3.0:
                yield _fnd(ctx, "cmd_injection", "critical", "CONFIRMED", f"GET {ep} payload={p}",
                           f"Response took {r.elapsed:.2f}s vs baseline {base:.2f}s.",
                           "Avoid the shell. Call the program with an argument list and allowlist values.")
                return


def test_ssti(ctx: Context) -> Iterable[Finding]:
    # use arithmetic whose result is unlikely to appear in regular copy
    probes = (("{{7*191}}", "1337"), ("${7*191}", "1337"), ("<%= 7*191 %>", "1337"),
              ("{{7*'7'}}", "7777777"), ("#{7*191}", "1337"))
    for ep in ctx.endpoints[:20]:
        baseline = http("GET", ctx.url(ep)).text
        for payload, expected in probes:
            u = ctx.url(ep) + ("&" if "?" in ep else "?") + "name=" + urllib.parse.quote(payload)
            r = http("GET", u)
            if expected in r.text and expected not in baseline and payload not in r.text:
                yield _fnd(ctx, "ssti", "critical", "CONFIRMED", f"GET {ep}?name={payload}",
                           f"Template evaluated: expected {expected!r} appears in body but not in baseline.",
                           "Never build a template from input. Pass user data as context variables to a fixed template.")
                return


def test_host_header(ctx: Context) -> Iterable[Finding]:
    r1 = http("GET", ctx.url("/"))
    r2 = http("GET", ctx.url("/"), headers={"Host": "evil.test"})
    if r2.status == 200 and ("evil.test" in r2.text or "evil.test" in r2.header("location")):
        yield _fnd(ctx, "host_header", "high", "CONFIRMED", "GET / Host: evil.test",
                   f"App reflects attacker Host header into the response or redirect.",
                   "Validate the Host header against an allowlist; set absolute URLs from config, not Host.")
    # cache poisoning via X-Forwarded-Host
    r3 = http("GET", ctx.url("/"), headers={"X-Forwarded-Host": "evil.test"})
    if r3.status == 200 and "evil.test" in r3.text:
        yield _fnd(ctx, "cache_poisoning", "high", "CONFIRMED", "GET / X-Forwarded-Host: evil.test",
                   "App reflects X-Forwarded-Host without validation; if cached, attackers poison others.",
                   "Do not trust X-Forwarded-* without proxy allowlist; include it in the cache key or strip it.")


def test_jwt_weak(ctx: Context) -> Iterable[Finding]:
    tok = ctx.auth_a or ctx.auth_b
    if not tok or "." not in tok:
        return
    raw = tok.replace("Bearer ", "", 1).strip()
    parts = raw.split(".")
    if len(parts) != 3:
        return
    import base64

    def _b64d(s: str) -> bytes:
        s += "=" * (-len(s) % 4)
        try:
            return base64.urlsafe_b64decode(s)
        except Exception:  # noqa: BLE001
            return b""
    try:
        header = json.loads(_b64d(parts[0]) or b"{}")
        payload = json.loads(_b64d(parts[1]) or b"{}")
    except Exception:  # noqa: BLE001
        return
    alg = str(header.get("alg", "")).upper()
    if alg in ("NONE", ""):
        yield _fnd(ctx, "jwt_weak", "critical", "CONFIRMED", "JWT header",
                   f"alg=none - any token is accepted. Header: {header}",
                   "Pin the algorithm server-side; reject alg=none; verify signature.")
    if alg == "HS256":
        # try a short wordlist against the signature
        import hmac
        import hashlib
        signing_input = f"{parts[0]}.{parts[1]}".encode()
        want = _b64d(parts[2])
        for secret in ("secret", "password", "jwt", "key", "test", "123456",
                       "changeme", "supersecret", "secretkey", "yoursecret"):
            sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
            if hmac.compare_digest(sig, want):
                yield _fnd(ctx, "jwt_weak", "critical", "CONFIRMED", "JWT signature",
                           f"HS256 signed with a trivial secret: {secret!r}",
                           "Use a long random secret from the environment; rotate; prefer RS256/EdDSA.")
                return
    if payload.get("exp") and payload["exp"] - time.time() > 60 * 60 * 24 * 90:
        yield _fnd(ctx, "jwt_weak", "medium", "CONFIRMED", "JWT payload",
                   f"Token exp more than 90 days out.",
                   "Keep access tokens short (<= 1 hour); use refresh tokens.")


def test_graphql(ctx: Context) -> Iterable[Finding]:
    for path in ("/graphql", "/api/graphql", "/graphiql", "/v1/graphql"):
        u = ctx.url(path)
        # introspection probe
        q = '{"query":"{__schema{types{name fields{name}}}}"}'
        r = http("POST", u, data=q, headers={"Content-Type": "application/json"})
        if r.status == 200 and "__schema" in r.text and "types" in r.text:
            yield _fnd(ctx, "graphql_abuse", "high", "CONFIRMED", f"POST {path}",
                       "Introspection enabled: full schema is readable.",
                       "Disable introspection in production; serve the schema only to internal docs.")
        # batch brute hint
        batch = '[{"query":"{__typename}"}]'
        r = http("POST", u, data=batch, headers={"Content-Type": "application/json"})
        if r.status == 200 and "__typename" in r.text:
            yield _fnd(ctx, "graphql_abuse", "medium", "LEAD", f"POST {path}",
                       "Batched queries accepted - can be used to brute-force authentication at one HTTP req/sec.",
                       "Disable query batching or rate-limit per query, not per HTTP request.")


def test_proto_pollution(ctx: Context) -> Iterable[Finding]:
    for ep in ctx.endpoints[:30]:
        if "api" not in ep.lower():
            continue
        payload = json.dumps({"__proto__": {"polluted_" + PROBE_MARK: True}})
        r = http("POST", ctx.url(ep), data=payload.encode(),
                 headers={"Content-Type": "application/json"})
        if r.status < 500:
            # follow-up fetch of root and check if marker ends up anywhere
            r2 = http("GET", ctx.url("/"))
            if "polluted_" + PROBE_MARK in r2.text:
                yield _fnd(ctx, "proto_pollution", "high", "CONFIRMED", f"POST {ep} __proto__",
                           f"Polluted prototype appears in subsequent responses.",
                           "Reject __proto__/constructor keys; use Map or Object.create(null); upgrade lodash.")
                return


def test_api_discovery(ctx: Context) -> Iterable[Finding]:
    hits = []
    for path in ("/swagger.json", "/openapi.json", "/api-docs", "/docs", "/swagger-ui.html"):
        r = http("GET", ctx.url(path))
        if r.status == 200 and ("swagger" in r.text.lower() or "openapi" in r.text.lower()):
            hits.append(path)
    if hits:
        yield _fnd(ctx, "api_discovery", "low", "LEAD", f"GET {hits[0]}",
                   f"OpenAPI/Swagger reachable: {hits}",
                   "In production, serve API docs behind auth or disable them.")


def test_js_secret_scrape(ctx: Context) -> Iterable[Finding]:
    """Fetch index.html and all referenced .js bundles; grep for live-looking secrets."""
    r = http("GET", ctx.url("/"), allow_redirects=True)
    if r.status != 200:
        return
    scripts = set(re.findall(r"""<script[^>]+src=["']([^"']+)["']""", r.text, re.IGNORECASE))
    base = urllib.parse.urlparse(ctx.target)
    patterns = (
        ("AWS access key id", r"AKIA[0-9A-Z]{16}"),
        ("Google API key", r"AIza[0-9A-Za-z_\-]{35}"),
        ("Stripe live key", r"sk_live_[0-9a-zA-Z]{24,}"),
        ("Stripe publishable live", r"pk_live_[0-9a-zA-Z]{24,}"),
        ("Slack token", r"xox[baprs]-[0-9A-Za-z\-]{10,}"),
        ("GitHub token", r"ghp_[0-9A-Za-z]{36}|github_pat_[0-9A-Za-z_]{40,}"),
        ("OpenAI API key", r"sk-[A-Za-z0-9]{20,}"),
        ("Anthropic API key", r"sk-ant-[A-Za-z0-9\-]{20,}"),
        ("Private key", r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----"),
        ("JWT", r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    )
    checked = 0
    for src in list(scripts)[:20]:
        u = src if src.startswith(("http://", "https://")) else urllib.parse.urljoin(ctx.target + "/", src)
        pu = urllib.parse.urlparse(u)
        if pu.netloc and pu.netloc != base.netloc:
            continue
        rr = http("GET", u)
        if rr.status != 200 or not rr.body:
            continue
        checked += 1
        txt = rr.text
        for label, pat in patterns:
            for m in re.finditer(pat, txt):
                yield _fnd(ctx, "js_secret_scrape", "critical", "CONFIRMED", f"GET {u}",
                           f"{label} in JS bundle: {m.group(0)[:16]}...",
                           "Never ship secrets to the browser. Move to a server-only env; rotate immediately.")
    if checked == 0 and scripts:
        yield _fnd(ctx, "js_secret_scrape", "info", "SKIP", "GET /",
                   "No same-origin JS bundles fetched.", "Check manually with the browser devtools.")


def test_missing_auth(ctx: Context) -> Iterable[Finding]:
    """Hit API-like paths with NO auth and see what returns data."""
    for ep in ctx.endpoints[:40]:
        if not any(k in ep.lower() for k in ("api", "admin", "user", "order", "account",
                                              "invoice", "report", "me", "profile", "transaction")):
            continue
        r = http("GET", ctx.url(ep))
        if r.status == 200 and len(r.body) > 50:
            ct = r.header("content-type")
            if "json" in ct and _looks_like_record(r.text):
                yield _fnd(ctx, "missing_auth", "critical", "CONFIRMED", f"GET {ep}",
                           f"Returns JSON records without auth. First 200: {r.text[:200]!r}",
                           "Deny by default. Every data-returning handler must verify auth and ownership.")


def _looks_like_record(text: str) -> bool:
    low = text.lower()[:4000]
    keys = ("email", "id", "name", "created_at", "updated_at", "user", "role")
    return sum(1 for k in keys if f'"{k}"' in low) >= 2


def test_idor(ctx: Context) -> Iterable[Finding]:
    if not (ctx.auth_a and ctx.auth_b):
        yield _fnd(ctx, "idor", "info", "SKIP", "n/a",
                   "No --auth-a and --auth-b provided; IDOR needs two accounts.",
                   "Register two users and pass their bearer tokens with --auth-a and --auth-b.")
        return
    # Pull A's resources by hitting listing endpoints with auth A
    discovered: list[tuple[str, str]] = []
    for ep in ctx.endpoints[:40]:
        if not any(k in ep.lower() for k in ("api/", "orders", "invoices", "documents",
                                              "notes", "posts", "comments", "tickets")):
            continue
        r = http("GET", ctx.url(ep), headers={"Authorization": ctx.auth_a})
        if r.status == 200:
            for m in re.finditer(r'"id"\s*:\s*"?(\w{3,40})"?', r.text):
                discovered.append((ep, m.group(1)))
                if len(discovered) >= 6:
                    break
        if len(discovered) >= 6:
            break
    if not discovered:
        yield _fnd(ctx, "idor", "info", "SKIP", "n/a",
                   "Could not find any 'id' field as user A to try as user B.",
                   "Point --endpoints at a listing route and retry.")
        return
    confirmed = 0
    for ep, obj_id in discovered:
        candidates = [
            ep.rstrip("/") + "/" + obj_id,
            ep + ("&" if "?" in ep else "?") + f"id={obj_id}",
        ]
        for u in candidates:
            r = http("GET", ctx.url(u), headers={"Authorization": ctx.auth_b})
            if r.status == 200 and obj_id in r.text:
                yield _fnd(ctx, "idor", "critical", "CONFIRMED", f"GET {u} as user B",
                           f"User B read user A's object {obj_id}.",
                           "On every record access, check ownership (where owner_id = current_user) "
                           "not just authentication. Centralise authorization and deny by default.")
                confirmed += 1
                break
        if confirmed >= 3:
            return


def test_mass_assignment(ctx: Context) -> Iterable[Finding]:
    if not ctx.auth_a:
        return
    payload = json.dumps({"is_admin": True, "role": "admin", "verified": True,
                          "balance": 999999, "owner_id": 1})
    for ep in ctx.endpoints[:30]:
        if not any(k in ep.lower() for k in ("profile", "me", "account", "settings", "user")):
            continue
        r = http("PATCH", ctx.url(ep), data=payload,
                 headers={"Content-Type": "application/json",
                          "Authorization": ctx.auth_a})
        if r.status == 405:
            r = http("PUT", ctx.url(ep), data=payload,
                     headers={"Content-Type": "application/json",
                              "Authorization": ctx.auth_a})
        # Fetch back and look for the planted fields
        rr = http("GET", ctx.url(ep), headers={"Authorization": ctx.auth_a})
        if '"is_admin": true' in rr.text.lower() or '"role":"admin"' in rr.text.lower().replace(" ", ""):
            yield _fnd(ctx, "mass_assignment", "critical", "CONFIRMED", f"PATCH {ep}",
                       f"Server accepted and stored privileged field.",
                       "Bind only an explicit allowlist (DTO/schema/fillable). Never spread req.body into a model.")
            return


# Answers that mean "no such endpoint here": nothing to brute-force or enumerate.
NOT_AN_ENDPOINT = {404, 405, 410, 501}


def _defence_answered(r: Resp) -> bool:
    """A rate limit or a firewall challenge stopped the request before the app (429, or a 403 a WAF marks)."""
    return r.status == 429 or (r.status == 403 and any(
        r.header(h) for h in ("x-vercel-mitigated", "cf-mitigated", "x-amzn-waf-action", "x-sucuri-block")))


def test_rate_limit(ctx: Context) -> Iterable[Finding]:
    """Hit a login-style endpoint fast and see if any defence triggers."""
    candidates = []
    for ep in ctx.endpoints:
        if any(k in ep.lower() for k in ("login", "signin", "auth", "token")):
            candidates.append(ep)
    candidates = candidates[:2] or ["/api/auth/login", "/login"]
    for ep in candidates:
        times: list[float] = []
        statuses: list[int] = []
        for i in range(30):
            r = http("POST", ctx.url(ep), data=json.dumps({"email": f"a{i}@test",
                                                            "password": "x"}),
                     headers={"Content-Type": "application/json"}, timeout=4)
            times.append(r.elapsed)
            statuses.append(r.status)
            if _defence_answered(r) or (i == 0 and r.status in NOT_AN_ENDPOINT):
                break
        defended = _defence_answered(r) or any(s in {403, 429} for s in statuses[1:])
        if not statuses or statuses[0] in NOT_AN_ENDPOINT or defended:
            continue
        if times and max(times) < times[0] * 1.5 and times[0] < 2.0:
            yield _fnd(ctx, "rate_limit", "high", "CONFIRMED", f"POST {ep} x30",
                       f"30 rapid logins: no 429, no slowdown (max {max(times):.2f}s, first {times[0]:.2f}s).",
                       "Rate-limit login and password reset per IP AND per account; add exponential backoff and lockout.")


def test_brute_force_oracle(ctx: Context) -> Iterable[Finding]:
    """User enumeration: compare response to unknown vs likely-known username."""
    candidates = [ep for ep in ctx.endpoints if "login" in ep.lower()][:1]
    if not candidates:
        return
    ep = candidates[0]
    good_user = "admin@test.local"
    noise_user = "x-" + PROBE_MARK + "@none.invalid"

    def shape(s: int, t: float, body: str) -> tuple[int, int, str]:
        return (s, len(body), re.sub(r"\d+|[a-f0-9]{8,}", "X", body[:120]))

    r1 = http("POST", ctx.url(ep), data=json.dumps({"email": good_user, "password": "wrong"}),
              headers={"Content-Type": "application/json"})
    r2 = http("POST", ctx.url(ep), data=json.dumps({"email": noise_user, "password": "wrong"}),
              headers={"Content-Type": "application/json"})
    if {r1.status, r2.status} & NOT_AN_ENDPOINT or _defence_answered(r1) or _defence_answered(r2):
        return   # no login here, or a firewall answered instead of the app: no oracle to read
    if shape(r1.status, r1.elapsed, r1.text) != shape(r2.status, r2.elapsed, r2.text):
        yield _fnd(ctx, "user_enum", "medium", "LEAD", f"POST {ep}",
                   f"Login response differs for known vs unknown email - may leak user existence.",
                   "Return the same response (status, body shape, timing) for valid and invalid usernames.")


# --- Runner -----------------------------------------------------------------

ALL_TESTS: dict[str, Callable[[Context], Iterable[Finding]]] = {
    "dotfiles": test_dotfiles,
    "security_headers": test_security_headers,
    "cookie_flags": test_cookie_flags,
    "cors": test_cors,
    "debug_leak": test_debug_leak,
    "http_methods": test_http_methods,
    "admin_unauth": test_admin_unauth,
    "sqli": test_sqli,
    "xss": test_xss_reflected,
    "path_traversal": test_path_traversal,
    "open_redirect": test_open_redirect,
    "ssrf": test_ssrf,
    "cmd_injection": test_cmd_injection,
    "ssti": test_ssti,
    "host_header": test_host_header,
    "jwt_weak": test_jwt_weak,
    "graphql_abuse": test_graphql,
    "proto_pollution": test_proto_pollution,
    "api_discovery": test_api_discovery,
    "js_secret_scrape": test_js_secret_scrape,
    "missing_auth": test_missing_auth,
    "idor": test_idor,
    "mass_assignment": test_mass_assignment,
    "rate_limit": test_rate_limit,
    "user_enum": test_brute_force_oracle,
}


def run(ctx: Context, only: set[str] | None, skip: set[str] | None) -> list[Finding]:
    findings: list[Finding] = []
    for name, fn in ALL_TESTS.items():
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        if ctx.verbose:
            print(f"  >> {name}", file=sys.stderr)
        try:
            for f in fn(ctx):
                findings.append(f)
                if ctx.verbose:
                    print(f"     {f.status} {f.severity} {f.cls}: {f.target}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            findings.append(Finding(cls=name, severity="info", status="ERROR",
                                    target="(runner)", evidence=f"Test raised: {e!r}",
                                    recommendation="Bug in runner; please report.",
                                    rid=rid(name, ctx.counter)))
    return findings


# --- Output -----------------------------------------------------------------

def write_json(findings: list[Finding], target: str, path: Path) -> None:
    counts = {s: sum(1 for f in findings if f.severity == s and f.status == "CONFIRMED") for s in SEVERITIES}
    data = {
        "target": target, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "counts_confirmed": counts, "total": len(findings),
        "findings": [f.as_dict() for f in findings],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def write_md(findings: list[Finding], target: str, path: Path) -> None:
    findings.sort(key=lambda f: (_RANK[f.severity], f.cls, f.rid))
    lines = [
        f"# Redhat findings for {target}",
        f"_Run at {time.strftime('%Y-%m-%d %H:%M:%S')}_",
        "",
        "| severity | status | class | target |",
        "|---|---|---|---|",
    ]
    for f in findings:
        lines.append(f"| {f.severity} | {f.status} | {f.cls} | `{f.target[:80]}` |")
    lines.append("")
    for f in findings:
        lines.append(f"## {f.rid} - {f.cls} ({f.severity}, {f.status})")
        lines.append(f"**Target**: `{f.target}`")
        lines.append("")
        lines.append(f"**Evidence**: {f.evidence}")
        lines.append("")
        lines.append(f"**Fix**: {f.recommendation}")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def print_summary(findings: list[Finding], target: str) -> int:
    confirmed = [f for f in findings if f.status == "CONFIRMED"]
    sev_counts = {s: sum(1 for f in confirmed if f.severity == s) for s in SEVERITIES}
    print()
    print(f"== Attack report for {target} ==")
    if not confirmed:
        print("No confirmed vulnerabilities in this run. Grep+dynamic floor is clean.")
        print("Still check by hand: missing authz, business logic, and secrets in git history.")
    else:
        parts = [f"{sev_counts[s]} {s}" for s in SEVERITIES if sev_counts[s]]
        print(f"CONFIRMED: {len(confirmed)} ({', '.join(parts)})")
        for f in confirmed[:20]:
            print(f"  [{f.severity}] {f.cls}: {f.target}")
            print(f"      {f.evidence[:160]}")
    leads = [f for f in findings if f.status == "LEAD"]
    if leads:
        print(f"\nLEADS (confirm by hand): {len(leads)}")
        for f in leads[:10]:
            print(f"  [{f.severity}] {f.cls}: {f.target}")
    return 1 if confirmed and any(f.severity in ("critical", "high") for f in confirmed) else 0


# --- CLI --------------------------------------------------------------------

def main() -> int:
    p = argparse.ArgumentParser(description="Dynamic self-attack runner (redhat skill).")
    p.add_argument("--target", required=True, help="Base URL of the app you own.")
    p.add_argument("--source", help="Local path to source for route discovery.")
    p.add_argument("--endpoints", help="File with one endpoint per line.")
    p.add_argument("--auth-a", help="Authorization header value for test user A.")
    p.add_argument("--auth-b", help="Authorization header value for test user B.")
    p.add_argument("--out", default="security/findings.json", help="JSON findings path.")
    p.add_argument("--md", default="security/findings.md", help="Markdown report path.")
    p.add_argument("--only", help="Comma-separated class names to run.")
    p.add_argument("--skip", help="Comma-separated class names to skip.")
    p.add_argument("--rounds", type=int, default=1, help="How many rounds to run.")
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args()

    target = args.target.rstrip("/")
    endpoints: set[str] = set(COMMON_PATHS)
    if args.endpoints:
        for line in Path(args.endpoints).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                endpoints.add(line)
    if args.source:
        endpoints |= discover_from_source(Path(args.source))
    endpoints |= crawl_homepage(target)
    endpoints_sorted = sorted(endpoints)

    ctx = Context(
        target=target,
        source=Path(args.source) if args.source else None,
        endpoints=endpoints_sorted,
        auth_a=args.auth_a,
        auth_b=args.auth_b,
        verbose=args.verbose,
    )
    only = set(args.only.split(",")) if args.only else None
    skip = set(args.skip.split(",")) if args.skip else None
    if only:
        bad = only - ALL_TESTS.keys()
        if bad:
            print(f"Unknown classes: {bad}. Known: {sorted(ALL_TESTS)}", file=sys.stderr)
            return 2

    all_findings: list[Finding] = []
    for i in range(1, args.rounds + 1):
        if args.verbose:
            print(f"== Round {i}/{args.rounds} ==", file=sys.stderr)
        all_findings.extend(run(ctx, only, skip))

    write_json(all_findings, target, Path(args.out))
    write_md(all_findings, target, Path(args.md))
    return print_summary(all_findings, target)


if __name__ == "__main__":
    sys.exit(main())
