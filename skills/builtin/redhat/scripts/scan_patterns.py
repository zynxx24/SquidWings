#!/usr/bin/env python3
"""Passive scanner for the dangerous code patterns cheap models leave behind.

Read-only, no network, standard library only. It greps the project for high-signal constructs
(string-built SQL, eval/exec, os.system, pickle.loads, innerHTML, hardcoded secrets, verify=False,
DEBUG=True, wide-open CORS, disabled CSRF, ...) and prints each as `severity  class  file:line`.

It is a recall aid for the redhat skill, not a verdict: a hit is a lead to confirm by reading the
code and, for a running app, by actually exploiting it. It misses whole classes a grep cannot see
(missing authz, IDOR, business-logic flaws), so it is the floor of the audit, never the ceiling.

    python3 scan_patterns.py [path]            # human-readable, whole tree (default: .)
    python3 scan_patterns.py --json [path]     # machine-readable, for the loop's ledger
    python3 scan_patterns.py --min high [path] # only high and critical

A line ending in `# nosec` or `// nosec` is skipped, so a reviewed, safe line can be silenced.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SEVERITIES = ("critical", "high", "medium", "low")
_RANK = {name: i for i, name in enumerate(SEVERITIES)}

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", "vendor",
    ".next", ".nuxt", "out", "coverage", ".cache", "site-packages", "bower_components", ".tox",
    "migrations",  # generated ORM SQL is noisy and not a user-input path
}
# A file with no extension but one of these names is scanned (its pseudo-suffix is the name itself).
SPECIAL_NAMES = {"Dockerfile", "Containerfile"}
CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".php", ".rb", ".go", ".java",
    ".html", ".htm", ".ejs", ".erb", ".twig", ".tpl", ".blade", ".svelte", ".astro",
    ".env", ".yml", ".yaml", ".json", ".ini", ".conf", ".cfg", ".toml", ".sh", ".sql",
    # more languages the harness builds in, so the scan is not web-only
    ".cs", ".rs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh", ".kt", ".kts", ".swift",
    ".scala", ".dart", ".ex", ".exs", ".pl", ".pm", ".rake", ".tf", ".tfvars",
} | SPECIAL_NAMES
MAX_FILE_BYTES = 2_000_000
MAX_LINE_CHARS = 2_000          # a longer line is a minified bundle: skip, do not ReDoS on it
_PLACEHOLDER = re.compile(
    r"env|process\.|getenv|os\.environ|import\.meta|\{\{|\$\{|<[%A-Za-z]|your[-_]|example|changeme|"
    r"placeholder|redacted|dummy|sample|xxxx|\*\*\*|\.\.\.|^(?:none|null|true|false|test|secret|password)$",
    re.IGNORECASE,
)

PY = {".py"}
JS = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".astro"}
PHP = {".php", ".blade"}
WEB = JS | {".html", ".htm", ".ejs", ".erb", ".twig", ".tpl", ".vue"}
GO = {".go"}
RUBY = {".rb", ".erb", ".rake"}
JAVA = {".java"}
CSHARP = {".cs"}
RUSTLANG = {".rs"}
CFAM = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh"}
TF = {".tf", ".tfvars"}
YAMLX = {".yml", ".yaml"}
DOCKER = set(SPECIAL_NAMES)


@dataclass(frozen=True)
class Rule:
    rid: str
    cls: str
    severity: str
    pattern: re.Pattern[str]
    note: str
    exts: frozenset[str] | None = None     # None: every scanned file
    kind: str = "plain"                     # "secret" gets the placeholder filter


def _rule(rid: str, cls: str, sev: str, pat: str, note: str, *, exts: set[str] | None = None,
          flags: int = re.IGNORECASE, kind: str = "plain") -> Rule:
    return Rule(rid, cls, sev, re.compile(pat, flags), note, frozenset(exts) if exts else None, kind)


RULES: tuple[Rule, ...] = (
    # ── secrets & crypto ────────────────────────────────────────────────────────
    _rule("secret-hardcoded", "Hardcoded secret", "high",
          r"""(?:api[_-]?key|secret[_-]?key|secret|password|passwd|pwd|token|access[_-]?key|"""
          r"""private[_-]?key|client[_-]?secret|auth)\s*[:=]\s*["']([^"']{6,})["']""",
          "A credential in source. Move it to the environment and rotate it.", kind="secret"),
    _rule("secret-aws", "Hardcoded AWS key", "critical", r"AKIA[0-9A-Z]{16}",
          "An AWS access key id. Rotate it now and read it from the environment.", flags=0),
    _rule("secret-privkey", "Private key in repo", "critical",
          r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----",
          "A private key committed to the tree. Remove, rotate, and gitignore it.", flags=0),
    _rule("weak-hash", "Weak hash for secrets", "medium", r"\b(?:hashlib\.)?(?:md5|sha1)\s*\(",
          "MD5/SHA1 is broken for passwords or signatures. Use argon2/bcrypt (passwords) or SHA-256+ (integrity)."),
    _rule("jwt-alg-none", "JWT alg none", "high", r"""["']?alg["']?\s*[:=]\s*["']none["']""",
          "JWT with alg=none accepts unsigned tokens: anyone forges any identity."),
    _rule("verify-false", "Verification disabled", "high", r"verify\s*=\s*False",
          "verify=False disables TLS checks (requests) or signature checks (jwt). Remove it."),
    _rule("tls-reject-off", "TLS check off (Node)", "high", r"rejectUnauthorized\s*:\s*false",
          "rejectUnauthorized:false turns off TLS validation. Remove it."),
    _rule("debug-on", "Debug mode on", "high", r"(?:DEBUG\s*=\s*True|debug\s*[:=]\s*True)",
          "Django DEBUG=True leaks settings and stack traces; Flask debug=True exposes an RCE console. Off in production."),
    # ── SQL injection ───────────────────────────────────────────────────────────
    _rule("sql-fstring", "SQL built with f-string", "high",
          r"""(?:execute|executemany|exec|query|raw|prepare)\s*\(\s*f["'][^"']*\b"""
          r"""(?:select|insert|update|delete|where|from|values)\b""",
          "User data interpolated straight into SQL. Use parameterised queries (placeholders + params).", exts=PY | JS),
    _rule("sql-concat", "SQL built by concatenation", "high",
          r"""(?=.*\b(?:select|insert|update|delete)\b)(?=.*(?:["']\s*\+\s*\w|\w\s*\+\s*["'])).+""",
          "SQL glued to a variable with +. Use parameters, never string building."),
    _rule("sql-percent", "SQL built with % formatting", "high",
          r"""["'][^"']*\b(?:select|insert|update|delete)\b[^"']*%[sd]?[^"']*["']\s*%""",
          "Old-style %-formatted SQL. Pass values as query parameters instead."),
    _rule("sql-template", "SQL in a template literal", "high",
          r"""(?:query|execute|raw)\s*\(\s*`[^`]*\$\{[^}]*\}[^`]*`""",
          "A ${...} inside a SQL template literal is injection. Use the driver's $1/? placeholders.", exts=JS),
    # ── command / code execution ────────────────────────────────────────────────
    _rule("os-system", "os.system", "critical", r"\bos\.system\s*\(",
          "os.system runs a shell. If any part is user data it is command injection. Use subprocess with a list and no shell.", exts=PY),
    _rule("shell-true", "subprocess shell=True", "high", r"shell\s*=\s*True",
          "shell=True with any user data is command injection. Pass an argument list and drop shell=True.", exts=PY),
    _rule("node-exec", "child_process.exec", "high", r"child_process\.(?:exec|execSync)\s*\(",
          "exec runs a shell string. Use execFile/spawn with an args array for untrusted input.", exts=JS),
    _rule("php-shell", "PHP shell execution", "critical", r"\b(?:shell_exec|passthru|proc_open|popen)\s*\(",
          "Running a shell with request data is command injection. Avoid, or escapeshellarg every argument.", exts=PHP),
    _rule("eval", "eval()", "critical", r"(?<![\w.])eval\s*\(",
          "eval on anything a user can influence is remote code execution. Remove it; parse data instead."),
    _rule("new-function", "new Function()", "high", r"\bnew\s+Function\s*\(",
          "new Function(str) is eval by another name. Remove it.", exts=JS),
    _rule("py-exec", "exec()", "high", r"(?<![\w.])exec\s*\(",
          "exec runs arbitrary code. Never build it from input.", exts=PY),
    # ── deserialization ─────────────────────────────────────────────────────────
    _rule("pickle", "pickle.load(s)", "critical", r"\b(?:pickle|cPickle)\.loads?\s*\(",
          "Unpickling attacker data is RCE. Use JSON, or sign the data and verify before loading.", exts=PY),
    _rule("yaml-load", "yaml.load without SafeLoader", "high", r"\byaml\.load\s*\((?![^)]*Safe)",
          "yaml.load builds arbitrary objects. Use yaml.safe_load.", exts=PY),
    _rule("marshal", "marshal.load(s)", "high", r"\bmarshal\.loads?\s*\(",
          "marshal on untrusted bytes is unsafe. Use a data format.", exts=PY),
    _rule("php-unserialize", "unserialize()", "high", r"\bunserialize\s*\(",
          "unserialize on request data enables object-injection chains. Use json_decode.", exts=PHP),
    _rule("node-deserialize", "node-serialize/vm", "critical", r"node-serialize|vm\.runInNewContext",
          "These run code from serialized input. Remove them.", exts=JS),
    # ── XSS / output encoding ───────────────────────────────────────────────────
    _rule("inner-html", "innerHTML sink", "high", r"\.innerHTML\s*=|\.outerHTML\s*=|insertAdjacentHTML\s*\(",
          "Assigning HTML from a variable is XSS. Use textContent, or sanitise with DOMPurify first.", exts=JS),
    _rule("react-danger", "dangerouslySetInnerHTML", "high", r"dangerouslySetInnerHTML",
          "Only with sanitised HTML. Prefer rendering text.", exts=JS),
    _rule("vue-html", "v-html", "high", r"\bv-html\b",
          "v-html renders raw HTML. Sanitise or avoid for anything user-supplied.", exts=WEB),
    _rule("doc-write", "document.write", "medium", r"document\.write(?:ln)?\s*\(",
          "document.write with input is XSS and blocks the parser. Build nodes instead.", exts=JS),
    _rule("jinja-safe", "Jinja |safe / autoescape off", "medium",
          r"\|\s*safe\b|autoescape\s*[:=]\s*(?:False|false|off)",
          "|safe and autoescape off disable HTML escaping. Only on content you produced and trust.", exts=WEB | {".py"}),
    _rule("django-mark-safe", "mark_safe", "medium", r"\bmark_safe\s*\(",
          "mark_safe tells the template not to escape. Never wrap user input in it.", exts=PY),
    _rule("blade-raw", "Blade {!! !!}", "medium", r"\{!!",
          "{!! !!} prints unescaped. Use {{ }} for anything user-supplied.", exts={".php", ".blade"}),
    _rule("jquery-html", "jQuery .html(var)", "medium", r"\.html\s*\(\s*[A-Za-z_$][\w$]*\s*\)",
          "$(x).html(variable) is an XSS sink. Use .text() or sanitise.", exts=JS),
    # ── path traversal / file access ────────────────────────────────────────────
    _rule("sendfile-var", "File served from request", "high",
          r"(?:send_file|sendFile|res\.sendFile|readFile(?:Sync)?|file_get_contents)\s*\([^)]*\b"
          r"(?:req|request|params|query|body|input|_GET|_POST|_REQUEST)\b",
          "A file path from the request without a jail is path traversal (../../etc/passwd). Resolve and confirm it stays inside the allowed root."),
    _rule("open-request", "open() on request data", "medium",
          r"\bopen\s*\([^)]*\b(?:request|params|query|body)\b",
          "Opening a path built from input can escape the directory. Validate against an allowlist or a jailed base path.", exts=PY),
    # ── SSRF ────────────────────────────────────────────────────────────────────
    _rule("ssrf", "Outbound request to a user URL", "medium",
          r"(?:requests\.(?:get|post|put|request)|urllib\.request\.urlopen|axios\.(?:get|post)|fetch)\s*\("
          r"[^)]*\b(?:req|request|params|query|body|url|target|host|endpoint)\b",
          "Fetching a URL the user controls is SSRF (reaches cloud metadata, internal services). Allowlist hosts; block private IPs and redirects."),
    # ── CORS / CSRF / cookies ───────────────────────────────────────────────────
    _rule("cors-wildcard", "CORS allow-origin *", "high",
          r"""access-control-allow-origin["']?\s*[:,]\s*["']?\*""",
          "Origin * (especially with credentials) lets any site call the API as the user. Use an allowlist."),
    _rule("cors-open", "CORS wide open", "medium", r"CORS\s*\(\s*app\s*\)|cors\s*\(\s*\)|origin\s*:\s*true",
          "A default-open CORS config trusts every origin. Pass an explicit origin allowlist."),
    _rule("csrf-off", "CSRF disabled", "high",
          r"@csrf_exempt|csrf\s*[:=]\s*(?:False|false|0|off)|WTF_CSRF_ENABLED\s*=\s*False|csrfProtection\s*:\s*false",
          "A state-changing route without CSRF protection can be triggered from another site. Keep CSRF on for cookie-auth forms."),
    _rule("cookie-insecure", "Insecure cookie flags", "medium",
          r"httponly\s*[:=]\s*(?:False|false)|secure\s*[:=]\s*(?:False|false)|samesite\s*[:=]\s*[\"']?none",
          "Session cookies need HttpOnly, Secure, and SameSite=Lax/Strict."),
    # ── randomness / exposure ───────────────────────────────────────────────────
    _rule("weak-random", "Weak RNG", "medium",
          r"\bMath\.random\s*\(|\brandom\.(?:random|randint|choice|randrange)\s*\(",
          "Only a concern for tokens/passwords/OTP. For those use secrets (Python) or crypto.randomBytes (Node), not a PRNG."),
    _rule("bind-all", "Server bound to 0.0.0.0", "low", r"0\.0\.0\.0",
          "Binding to all interfaces exposes the app on the network. Intentional for a server, a mistake for a dev box."),
    # ── modern attacker surface: AI apps, token stealers, bot farms ────────────
    _rule("openai-key", "OpenAI API key in source", "critical", r"sk-[A-Za-z0-9]{32,}",
          "OpenAI key committed. Rotate immediately; store in the environment; never ship to the browser.", flags=0),
    _rule("anthropic-key", "Anthropic API key in source", "critical", r"sk-ant-[A-Za-z0-9\-_]{20,}",
          "Anthropic key committed. Rotate immediately.", flags=0),
    _rule("google-api-key", "Google API key in source", "high", r"AIza[0-9A-Za-z_\-]{35}",
          "Google API key in the tree. Restrict by referrer/IP, rotate, move to the environment.", flags=0),
    _rule("stripe-live", "Stripe live key in source", "critical", r"sk_live_[0-9a-zA-Z]{24,}",
          "Stripe secret key in the tree. Rotate in the Stripe dashboard.", flags=0),
    _rule("github-pat", "GitHub token in source", "high", r"ghp_[0-9A-Za-z]{36}|github_pat_[0-9A-Za-z_]{40,}",
          "GitHub PAT in the tree. Revoke it in GitHub settings.", flags=0),
    _rule("slack-token", "Slack token in source", "high", r"xox[baprs]-[0-9A-Za-z\-]{10,}",
          "Slack token in the tree. Rotate it.", flags=0),
    _rule("prompt-concat-py", "System prompt built from input", "high",
          r"""(?:system_?prompt|system_?message|instructions)\s*[+=]\s*["'][^"']*["']\s*\+\s*\w|"""
          r"""f["'][^"']*\{(?:user|input|query|message|request|params|body)[^}]*\}[^"']*(?:system|instructions)""",
          "Concatenating user text into the system prompt is prompt injection. Keep untrusted text strictly as data; "
          "never splice it into the system message.", exts=PY),
    _rule("prompt-concat-js", "System prompt built from input (JS)", "high",
          r"""(?:systemPrompt|systemMessage|instructions)\s*[+=]\s*`[^`]*\$\{(?:user|input|query|message|req)""",
          "User input interpolated into the system prompt. Keep it as data, not instructions.", exts=JS),
    _rule("proto-pollution-lodash", "lodash.merge on request", "high",
          r"""(?:_|lodash)\.(?:merge|mergeWith|defaultsDeep|set)\s*\([^)]*\b(?:req\.body|req\.query|request)\b""",
          "lodash.merge with attacker-controlled keys enables prototype pollution. Upgrade lodash and reject __proto__ keys.", exts=JS),
    _rule("proto-pollution-assign", "Object.assign on request body", "medium",
          r"""Object\.assign\s*\(\s*\{\}\s*,\s*(?:req\.body|req\.query)\b""",
          "Spreading a request body into an object can plant __proto__. Reject __proto__/constructor keys.", exts=JS),
    _rule("flask-run-debug", "Flask app.run(debug=True)", "critical",
          r"""\.run\s*\([^)]*debug\s*=\s*True""",
          "Flask debug=True exposes an RCE console (Werkzeug debugger). Off in anything reachable.", exts=PY),
    _rule("django-default-secret", "Django default SECRET_KEY", "critical",
          r"""SECRET_KEY\s*=\s*["']django-insecure""",
          "SECRET_KEY still the Django scaffold default. Rotate immediately.", exts=PY),
    _rule("laravel-default-key", "Laravel default APP_KEY", "critical",
          r"""APP_KEY\s*=\s*(?:base64:ChangeMe|SomeRandomString)""",
          "Laravel APP_KEY is the scaffold placeholder. Run php artisan key:generate.", exts={".env"}),
    _rule("env-debug-true", "APP_DEBUG=true in .env", "high",
          r"""^\s*(?:APP_DEBUG|DEBUG)\s*=\s*(?:true|True|1)\s*$""",
          "Debug on in the env. Set to false before anything reaches the internet.", exts={".env"}, flags=re.MULTILINE),
    _rule("graphql-introspection", "GraphQL introspection left on", "medium",
          r"""introspection\s*:\s*true""",
          "Introspection on in production hands attackers the full schema. Disable in prod.", exts=JS),
    _rule("cors-reflect-origin", "CORS reflecting request origin", "high",
          r"""origin\s*:\s*(?:true|function|\(req[^)]*\)\s*=>)""",
          "A dynamic CORS origin that echoes the request is as bad as * with credentials. Allowlist origins explicitly.", exts=JS),
    _rule("insecure-random-token", "Token from Math.random/random", "medium",
          r"""(?:token|otp|reset|session)[^=\n]*=\s*(?:Math\.random|random\.(?:randint|random))\s*\(""",
          "Security tokens from a weak PRNG are predictable. Use crypto.randomBytes / secrets.", flags=re.IGNORECASE),
    _rule("subprocess-run-shell", "subprocess.run with shell string", "high",
          r"""subprocess\.run\s*\(\s*["'][^"']*\$\{?|subprocess\.run\s*\(\s*f["']""",
          "subprocess.run with an interpolated shell string is command injection. Use an argument list.", exts=PY),
    _rule("nosql-injection", "NoSQL query from body", "high",
          r"""(?:findOne|find|update|delete)\s*\(\s*(?:req\.body|req\.query)\b""",
          "Passing a raw request object to a Mongo query lets {$gt: ''} skip auth. Cast and validate types first.", exts=JS),
    _rule("xxe-default", "XML parser without DTD guard", "high",
          r"""etree\.fromstring\s*\(|XMLParser\s*\(|new\s+DocumentBuilder""",
          "Lead: confirm external entities are off (resolve_entities=False / FEATURE_SECURE_PROCESSING).", exts=PY | {".java"}),
    _rule("open-sink-eval", "setTimeout/setInterval with string", "high",
          r"""set(?:Timeout|Interval)\s*\(\s*["'`][^"'`]+["'`]\s*,""",
          "setTimeout/setInterval with a string argument is eval. Pass a function.", exts=JS),
    _rule("insecure-http", "http:// fetch for sensitive data", "low",
          r"""(?:requests\.(?:get|post)|fetch|axios\.(?:get|post))\s*\(\s*["']http://""",
          "Plain-HTTP outbound call. Use https:// and TLS verification.", exts=PY | JS),
    _rule("hardcoded-ip-allow", "Hardcoded IP allowlist in code", "low",
          r"""(?:allow(?:ed)?_ips|whitelist|allowlist)\s*[:=]\s*\[["']\d+\.\d+\.\d+\.\d+""",
          "Allowlisting by IP in code is brittle. Move to config; verify X-Forwarded-For only behind a trusted proxy."),
    _rule("cookie-samesite-none", "SameSite=None without Secure", "medium",
          r"""samesite\s*[:=]\s*["']?none(?![^;]*secure)""",
          "SameSite=None requires Secure. Otherwise the cookie is dropped or exposed."),
    _rule("hs256-static-secret", "JWT HS256 with literal secret", "high",
          r"""(?:HS256|sign).*["'](?:secret|mysecret|password|changeme|jwtsecret|key)["']""",
          "An HS256 JWT signed with a literal/common secret is forgeable. Load a long random secret from env; rotate."),
    # ── Go ──────────────────────────────────────────────────────────────────────
    _rule("go-exec-shell", "Go exec a shell", "high",
          r"""exec\.Command(?:Context)?\s*\(\s*(?:\w+\s*,\s*)?["'](?:sh|bash|/bin/sh|/bin/bash|cmd|powershell)\b""",
          "exec.Command with a shell runs a command string: injection if any part is user data. Pass the program and args directly.",
          exts=GO),
    _rule("go-sql-sprintf", "Go SQL built with Sprintf", "high",
          r"""(?:Query|QueryRow|Exec|QueryContext|ExecContext)\s*\([^)]*fmt\.Sprintf\s*\(""",
          "A query assembled with fmt.Sprintf interpolates data into SQL. Use placeholders ($1, ?) and args.", exts=GO),
    _rule("go-tls-insecure", "Go TLS verification off", "high", r"InsecureSkipVerify\s*:\s*true",
          "InsecureSkipVerify:true accepts any TLS certificate. Remove it.", exts=GO),
    _rule("go-weak-hash", "Go weak hash", "medium", r"\b(?:md5|sha1)\.(?:New|Sum)\s*\(",
          "MD5/SHA1 is broken for passwords or signatures. Use bcrypt/argon2 (passwords) or sha256+ (integrity).", exts=GO),
    _rule("go-template-html", "Go template.HTML", "medium", r"\btemplate\.HTML\s*\(",
          "template.HTML marks a string as safe HTML, skipping escaping. Never wrap user data in it.", exts=GO),
    # ── Ruby / Rails ──────────────────────────────────────────────────────────────
    _rule("ruby-shell", "Ruby shell execution", "high",
          r"""%x[\(\[{!/]|`[^`]*#\{|(?:^|[^.\w])system\s*\(\s*["'][^"']*#\{""",
          "Backticks, %x, or system() with string interpolation run a shell. Use an argument array.", exts=RUBY),
    _rule("ruby-yaml-load", "Ruby YAML.load", "high", r"\bYAML\.load\s*\(",
          "YAML.load can build arbitrary objects (deserialization RCE). Use YAML.safe_load.", exts=RUBY),
    _rule("ruby-marshal", "Ruby Marshal.load", "high", r"\bMarshal\.load\s*\(",
          "Marshal.load on untrusted bytes is RCE. Use JSON.", exts=RUBY),
    _rule("ruby-html-safe", "Rails html_safe / raw", "medium", r"\.html_safe\b|\braw\s*\(",
          "html_safe and raw() skip HTML escaping. Never wrap user content in them.", exts=RUBY),
    _rule("ruby-send-params", "Ruby send() on params", "high", r"\.(?:send|public_send)\s*\(\s*params\b",
          "Calling send() with a user-chosen method name lets a request invoke any method. Allowlist the names.", exts=RUBY),
    _rule("ruby-constantize", "Ruby constantize", "medium", r"\.constantize\b|\.const_get\s*\(",
          "constantize/const_get from input can instantiate arbitrary classes. Map to an allowlist.", exts=RUBY),
    # ── Java ──────────────────────────────────────────────────────────────────────
    _rule("java-exec", "Java Runtime.exec / ProcessBuilder", "high",
          r"Runtime\.getRuntime\(\)\s*\.\s*exec\s*\(|new\s+ProcessBuilder\s*\(",
          "Running a command string with request data is command injection. Pass an argument list and validate input.", exts=JAVA),
    _rule("java-deserialize", "Java native deserialization", "critical",
          r"new\s+ObjectInputStream\s*\(|\.readObject\s*\(\s*\)",
          "Deserializing untrusted bytes with ObjectInputStream is RCE. Use a data format (JSON) or a safe allowlist filter.", exts=JAVA),
    _rule("java-weak-hash", "Java weak hash", "medium",
          r"""MessageDigest\.getInstance\s*\(\s*["'](?:MD5|SHA-?1)["']""",
          "MD5/SHA1 is broken. Use SHA-256+ for integrity, bcrypt/argon2 for passwords.", exts=JAVA),
    _rule("java-trust-all", "Java trusts all certificates", "high",
          r"TrustAllCerts|trustAllCerts|checkServerTrusted\s*\([^)]*\)\s*(?:throws\s+\w+\s*)?\{\s*\}",
          "A TrustManager that accepts every certificate disables TLS. Remove it.", exts=JAVA),
    _rule("java-spring-cors-star", "Spring CORS origin *", "high",
          r"""@CrossOrigin\s*\(\s*(?:origins\s*=\s*)?["']\*["']|allowedOrigins\s*\(\s*["']\*["']""",
          "Origin * with Spring lets any site call the API. Allowlist origins explicitly.", exts=JAVA),
    # ── C# / .NET ─────────────────────────────────────────────────────────────────
    _rule("csharp-sql", "C# SQL built from strings", "high",
          r"""new\s+SqlCommand\s*\(\s*(?:\$"|"[^"]*"\s*\+)""",
          "SqlCommand built by interpolation/concatenation is injection. Use parameters (cmd.Parameters.Add).", exts=CSHARP),
    _rule("csharp-process", "C# Process.Start", "high", r"\bProcess\.Start\s*\(",
          "Process.Start with request data is command injection. Use ProcessStartInfo with an argument list.", exts=CSHARP),
    _rule("csharp-deserialize", "C# unsafe deserializer", "critical",
          r"\b(?:BinaryFormatter|LosFormatter|NetDataContractSerializer|ObjectStateFormatter|SoapFormatter)\b",
          "These .NET deserializers run code from attacker data (RCE). Use System.Text.Json.", exts=CSHARP),
    _rule("csharp-weak-rand", "C# System.Random for a secret", "medium",
          r"""(?:token|otp|reset|session|password|key)[^=\n]*=\s*new\s+Random\s*\(""",
          "System.Random is predictable. Use RandomNumberGenerator for tokens.", exts=CSHARP),
    _rule("csharp-tls-accept-all", "C# accepts all TLS certs", "high",
          r"ServerCertificateValidationCallback\s*(?:\+?=)|CertificateValidationCallback\s*=\s*delegate",
          "A certificate callback that returns true accepts any TLS certificate. Remove it.", exts=CSHARP),
    # ── Rust ──────────────────────────────────────────────────────────────────────
    _rule("rust-cmd-shell", "Rust Command spawns a shell", "high",
          r"""Command::new\s*\(\s*["'](?:sh|bash|/bin/sh|/bin/bash|cmd|powershell)["']""",
          "Running a shell with interpolated input is command injection. Pass the program and args directly.", exts=RUSTLANG),
    _rule("rust-sql-format", "Rust SQL built with format!", "high",
          r"(?:query|execute)\s*\(\s*&?format!\s*\(",
          "A query built with format! interpolates into SQL. Use the driver's bind parameters.", exts=RUSTLANG),
    # ── C / C++ ───────────────────────────────────────────────────────────────────
    _rule("c-unsafe-str", "Unsafe C string function", "high",
          r"\b(?:strcpy|strcat|gets|sprintf|vsprintf|scanf|stpcpy)\s*\(",
          "These write without a length bound: buffer overflow. Use the n-variants (strncpy, snprintf) or safer APIs.", exts=CFAM),
    _rule("c-system", "C system/popen", "high", r"\b(?:system|popen|execlp|execvp)\s*\(",
          "Running a shell with input is command injection. Use execve with a fixed path and argument array.", exts=CFAM),
    # ── Dockerfile ────────────────────────────────────────────────────────────────
    _rule("docker-pipe-sh", "Dockerfile pipes a download to a shell", "high",
          r"(?:curl|wget)\b[^|]*\|\s*(?:sudo\s+)?(?:bash|sh)\b",
          "Piping a fetched script straight into a shell runs unverified code at build time. Download, check a hash, then run.",
          exts=DOCKER),
    _rule("docker-from-latest", "Dockerfile FROM :latest / untagged", "low",
          r"^\s*FROM\s+\S+:latest\b", "An unpinned base image is not reproducible and can change under you. Pin a digest.",
          exts=DOCKER),
    _rule("docker-add-remote", "Dockerfile ADD from a URL", "medium", r"^\s*ADD\s+https?://",
          "ADD from a URL fetches unverified content. Use curl/wget with a checked hash, or COPY a vendored file.", exts=DOCKER),
    # ── Terraform ─────────────────────────────────────────────────────────────────
    _rule("tf-open-cidr", "Terraform open to 0.0.0.0/0", "high",
          r"""cidr_blocks\s*=\s*\[?\s*["']0\.0\.0\.0/0["']""",
          "A security group open to 0.0.0.0/0 exposes the port to the whole internet. Restrict the CIDR.", exts=TF),
    _rule("tf-public-acl", "Terraform public bucket ACL", "high",
          r"""acl\s*=\s*["']public-read(?:-write)?["']""",
          "A public-read(-write) bucket exposes (or lets anyone write) its objects. Keep it private; use signed URLs.", exts=TF),
    # ── Kubernetes / compose ──────────────────────────────────────────────────────
    _rule("k8s-privileged", "Privileged container", "high", r"privileged\s*:\s*true",
          "A privileged container can escape to the host. Drop it; grant only the capabilities needed.", exts=YAMLX),
    _rule("k8s-host-namespace", "Container shares a host namespace", "high",
          r"host(?:Network|PID|IPC)\s*:\s*true",
          "hostNetwork/hostPID/hostIPC break isolation from the node. Remove unless truly required.", exts=YAMLX),
    _rule("k8s-run-as-root", "Container runs as root", "medium", r"runAsUser\s*:\s*0\b",
          "runAsUser:0 runs as root inside the container. Use a non-root uid and runAsNonRoot:true.", exts=YAMLX),
    # ── GitHub Actions ────────────────────────────────────────────────────────────
    _rule("gha-script-injection", "GitHub Actions script injection", "high",
          r"\$\{\{\s*github\.event\.(?:issue|pull_request|comment|review|discussion|head_ref)\b[^}]*\}\}",
          "Interpolating github.event text into a run step is shell injection. Pass it through an env var and quote it.", exts=YAMLX),
    _rule("gha-pr-target", "GitHub Actions pull_request_target", "medium", r"\bpull_request_target\b",
          "pull_request_target runs with repo secrets on a fork's PR. Never check out and run untrusted PR code under it.", exts=YAMLX),
    # ── backdoors / obfuscated RCE ────────────────────────────────────────────────
    _rule("reverse-shell", "Reverse shell", "critical",
          r">&\s*/dev/tcp/|/dev/tcp/\d{1,3}\.|\bnc\s+(?:-\w+\s+)*-e\b|\bncat\s+[^|\n]*--exec\b",
          "A /dev/tcp or nc -e reverse shell is a backdoor. Remove it.", flags=0),
    _rule("encoded-eval", "Eval of decoded data", "critical",
          r"(?:eval|exec)\s*\(\s*(?:base64_decode|atob|Buffer\.from|codecs\.decode|gzinflate|str_rot13)\s*\(",
          "Running code decoded from base64/rot13 at runtime hides a payload: a classic backdoor. Remove it.", exts=PY | JS | PHP),
    _rule("php-superglobal-exec", "PHP runs a request value", "critical",
          r"(?:eval|assert|system|passthru|shell_exec|exec|popen|proc_open)\s*\(\s*\$_(?:GET|POST|REQUEST|COOKIE|SERVER)\b",
          "Executing a request parameter is a webshell. Remove it; never run request data.", exts=PHP),
    _rule("magic-auth-literal", "Auth compared to a hardcoded value", "high",
          r"""(?:password|passwd|pwd|secret|token|api[_-]?key|auth|otp)\s*(?:==|===)\s*["'][^"']{3,}["']""",
          "Comparing a credential to a literal is a hardcoded/backdoor check. Verify against a hashed, per-user secret.",
          exts=PY | JS | PHP | GO | RUBY | JAVA | CSHARP),
    # ── more secrets / keys ───────────────────────────────────────────────────────
    _rule("gcp-service-account", "GCP service account key", "high", r'"type"\s*:\s*"service_account"',
          "A Google service-account key file in the tree. Remove it, rotate the key, read credentials from the environment."),
    _rule("db-url-creds", "DB URL with inline password", "high",
          r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|mssql|mariadb)://[^:/\s]+:([^@/\s]{3,})@",
          "A database URL with an inline password is a committed credential. Use the environment; rotate it.", kind="secret"),
    _rule("npm-token", "npm token in source", "high", r"npm_[A-Za-z0-9]{36}",
          "An npm automation token in the tree. Revoke it.", flags=0),
    _rule("telegram-bot-token", "Telegram bot token", "high", r"\b\d{8,10}:AA[A-Za-z0-9_-]{32,}\b",
          "A Telegram bot token in the tree. Revoke it via BotFather.", flags=0),
    _rule("jwt-hardcoded", "Hardcoded JWT", "medium",
          r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
          "A literal JWT in source is a live token (and leaks its claims). Remove it; issue tokens at runtime.", flags=0),
)


