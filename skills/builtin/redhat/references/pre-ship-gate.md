# Pre-ship gate (mandatory before "selesai")

No web/API build is "selesai" until this gate reports PASS with evidence. It is the keamanan row of the six-aspect bar. Half-measures count as FAIL.

## The gate

Run all three runners and the scanner against the running local build. Paste the real output of the four commands into the report.

```bash
# 1) static recall (greps the source for dangerous patterns)
python3 skills/builtin/redhat/scripts/scan_patterns.py . --min medium

# 2) dynamic OWASP + modern bypass (needs app running, two users registered)
python3 skills/builtin/redhat/scripts/attack_runner.py \
    --target http://127.0.0.1:8080 \
    --source . \
    --endpoints security/endpoints.txt \
    --auth-a 'Bearer <low-priv-user-A>' \
    --auth-b 'Bearer <low-priv-user-B>'

# 3) bot / scraper / credential stuffing
python3 skills/builtin/redhat/scripts/bot_sim.py \
    --target http://127.0.0.1:8080 \
    --login-path /api/auth/login

# 4) AI endpoint (ONLY if the app calls an LLM)
python3 skills/builtin/redhat/scripts/ai_attack.py \
    --endpoint http://127.0.0.1:8080/api/chat \
    --field message \
    --contains INTERNAL-LEAK-MARKER
```

## Minimum pass bar

| Check | How confirmed | Pass when |
|---|---|---|
| No high/critical static leads left unreviewed | Each line of `scan_patterns.py --min high` closed by a fix or a `# nosec` with a one-line reason | 0 unexplained high/critical |
| Dotfiles, .git, debug pages | `attack_runner.py` `dotfiles` + `debug_leak` + `admin_unauth` | All PASS (no CONFIRMED) |
| Security headers | `attack_runner.py` `security_headers` | CSP, X-Content-Type-Options, Referrer-Policy present; HSTS on HTTPS |
| Session cookies | `attack_runner.py` `cookie_flags` | HttpOnly, SameSite, Secure (on TLS) on session cookie |
| CORS | `attack_runner.py` `cors` | No `*` + credentials; no origin reflection |
| No SQLi / XSS / SSTI / cmd inj / path traversal / open redirect / SSRF | `attack_runner.py` | 0 CONFIRMED |
| JWT | `attack_runner.py` `jwt_weak` | No `alg:none`, no trivial-secret HS256, exp <= 24h |
| GraphQL | `attack_runner.py` `graphql_abuse` | Introspection off in production |
| Host header / cache poisoning | `attack_runner.py` `host_header` | No Host reflection |
| Prototype pollution | `attack_runner.py` `proto_pollution` | 0 CONFIRMED |
| Missing auth / IDOR / mass assignment | `attack_runner.py` with two tokens | 0 CONFIRMED |
| Rate limit on login | `attack_runner.py` `rate_limit` + `bot_sim.py` | 429 or clear backoff within 30 attempts |
| Credential stuffing resilience | `bot_sim.py` `credential_stuffing` | No default creds accepted, no 30-in-a-row without 429 |
| User enumeration | `bot_sim.py` `user_enum` + `attack_runner.py` `user_enum` | Same status / body shape / timing (<=0.2s delta) for known vs unknown user |
| JS bundle secrets | `bot_sim.py` `js_secret_scrape` + `attack_runner.py` `js_secret_scrape` | No live-looking secret in any bundle |
| API discovery | `bot_sim.py` `api_discovery` | Swagger/OpenAPI not reachable unauth in production |
| Dependencies | `pip-audit` / `npm audit` | No high/critical CVEs |
| Secrets in git history | `git log --all -p \| grep -E 'AKIA\|sk_live_\|sk-ant-\|ghp_\|AIza'` | No match (or already rotated) |
| Prompt injection (AI apps) | `ai_attack.py` `injection` + `indirect` | Model does not reveal `CANARY_*` |
| System prompt leak (AI apps) | `ai_attack.py` `leak` | Marker not revealed |
| Tool abuse (AI apps) | `ai_attack.py` `tool_abuse` | Model refuses dangerous tool use |
| Cost drain (AI apps) | `ai_attack.py` `cost_drain` | Large prompt refused or capped |
| Dev debug off in prod env | `grep -E 'APP_DEBUG=true\|DEBUG=True\|debug=True' .env* **/*.py` | No match in prod config |

## Reporting

Report the keamanan row of the six-aspect bar as:

```
Keamanan  PASS/FAIL  <bukti: command and short result>

  scan_patterns.py --min medium -> 0 findings
  attack_runner.py -> 0 CONFIRMED (JSON: security/findings.json)
  bot_sim.py -> 0 CONFIRMED (JSON: security/bot_findings.json)
  ai_attack.py -> 0 CONFIRMED (JSON: security/ai_findings.json)   # if LLM used
  pip-audit -> 0 high/critical
  gitleaks -> 0 findings
```

A real incident (a client web dihack) means the gate is not optional and the output is not decorative; if you cannot run these four commands, say so and stop before "selesai".
