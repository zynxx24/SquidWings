# Who attacks your web app today

The baseline assumption has flipped. A decade ago the attacker was a human with a terminal and Burp; today the first visitor to any new login page is a bot. Treat the app like it is already being tested, every minute, by a distributed autonomous system. If the defence relies on anyone paying attention, it loses.

## Four kinds of attacker, running in parallel

**1) Credential-stuffing botnets.** Combo lists from breaches get replayed against every login endpoint on the internet. They spread across tens of thousands of residential IPs so per-IP rate limits barely slow them. They target ~1% success rate; against a small site that is still thousands of accounts. They succeed when:
- the app accepts 100 logins/second without 429 or backoff,
- login responds differently for valid vs invalid usernames (so the bot filters its wordlist),
- passwords from known breaches are allowed,
- there is no MFA (or MFA can be bypassed through the password-reset path),
- old sessions never expire, so a successful login stays useful forever.

**2) Scrape farms.** Public endpoints get fetched continuously: sitemaps, listing APIs, GraphQL (with introspection), OpenAPI schemas. They extract data to resell, train models, or map every writable endpoint. They succeed when:
- schema docs ship to production unauthenticated,
- GraphQL introspection and batching are on,
- large list endpoints have no pagination cap or per-IP cost,
- the homepage ships JS bundles that contain API keys.

**3) Autonomous AI pentesters.** PentestGPT-style agents, Nuclei, Katana and their successors drive a loop: recon -> enumerate -> fuzz -> attempt exploit -> move on. They do not get bored. They hit every class the OWASP top 10 covers plus the modern bypasses (JWT confusion, host-header, proto pollution, SSTI, SSRF, IDOR). They succeed when:
- debug pages or stack traces leak on a bad input,
- a dotfile (.env, .git/config) is reachable,
- any API endpoint returns records without an owner check,
- a Host header or `X-Forwarded-Host` is reflected,
- lodash/express/etc. versions have known CVEs.

**4) Prompt-injection attackers (new in 2024+).** If the app has an AI feature - chatbot, summariser, agent, RAG - the model itself is attack surface:
- direct injection: user tells the model to ignore its rules,
- indirect: a document, email, or URL the model reads carries instructions,
- tool abuse: the model is coaxed into calling a tool (file read, HTTP, SQL) it should not,
- context leak: the model repeats the system prompt, which contained a secret,
- cost drain: a huge or infinite input runs up the bill.

## What they automate end to end

```
discover  ->  enumerate  ->  fingerprint  ->  attack  ->  pivot
(DNS,       (dirb/ffuf,     (what stack?,     (classes   (another
 Shodan,    sitemap,         header bleed)     above)     subdomain,
 waybackur, OpenAPI)                                      another
 Censys)                                                  account)
```

Each step runs automatically. The attacker needs none of them to work on your box in particular; they will work on *some* box in the 10k they are hitting tonight.

## What "defence" means against them

- **No perimeter bugs**: no dotfiles served, no debug page in prod, no stack traces, no admin panel reachable without auth, no secrets in the JS bundle, no sample keys in git.
- **Deny by default**: every data route checks both authentication and ownership; actuators and admin gated by real auth.
- **Rate limits that bite**: per-IP and per-account; exponential backoff; lockout; CAPTCHA or Turnstile on abuse signals; HIBP breached-password check on login and reset.
- **Boring endpoints**: identical responses for valid and invalid usernames (status, body shape, timing); no enumeration via error messages.
- **Short-lived credentials**: sessions rotate on login, expire; JWTs under one hour; refresh tokens.
- **Modern bypass defence**: strict Host header allowlist; no `X-Forwarded-*` trust from untrusted edges; JWT `alg` pinned; GraphQL introspection off and query complexity capped; prototype-pollution-safe libraries; proxy/backend request-framing aligned.
- **AI defence**: untrusted text stays data, never instructions; delimited user content; tools gated by per-caller auth; output classifier; token/cost caps per request and per account; nothing secret in the system prompt.
- **Supply chain**: lockfiles current, `npm audit`/`pip-audit` clean, reserved internal package names.

## The red-team posture

You cannot catch a continuous automated attacker by looking once. The redhat skill mimics what the bots do - continuously, before shipping - and insists the dynamic probes pass before any "selesai" claim. Classic OWASP alone is not enough: the tests include credential stuffing resilience, scrape/API discovery, JS secret scrape, prompt injection, and tool abuse. See `attack-procedure.md` for the exact order and `pre-ship-gate.md` for the minimum bar.
