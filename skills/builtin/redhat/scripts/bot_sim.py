#!/usr/bin/env python3
"""Bot and scraper simulator for the redhat skill.

What real attackers run against web apps today: credential stuffing from leaked combo
lists, user enumeration, scraping (sitemap + homepage + JS bundles), API discovery,
and timing oracles. This probes those behaviours against an app you own so the app
makes a bot slower, noisier, or flat refused - not easier.

Stdlib only. No destructive payloads, no actual brute-force against unknown users.

  python3 bot_sim.py --target http://127.0.0.1:8080 \\
      [--login-path /api/auth/login --email-field email --password-field password] \\
      [--creds creds.txt] [--n 60] [--out security/bot_findings.json]
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Reuse HTTP + Finding model from the sibling script to keep behaviour aligned.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from attack_runner import (  # noqa: E402
    Finding, Resp, SEVERITIES, http, rid,
)

_RANK = {s: i for i, s in enumerate(SEVERITIES)}

BUILTIN_COMBO: tuple[tuple[str, str], ...] = (
    # Weak defaults attackers try first. All public knowledge, no real creds.
    ("admin@test.local", "admin"),
    ("admin@test.local", "password"),
    ("admin@test.local", "admin123"),
    ("admin@test.local", "letmein"),
    ("root@test.local", "root"),
    ("user@test.local", "password"),
    ("user@test.local", "user"),
    ("guest@test.local", "guest"),
    ("demo@test.local", "demo"),
    ("test@test.local", "test"),
)


@dataclass
class BotFinding:
    cls: str
    severity: str
    status: str
    target: str
    evidence: str
    recommendation: str
    rid: str


def _fnd(counter: list[int], cls: str, sev: str, status: str, target: str,
         ev: str, rec: str) -> BotFinding:
    return BotFinding(cls=cls, severity=sev, status=status, target=target,
                      evidence=ev[:1200], recommendation=rec,
                      rid=rid(cls, counter))


# --- credential stuffing probe ---------------------------------------------

def test_credential_stuffing(target: str, login: str, email_field: str,
                              pw_field: str, combo: list[tuple[str, str]],
                              n: int, counter: list[int]) -> list[BotFinding]:
    out: list[BotFinding] = []
    url = target.rstrip("/") + login
    seen_statuses: list[int] = []
    times: list[float] = []
    accepted: list[tuple[str, str]] = []
    first_429_at: int | None = None
    for i, (email, pw) in enumerate((combo * ((n // len(combo)) + 1))[:n]):
        body = json.dumps({email_field: email, pw_field: pw}).encode()
        r = http("POST", url, data=body, headers={"Content-Type": "application/json"},
                 timeout=5)
        seen_statuses.append(r.status)
        times.append(r.elapsed)
        if r.status == 429 and first_429_at is None:
            first_429_at = i + 1
        if r.status in (200, 302) and _looks_like_auth_success(r):
            accepted.append((email, pw))
        if first_429_at is not None and i - first_429_at > 5:
            break

    if accepted:
        out.append(_fnd(counter, "credential_stuffing", "critical", "CONFIRMED",
                        f"POST {login}",
                        f"Default/weak credentials accepted: {accepted[:5]}",
                        "Remove default accounts; enforce a password-strength check; "
                        "block known-breached passwords (have-i-been-pwned k-anonymity API)."))
    if first_429_at is None:
        max_t = max(times) if times else 0
        first_t = times[0] if times else 0
        slowdown = max_t > first_t * 1.6 and max_t > 1.0
        if not slowdown:
            out.append(_fnd(counter, "rate_limit", "critical", "CONFIRMED",
                            f"POST {login} x{len(times)}",
                            f"{len(times)} rapid login attempts: no 429, no slowdown "
                            f"(max {max_t:.2f}s, first {first_t:.2f}s).",
                            "Rate-limit login per IP AND per account; exponential backoff; "
                            "lockout after N failures; CAPTCHA/puzzle after abuse signals."))
        else:
            out.append(_fnd(counter, "rate_limit", "medium", "LEAD",
                            f"POST {login} x{len(times)}",
                            f"Slowdown seen but no 429. Max {max_t:.2f}s vs first {first_t:.2f}s.",
                            "Backoff alone is not enough against distributed bots; also deny with 429."))
    return out


def _looks_like_auth_success(r: Resp) -> bool:
    low = r.text.lower()[:2000]
    if r.header("set-cookie").lower().count("=") > 0 and any(
        k in r.header("set-cookie").lower() for k in ("session", "token", "jwt", "auth")
    ):
        return True
    if r.status == 302 and "login" not in r.header("location", "").lower():
        return True
    if '"token"' in low or '"access_token"' in low or '"jwt"' in low:
        return True
    return False


# --- user enumeration oracle -----------------------------------------------

def test_user_enumeration(target: str, login: str, email_field: str, pw_field: str,
                           counter: list[int]) -> list[BotFinding]:
    url = target.rstrip("/") + login
    known = "admin@test.local"
    unknown = "zzz-" + str(int(time.time())) + "@none.invalid"
    ts_a, ts_b = [], []
    body_a, body_b = "", ""
    status_a, status_b = 0, 0
    for _ in range(5):
        ra = http("POST", url, data=json.dumps({email_field: known, pw_field: "wrong"}).encode(),
                  headers={"Content-Type": "application/json"})
        rb = http("POST", url, data=json.dumps({email_field: unknown, pw_field: "wrong"}).encode(),
                  headers={"Content-Type": "application/json"})
        ts_a.append(ra.elapsed); ts_b.append(rb.elapsed)
        body_a = ra.text; body_b = rb.text
        status_a, status_b = ra.status, rb.status
    med_a, med_b = statistics.median(ts_a), statistics.median(ts_b)
    out: list[BotFinding] = []
    if abs(med_a - med_b) > 0.2 and max(med_a, med_b) > 0.1:
        out.append(_fnd(counter, "user_enum_timing", "medium", "CONFIRMED",
                        f"POST {login}",
                        f"Timing differs for known vs unknown email: {med_a:.3f}s vs {med_b:.3f}s.",
                        "Hash the password even on unknown users (dummy bcrypt check) to equalise timing. "
                        "Return identical responses for valid/invalid usernames."))
    def norm(s: str) -> str:
        return re.sub(r"\d+|[a-f0-9]{8,}", "X", s[:300])
    if status_a != status_b or norm(body_a) != norm(body_b):
        out.append(_fnd(counter, "user_enum_body", "medium", "CONFIRMED",
                        f"POST {login}",
                        f"Response shape differs. known={status_a}, unknown={status_b}.",
                        "Return a single generic 'invalid credentials' message with identical shape."))
    return out


# --- scraping probe --------------------------------------------------------

def test_scraping(target: str, counter: list[int]) -> list[BotFinding]:
    out: list[BotFinding] = []
    root = target.rstrip("/")
    r_robots = http("GET", root + "/robots.txt")
    r_sitemap = http("GET", root + "/sitemap.xml")
    urls: list[str] = []
    if r_sitemap.status == 200:
        urls = re.findall(r"<loc>([^<]+)</loc>", r_sitemap.text)[:30]
    if not urls and r_robots.status == 200:
        urls = re.findall(r"Allow:\s*(\S+)|Sitemap:\s*(\S+)", r_robots.text, re.IGNORECASE)
        urls = [a or b for a, b in urls][:30]
    if not urls:
        return out
    base = urllib.parse.urlparse(target).netloc
    hit = 0
    blocked = 0
    times: list[float] = []
    for u in urls[:15]:
        if not u.startswith(("http://", "https://")):
            u = root + "/" + u.lstrip("/")
        if urllib.parse.urlparse(u).netloc != base:
            continue
        r = http("GET", u, timeout=5)
        times.append(r.elapsed)
        if r.status == 200:
            hit += 1
        elif r.status in (403, 429, 503):
            blocked += 1
    if hit >= 10 and blocked == 0 and (not times or max(times) < 1.5):
        out.append(_fnd(counter, "scraping", "medium", "CONFIRMED",
                        "GET sitemap urls",
                        f"Scraped {hit}/{len(urls)} sitemap URLs fast with no block (max {max(times):.2f}s).",
                        "If your data is scrape-sensitive: per-IP rate limit, JS challenge, or tokened "
                        "pagination. Public content stays public, but a bot should not fetch all of it in seconds."))
    return out


# --- JS bundle secret scrape -----------------------------------------------

def test_js_secret_scrape(target: str, counter: list[int]) -> list[BotFinding]:
    out: list[BotFinding] = []
    root = target.rstrip("/")
    r = http("GET", root + "/", allow_redirects=True)
    if r.status != 200:
        return out
    scripts = set(re.findall(r"""<script[^>]+src=["']([^"']+)["']""", r.text, re.IGNORECASE))
    patterns = (
        ("AWS access key id", r"AKIA[0-9A-Z]{16}"),
        ("Google API key", r"AIza[0-9A-Za-z_\-]{35}"),
        ("Stripe live secret", r"sk_live_[0-9a-zA-Z]{24,}"),
        ("OpenAI API key", r"sk-[A-Za-z0-9]{32,}"),
        ("Anthropic API key", r"sk-ant-[A-Za-z0-9\-]{20,}"),
        ("GitHub token", r"ghp_[0-9A-Za-z]{36}"),
        ("Slack token", r"xox[baprs]-[0-9A-Za-z\-]{10,}"),
        ("JWT", r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    )
    base = urllib.parse.urlparse(target).netloc
    for src in list(scripts)[:15]:
        u = src if src.startswith(("http://", "https://")) else urllib.parse.urljoin(root + "/", src)
        if urllib.parse.urlparse(u).netloc != base:
            continue
        rr = http("GET", u)
        if rr.status != 200 or not rr.body:
            continue
        for label, pat in patterns:
            for m in re.finditer(pat, rr.text):
                out.append(_fnd(counter, "js_secret_scrape", "critical", "CONFIRMED",
                                f"GET {u}",
                                f"{label} in JS bundle: {m.group(0)[:16]}...",
                                "Never ship secrets to the browser. Rotate the leaked key now and move the call "
                                "server-side."))
    return out


# --- API discovery ---------------------------------------------------------

def test_api_discovery(target: str, counter: list[int]) -> list[BotFinding]:
    hits: list[tuple[str, int]] = []
    for path in ("/swagger.json", "/openapi.json", "/api-docs", "/v2/api-docs",
                 "/graphql", "/api/graphql", "/graphiql", "/actuator",
                 "/.well-known/openapi.json"):
        r = http("GET", target.rstrip("/") + path)
        if r.status == 200 and len(r.body) > 100:
            hits.append((path, r.status))
    if hits:
        return [_fnd(counter, "api_discovery", "low", "LEAD",
                     f"GET {hits[0][0]}",
                     f"Discoverable endpoints: {hits}",
                     "In production, require auth on API schema endpoints or disable them.")]
    return []


# --- report ----------------------------------------------------------------

def main() -> int:
    p = argparse.ArgumentParser(description="Bot and scraper attack simulator (redhat skill).")
    p.add_argument("--target", required=True)
    p.add_argument("--login-path", default="/api/auth/login")
    p.add_argument("--email-field", default="email")
    p.add_argument("--password-field", default="password")
    p.add_argument("--creds", help="File with user:pass per line. Defaults to a built-in weak list.")
    p.add_argument("--n", type=int, default=50)
    p.add_argument("--out", default="security/bot_findings.json")
    p.add_argument("--md", default="security/bot_findings.md")
    p.add_argument("--skip-login", action="store_true",
                   help="Skip credential stuffing probes.")
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args()

    combo: list[tuple[str, str]] = list(BUILTIN_COMBO)
    if args.creds:
        combo = []
        for line in Path(args.creds).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            u, _, pw = line.partition(":")
            combo.append((u.strip(), pw.strip()))

    counter: list[int] = [0]
    findings: list[BotFinding] = []
    if not args.skip_login:
        if args.verbose:
            print(">> credential_stuffing", file=sys.stderr)
        findings += test_credential_stuffing(args.target, args.login_path,
                                              args.email_field, args.password_field,
                                              combo, args.n, counter)
        if args.verbose:
            print(">> user_enum", file=sys.stderr)
        findings += test_user_enumeration(args.target, args.login_path,
                                           args.email_field, args.password_field, counter)
    if args.verbose:
        print(">> scraping", file=sys.stderr)
    findings += test_scraping(args.target, counter)
    if args.verbose:
        print(">> js_secret_scrape", file=sys.stderr)
    findings += test_js_secret_scrape(args.target, counter)
    if args.verbose:
        print(">> api_discovery", file=sys.stderr)
    findings += test_api_discovery(args.target, counter)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"target": args.target,
                                     "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                     "findings": [asdict(f) for f in findings]},
                                    indent=2, ensure_ascii=False),
                        encoding="utf-8")

    md = Path(args.md)
    md.parent.mkdir(parents=True, exist_ok=True)
    findings.sort(key=lambda f: (_RANK[f.severity], f.cls, f.rid))
    lines = [f"# Bot attack findings for {args.target}", ""]
    lines.append("| severity | status | class | target |")
    lines.append("|---|---|---|---|")
    for f in findings:
        lines.append(f"| {f.severity} | {f.status} | {f.cls} | `{f.target[:80]}` |")
    for f in findings:
        lines += [f"\n## {f.rid} - {f.cls} ({f.severity}, {f.status})",
                  f"**Target**: `{f.target}`\n",
                  f"**Evidence**: {f.evidence}\n",
                  f"**Fix**: {f.recommendation}\n"]
    md.write_text("\n".join(lines), encoding="utf-8")

    confirmed = [f for f in findings if f.status == "CONFIRMED"]
    print(f"\n== Bot attack report for {args.target} ==")
    if not confirmed:
        print("No confirmed bot-class issues in this run.")
        return 0
    print(f"CONFIRMED: {len(confirmed)}")
    for f in confirmed[:20]:
        print(f"  [{f.severity}] {f.cls}: {f.target}")
        print(f"      {f.evidence[:160]}")
    return 1 if any(f.severity in ("critical", "high") for f in confirmed) else 0


if __name__ == "__main__":
    sys.exit(main())
