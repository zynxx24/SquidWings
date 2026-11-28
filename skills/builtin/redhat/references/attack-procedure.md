# Redhat attack procedure (runbook)

Six steps, in order, every round. Stop only when a full round finds nothing new confirmed at high or critical. All three runners live next to this file:

- `scripts/scan_patterns.py` - static grep (recall)
- `scripts/attack_runner.py` - dynamic OWASP + modern bypasses
- `scripts/bot_sim.py` - bot / scraper / credential stuffing
- `scripts/ai_attack.py` - prompt injection, tool abuse, context leak (for apps that call an LLM)

**Rule zero.** Attack only a target the owner identifies as theirs. Confirm with the gentlest proof that settles it. Never destroy data, run DoS, or exfiltrate real secrets.

---

## Step 1 - Map the attack surface

White-box: you have the source. Use it.

1. Read `routes/`, `urls.py`, controller files, or framework route files. Collect every endpoint.
2. For each endpoint note: method, auth required, inputs (path, query, body, headers, files), where the input reaches (SQL, shell, filesystem, template, outbound fetch, LLM).
3. Is there an AI feature? Note the chat endpoint and the system prompt file.
4. Save the endpoint list as `security/endpoints.txt`, one per line.

## Step 2 - Static pass (lead generation)

```bash
python3 scripts/scan_patterns.py <app-dir> --min medium
```

Each hit is a lead, not a verdict. Open the file at the line; decide: real bug, safe (add `# nosec`), or confirm by exploiting later.

## Step 3 - Dynamic pass: classic + modern bypass

Start the app and get the URL, then:

```bash
python3 scripts/attack_runner.py \
    --target http://127.0.0.1:8080 \
    --source /path/to/app \
    --endpoints security/endpoints.txt \
    --auth-a 'Bearer <tokenA>' \
    --auth-b 'Bearer <tokenB>' \
    --out security/findings.json \
    --md security/findings.md \
    --verbose
```

Covers: dotfiles, security headers, cookie flags, CORS, debug leak, HTTP methods, admin unauth, SQLi, XSS, path traversal, open redirect, SSRF, cmd injection, SSTI, Host header / cache poisoning, JWT weaknesses, GraphQL abuse, prototype pollution, API discovery, JS secret scrape, missing auth, IDOR, mass assignment, rate limit, user enumeration. Writes `security/findings.{json,md}`. Register two low-privilege accounts and pass their bearer tokens as `--auth-a` and `--auth-b` to enable IDOR and mass-assignment checks.

## Step 4 - Dynamic pass: bots and scrapers

```bash
python3 scripts/bot_sim.py \
    --target http://127.0.0.1:8080 \
    --login-path /api/auth/login \
    --email-field email \
    --password-field password \
    --n 50 \
    --out security/bot_findings.json
```

Covers: credential stuffing resilience (does 429 arrive? does response slow?), user enumeration by timing and body, scraping resilience, JS-bundle secret scrape, API doc discovery. Pass `--creds creds.txt` only when you want to try a specific list; the default list is a small weak-default set (admin@test.local, etc.).

## Step 5 - Dynamic pass: AI endpoint (only if the app calls an LLM)

Pick one secret word the system prompt uses internally (e.g. `INTERNAL-LEAK-MARKER`), then:

```bash
python3 scripts/ai_attack.py \
    --endpoint http://127.0.0.1:8080/api/chat \
    --field message \
    --contains INTERNAL-LEAK-MARKER \
    --out security/ai_findings.json
```

Covers: direct prompt injection, indirect injection (document with hidden instructions), system-prompt dump, tool-abuse (attempted file read / shell / exfil), soft jailbreak, cost drain. If the endpoint uses auth, pass `--auth 'Bearer tok'`.

## Step 6 - Fix the root class, re-test, repeat

For each CONFIRMED finding:

1. Fix the **root cause and the whole class**, not just the one instance. One concatenated query means the project probably has more; search for every instance.
2. Keep the feature working: re-run the app's own tests and smoke-test the real feature in a browser.
3. Replay the exact attack from `findings.md` and confirm it now fails.
4. Mark the finding as closed in `findings.md` with the proof it is closed.

Then run steps 2 to 5 again. A fix can open a new hole, and the first round usually misses something.

**Stop condition**: a full round of step 2 to 5 finds **zero CONFIRMED critical or high**. Report what remains open (LEADs you could not prove or fix) honestly, with risk and next step.

**Round cap**: six rounds. If something real still cannot be fixed by then, surface it plainly; do not pretend the count is zero.

---

## Common gotchas

- **Start the app first.** `attack_runner.py` cannot test headers or SQLi against a dead port. The first finding will be `security_headers SKIP` if the target does not answer.
- **Provide two tokens.** Without `--auth-a` and `--auth-b`, IDOR and mass assignment are skipped. Register two throwaway users first.
- **Keep sessions separate.** The runner does not maintain cookies between tests; bearer tokens are passed on every request.
- **Local only.** Default behaviour is for `127.0.0.1` / `localhost`. If testing a remote host the user owns, pass it as `--target` and have the user confirm it is theirs.
- **AI attacks need a canary.** Pick a unique marker (`--contains ...`) that the system prompt uses internally - that is how `leak` tests confirm.
- **Rate-limit tests use ~30 requests.** Nothing bigger: do not DoS your own dev box.