def _severity_filter(name: str) -> set[str]:
    if name not in _RANK:
        return set(SEVERITIES)
    return {s for s in SEVERITIES if _RANK[s] <= _RANK[name]}


def _pseudo_suffix(path: Path) -> str:
    """The suffix a rule matches on: the file name for the special no-extension files, else the extension."""
    if path.name.endswith(".blade.php"):
        return ".blade"
    if path.name in SPECIAL_NAMES:
        return path.name
    return path.suffix.lower()


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        suffix = _pseudo_suffix(path)
        if suffix not in CODE_EXTS:
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        yield path, suffix


def scan_file(path: Path, suffix: str, root: Path) -> list[dict]:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    if b"\x00" in raw[:4096]:
        return []
    text = raw.decode("utf-8", errors="replace")
    rel = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
    out: list[dict] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if len(line) > MAX_LINE_CHARS:
            continue
        stripped = line.rstrip()
        if stripped.endswith("# nosec") or stripped.endswith("// nosec"):
            continue
        for rule in RULES:
            if rule.exts is not None and suffix not in rule.exts:
                continue
            match = rule.pattern.search(line)
            if not match:
                continue
            if rule.kind == "secret":
                value = match.group(1) if match.groups() else ""
                if _PLACEHOLDER.search(value) or len(set(value)) <= 2:
                    continue
            out.append({
                "severity": rule.severity, "class": rule.cls, "rule": rule.rid,
                "file": rel, "line": lineno, "code": line.strip()[:200], "note": rule.note,
            })
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan for dangerous code patterns (redhat skill).")
    parser.add_argument("path", nargs="?", default=".", help="Directory or file to scan (default: .)")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    parser.add_argument("--min", default="low", choices=SEVERITIES, help="Lowest severity to report.")
    args = parser.parse_args()

    root = Path(args.path).resolve()
    wanted = _severity_filter(args.min)
    findings: list[dict] = []
    if root.is_file():
        suffix = _pseudo_suffix(root)
        findings = scan_file(root, suffix, root.parent)
    else:
        for path, suffix in iter_files(root):
            findings.extend(scan_file(path, suffix, root))
    findings = [f for f in findings if f["severity"] in wanted]
    findings.sort(key=lambda f: (_RANK[f["severity"]], f["file"], f["line"]))

    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITIES}
    if args.json:
        print(json.dumps({"total": len(findings), "counts": counts, "findings": findings}, ensure_ascii=False, indent=1))
        return 0

    if not findings:
        print("No dangerous patterns matched. The grep floor is clean — now do the parts a grep cannot see:")
        print("  missing authorization / IDOR, broken auth and sessions, business-logic flaws, dependency CVEs.")
        return 0
    width = max(len(f["class"]) for f in findings)
    last = ""
    for f in findings:
        if f["severity"] != last:
            print(f"\n== {f['severity'].upper()} ==")
            last = f["severity"]
        print(f"  {f['class']:<{width}}  {f['file']}:{f['line']}")
        print(f"  {'':<{width}}  {f['code']}")
    summary = ", ".join(f"{counts[s]} {s}" for s in SEVERITIES if counts[s])
    print(f"\n{len(findings)} lead(s): {summary}.")
    print("Each is a lead, not a verdict: confirm by reading the code and exploiting the running app. "
          "A grep cannot see missing authz, IDOR, or logic flaws — check those by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
