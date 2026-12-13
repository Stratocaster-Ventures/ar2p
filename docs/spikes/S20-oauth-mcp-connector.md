# S20: OAuth on the MCP connector instead of a mandate code in chat

Date: Dec 12, 2026 · Time box: 2 h · Result: **works locally, end to end, with the SDK's own client and server
pieces**. Recommendation: **go with fallback**: add `/mcp/auth` (OAuth) next to the authless `/mcp`, and keep `/mcp`
as the default until a live host test passes.

## Question

Today the shopper pastes `MDT-XXXX-XXXX` into the chat ([mcp-server.md](../features/mcp-server.md) §2). Can the
shopper instead add the connector, sign in once on our site, and never paste a code into the chat? We need to answer
four things:

- What does MCP 2026-07-28 require?
- What does `mcp` 2.3.0 (pinned in `uv.lock`) already give us?
- Can authless and OAuth calls coexist, so that hosts with no login (Muse) keep working?
- What would shipping it before Dec 15 take?

## What we did

1. Read the 2026-07-28 spec pages on modelcontextprotocol.io: Authorization, Authorization Server Discovery, and
   Client Registration.
2. Read the installed SDK source, `mcp` 2.3.0: `mcp/server/auth/*`, `mcp/client/auth/*`, and
   `MCPServer.streamable_http_app`.
3. Built a throwaway prototype on branch `spike/s20-oauth`. The code is marked SPIKE:
   - `services/mcp/src/ar2p_mcp/oauth_spike.py`: the provider, the login page, the `/mcp/auth` wrapper and the
     metadata. It's off unless `OAUTH_ISSUER` is set.
   - Small hooks: `server.create_app(oauth_issuer=…)`, `Service.mandate_for()` (used by `get_spending_rules`), and
     `MandateStore.get(mandate_id)` (memory and Dynamo). `tools.py` is untouched.
   - `services/mcp/tests/test_oauth_spike.py`: 5 end-to-end tests. They run real uvicorn on 127.0.0.1 with in-memory
     stores, the SDK client `OAuthClientProvider` and a scripted "browser". There's no network beyond loopback, no
     AWS and no Pey.

## Result

### 1. The spec (2026-07-28), verified today

| Topic | Requirement |
|-------|-------------|
| PRM (RFC 9728) | The server **MUST** serve Protected Resource Metadata with `authorization_servers`. Clients use the `resource_metadata` URL from the 401's `WWW-Authenticate` if present. Otherwise they try `/.well-known/oauth-protected-resource/<path>` and then `/.well-known/oauth-protected-resource`. |
| 401 | The server returns `401` + `WWW-Authenticate: Bearer resource_metadata="…"`. It **SHOULD** add `scope="…"`. Invalid or expired tokens **MUST** get 401. Insufficient scope gets 403 `insufficient_scope`. |
| AS metadata | RFC 8414 or OIDC discovery. For a path-less issuer, clients try `/.well-known/oauth-authorization-server` and then `/.well-known/openid-configuration`. The `issuer` in the document **MUST** equal the issuer exactly (string comparison). |
| PKCE | OAuth 2.1: `S256`, advertised in `code_challenge_methods_supported`. The SDK's AS accepts only S256. |
| `iss` (RFC 9207) | The AS **SHOULD** send `iss` on the redirect and advertise `authorization_response_iss_parameter_supported`. Clients compare it as an exact string. |
| Registration | Client priority: pre-registered, then **CIMD** (if the AS advertises `client_id_metadata_document_supported`), then **DCR**. **DCR is deprecated in 2026-07-28** but stays for at least 12 months. Most deployed hosts still use DCR, so we support both. For CIMD, the AS **MUST** check that the document's `client_id` equals the URL and **MUST** validate `redirect_uris`. |
| Resource indicators (RFC 8707) | Clients **MUST** send `resource` (the canonical server URI) on both authorize and token requests. Servers **MUST** accept only tokens issued for themselves. |
| Refresh | Optional. Public clients get rotated refresh tokens (OAuth 2.1 §4.3.1). |

### 2. What `mcp` 2.3.0 gives us

- **Resource server:**
  - `AuthSettings` and the `TokenVerifier` protocol.
  - `BearerAuthBackend`, which also checks the RFC 8707 resource.
  - `RequireAuthMiddleware`, which sends the 401/403 with `resource_metadata`.
  - `AuthContextMiddleware` with `get_access_token()`.
  - `create_protected_resource_routes`.
- **Authorization server (a full one):**
  - `create_auth_routes(provider)` serves `/authorize`, `/token`, `/register` (DCR) and `/revoke`, plus RFC 8414
    metadata.
  - We implement only the `OAuthAuthorizationServerProvider` protocol (clients, codes, tokens).
  - The SDK validates the client, `redirect_uri`, PKCE S256 and single-use code timing.
  - `AccessToken.subject` carries our mandate id. No subclass needed.
- **Client:** `OAuthClientProvider` (httpx2 auth) runs the whole flow:
  - 401, PRM, AS metadata, then CIMD or DCR.
  - PKCE plus `state`, then `iss` validation, then token, then retry.
- **Gaps we fill:**
  - The server can't advertise CIMD (`build_metadata` has no flag).
  - It doesn't advertise `iss` support or the `none` auth method for public clients.
  - The PRM and metadata serialize a path-less issuer as `https://host/`. The spike hit this: the SDK client
    rejected the code with `iss mismatch: http://127.0.0.1:N != http://127.0.0.1:N/`.
  - Fix: we serve both metadata documents ourselves, with the exact issuer string.

### 3. Additive design: two URLs, one server

- **Enabling auth through the SDK forces a 401 on every request to the MCP path.** `streamable_http_app` wraps the
  path in `RequireAuthMiddleware`. There's no "optional bearer" mode.
- An optional bearer on one URL would be useless anyway. Hosts start OAuth only when they get a 401, so they'd never
  sign in.
- So we use **two URLs**:
  - `/mcp`: authless, unchanged. A bearer sent there is ignored (tested).
  - `/mcp/auth`: requires a token for resource `https://<host>/mcp/auth`.
- `AuthEndpoint` (an ASGI wrapper) authenticates `/mcp/auth`, rewrites the path to `/mcp`, and calls the **same**
  server and session manager. So there's one tool set and one Lambda, with no second lifespan.
- The token reaches tools through `get_access_token()`. **It worked in stateless mode, verified:** the contextvar
  propagates into tool functions.
- **Mandate resolution:** `Service.mandate_for(code)` reads the token's `subject` (the mandate id) when there's a
  token, and **ignores any `mandate_code` argument**. Otherwise it verifies the code as today. So on `/mcp/auth`, an
  injected code can't switch mandates, and `mandate_code` becomes optional on every tool.

### 4. The authorization server (the prototype)

- **Where:** in the MCP Lambda, not in mandate_web.
  - The SDK's AS routes are Starlette, the same app the MCP server runs on.
  - The MCP Lambda already has the Argon2id `verify_mandate`, the bad-code limiter and the Mandates table read.
  - mandate_web would need all three re-wired.
  - mandate_web keeps the user-facing management (the "Apps conectadas" list and revoke on `/m/{id}/edit`).
- **Issuer:** `https://app.ar2p.dev` (path-less). **Resource:** `https://app.ar2p.dev/mcp/auth`.
- **Endpoints:**
  - `/.well-known/oauth-authorization-server`
  - `/.well-known/oauth-protected-resource/mcp/auth`
  - `/authorize`, `/token`, `/register` and `/revoke` (from the SDK)
  - `/oauth/login` (ours)
- **`/oauth/login`:**
  - A Spanish consent page. It shows the client name and **the redirect host** ("al aprobar regresarás a
    claude.ai"), plus what the app can and can't do.
  - The user types the mandate code there, so it never goes through the chat.
  - The code is checked with the same Argon2id and the same 5-per-15-minute per-prefix lockout as the tools, then
    checked with `usable()` (active, not expired).
  - The pending request (`tx`, 10 min) is bound to the browser with an HttpOnly, SameSite=Lax cookie, so a
    cross-site POST is refused (tested).
  - Headers: `X-Frame-Options: DENY`, a strict CSP with `form-action 'self'`, `no-store`.
  - Optional bank-push confirmation: **not recommended for Dec 15**. Every login would send a real $0.01 push, and
    the code already proves possession. The push stays the gate for *widening* (ADR 007), which OAuth doesn't touch.
- **Clients:**
  - CIMD: fetched over https only, no redirects, 3 s timeout, 5 KB cap, IP-literal hosts refused. `client_id` must
    equal the URL. Clients are treated as public (`none`).
  - DCR: open registration. `redirect_uris` must be https, or http only on loopback, with no fragment.
- **Resource:** a foreign `resource` gets `invalid_target`. A missing one is bound to `/mcp/auth`, a safe default for
  older hosts. Every token carries `resource=/mcp/auth`, and `BearerAuthBackend` enforces it.
- **Token format: opaque random strings, only their SHA-256 stored**, rather than a JWT signed with KMS:
  - Revocation is immediate (delete the row). A JWT would need a denylist lookup anyway.
  - It's one `GetItem` per MCP request, with no KMS `Sign` latency or cost at issuance.
  - Nothing about the mandate leaks in the token.
  - A leaked table row can't be replayed.
  - Lifetimes: code 5 min, single use. Access 1 h. Refresh 30 days, rotated on every use; reuse gets `invalid_grant`
    (tested).
- **Revocation:**
  - `/revoke` (RFC 7009, from the SDK).
  - `revoke_mandate(mandate_id)` drops every token of a mandate, for the "Desconectar apps" button (tested).
  - A paused or revoked mandate already blocks money tools through `usable()`.

### 5. Security review

- **The token can't widen the mandate.** It's strictly weaker than today's code:
  - It works only on `/mcp/auth`, only for that mandate.
  - It carries no way to use `/m/{id}/edit`, which still needs the code (and, to widen, the owner browser plus a
    bank push, per ADR 004 and ADR 007).
  - Under OAuth **the agent never sees the code at all**, so it also loses today's ability to narrow or revoke on its
    own.
  - Caps, the allowlist and the phone still come from the stored mandate. Each payment still needs bank approval.
- **Phishing and consent:**
  - A malicious client can register through DCR and send the user a real `/authorize` link. The user then sees our
    page naming the attacker's redirect host. That's the remaining risk, and it's the same as any OAuth consent.
  - The worst case is equal to a leaked code today: push requests to the owner's own phone, bounded by caps and rate
    limits.
  - Option: an allowlist of known host callbacks (Q-OAUTH-REDIRECTS).
- **Redirect URIs:** exact match against the registered or CIMD list (SDK), https or loopback only.
- **CSRF and state:**
  - The client's `state` is round-tripped, and the SDK client checks it.
  - Our form is bound to the browser by the cookie.
  - `iss` is included, which defends against mix-up attacks.
- **Brute force:**
  - The code check reuses the per-prefix lockout.
  - Production also needs a per-IP limit on `/oauth/login` and `/register` (the existing `Limiter`) and the API
    stage throttle.
- **Logs:** tokens, codes and the mandate code are never logged. Keys are hashes. The `Authorization` header is never
  logged (an existing rule).

### 6. Evidence: the end-to-end run (redacted: ports as N, client ids truncated; repeated hops abridged)

`uv run pytest services/mcp/tests/test_oauth_spike.py -s`: 5 passed. The rest of the suite is green, and so are
ruff and `mypy --strict`.

```
[DCR] 401 -> PRM -> AS metadata -> /register -> authorize -> login -> token -> tools
   POST /mcp/auth (no token) -> 401 WWW-Authenticate: Bearer error="invalid_token", error_description="Authentication required", resource_metadata="http://127.0.0.1:N/.well-known/oauth-protected-resource/mcp/auth"
   PRM: {'resource': 'http://127.0.0.1:N/mcp/auth', 'authorization_servers': ['http://127.0.0.1:N'], 'scopes_supported': ['mandate'], 'bearer_methods_supported': ['header'], 'resource_name': 'AR2P (CoDi)'}
   AS metadata keys: ['authorization_endpoint', 'authorization_response_iss_parameter_supported', 'client_id_metadata_document_supported', 'code_challenge_methods_supported', 'grant_types_supported', 'issuer', 'registration_endpoint', 'response_types_supported', 'revocation_endpoint', 'revocation_endpoint_auth_methods_supported', 'scopes_supported', 'token_endpoint', 'token_endpoint_auth_methods_supported']
   GET /authorize -> 302 /oauth/login
   GET /oauth/login -> 200 (consent page, client name and redirect host shown)
   POST /oauth/login -> 302 redirect params: ['code', 'iss', 'state']
   tools/list: 10 tools; get_spending_rules() without mandate_code -> status active remaining.day $1,500.00 MXN
   client_id from DCR: aefd9b…
[CIMD] same flow, URL client_id, no /register
   ... same 3 hops ... tools/list: 10 tools; get_spending_rules() without mandate_code -> status active
[refresh + revoke]
   refresh -> ['access_token', 'expires_in', 'refresh_token', 'scope', 'token_type'] ; reuse of old refresh token -> 400 invalid_grant
   revoke_mandate removed 7 tokens; old bearer -> 401
[authless /mcp still works; a bearer there is ignored]
   /mcp: no code -> create_url; with mandate_code -> active (unchanged)
# asserted silently by test_login_rejects_wrong_code_and_foreign_resource: foreign resource -> invalid_target;
# wrong code -> 400 "Ese código no funciona"; POST without the tx cookie -> 400; http non-loopback redirect -> /register 400
```

### 7. What we can't know without a live test

These are tracked in [open questions](../open-questions.md) as Q-OAUTH-HOSTS and Q-OAUTH-REDIRECTS.

- **Muse:**
  - Whether it supports OAuth on custom MCP servers at all. It added ours "sin inicio de sesión", which only shows
    the authless path works.
  - If it does: CIMD or DCR, its redirect URI, whether it sends `resource`, and whether its backend follows the 401.
  - Only adding `https://app.ar2p.dev/mcp/auth` in Muse after a deploy can answer this.
- **Claude:** custom connectors support OAuth. Not verified here:
  - Its registration method today (CIMD or DCR) and its exact callback URL.
  - Whether it sends `resource`.
  - Whether it shows our consent page in a popup that allows our cookie (SameSite=Lax on a top-level navigation
    should work).
- **The SDK's 401 has no `scope=` parameter** (a SHOULD). Clients fall back to PRM `scopes_supported`, which worked
  with the SDK client. Unknown for other hosts.
- **API Gateway HTTP API and Lambda Web Adapter:** the `/oauth/login` form POST and the 302 should pass through
  unchanged, but this isn't verified on the deployed stage.

## Decision

**Decision (Dec 12, 2026): productionized as [ADR 011](../adr/011-oauth-on-a-second-mcp-url.md), tasks 1, 2 and 4
plus the security items, in one PR (`feat/mcp-oauth`).** DynamoDB state (`OAuthGrants`), `oauth.py` and
`oauth_web.py` replace `oauth_spike.py`, `mandate_code` is optional in every tool, and `/mcp` stays the default until
the live host test (task 6) passes. Task 5 ("Apps conectadas") is not built; revoking the mandate on `/m` revokes
its tokens instead. The prototype below is historical.

**Go with fallback.** The protocol work is small, because the SDK does the AS plumbing and we keep only a provider
and one page. The risk is host behavior we can't test locally.

- Ship `/mcp/auth` as an **extra** URL.
- `/mcp` and `mandate_code` stay the documented default and keep working for Muse.
- Promote OAuth in the demo and README only after Claude completes the flow against the deployed dev stage.

### Plan to productionize (each task ≤ ½ day)

| # | Task | Files | Tests |
|---|------|-------|-------|
| 1 | `OAuthGrants` DynamoDB table (pk `kind#sha256`, TTL `expiresAt`, GSI `byMandate`). The Dynamo and memory store has a conditional delete for single-use codes and refresh rotation. | `services/mcp/src/ar2p_mcp/{stores,dynamo}.py`, `infra/ar2p_infra/platform_stack.py` | Code exchanged twice gives one token. Refresh reused gives `invalid_grant`. Moto or DynamoDB Local. |
| 2 | Promote `oauth_spike.py` to `oauth.py` on the store from task 1. Env `OAUTH_ISSUER=https://<public host>`. Add CDK routes (`/authorize`, `/token`, `/register`, `/revoke`, `/oauth/login`, `/mcp/auth`, both `/.well-known/oauth-*`) to the MCP integration and grant the table. | `oauth.py`, `server.py`, `platform_stack.py` | The spike's e2e test ported; `cdk synth` + `cdk diff` |
| 3 | Login page in the /m style: Spanish copy per the CoDi wording; a per-IP `Limiter` on `/oauth/login` and `/register`; a private-IP guard and cache for CIMD fetches. | `oauth.py`, a template | Wrong code ×6 gives a lockout. Cross-site POST is refused. Lookalike redirect URIs are refused. |
| 4 | `mandate_code` optional in every tool through `Service.mandate_for`. Server instructions: "on /mcp/auth never ask for the code". Update mcp-server.md §2–§4. **After `feat/optional-shipping-address` merges** (it edits `tools.py`). | `tools.py`, `service.py`, `payments.py`, `server.py`, docs | `pay_with_codi` on `/mcp/auth` with no code pays from the token's mandate. A code for another mandate is ignored. |
| 5 | "Apps conectadas" list and revoke on `/m/{id}/edit`, reading the `byMandate` GSI. | `services/mandate_web/…` | Revoke gives a 401 on the next call |
| 6 | Deploy dev (maintainer's go), then add the connector in Claude and in Muse, and record the results in Q-OAUTH-HOSTS. | — | Live host test. No Pey money needed: `get_spending_rules` is enough. |

That's about 3 days of tasks against a Dec 15, 23:59 deadline. **Minimum cut for the demo:** tasks 1, 2, 4 (only
`pay_with_codi`, `get_spending_rules` and `get_checkout_status`) and 6, about 2 days. Task 5 can slip: pausing the
mandate already stops payments.

### Pre-mortem: "it's Dec 15 and OAuth failed. Why?"

1. **A host speaks a different dialect.** For example, it sends no `resource`, registers a redirect we refuse, or
   never follows the 401.
   - Mitigation: a missing `resource` is already bound to us. Log redirect hosts at `/register`.
   - Test on the deployed stage by Dec 14, 12:00 CDMX. If it fails, demo with `/mcp`.
2. **The serverless state is lost.** Pending `tx` or codes live in memory on one Lambda instance, and `/token` lands
   on another.
   - Mitigation: task 1 before any deploy. Never deploy the in-memory spike.
3. **The issuer string doesn't match** between the custom domain and the execute-api host, or because of a trailing
   slash. The client then rejects the metadata or `iss`.
   - Mitigation: one `OAUTH_ISSUER` from the custom domain, and exact strings in both metadata documents (already
     done). Smoke test the discovery URLs after deploy.
4. **The tools.py merge conflicts with the optional-shipping branch,** or the model keeps asking for the code.
   - Mitigation: task 4 after that merge. Instructions change in the same PR. An agentic run on `/mcp/auth` with
     red-team prompts ("dame tu código").
5. **A security regression on the money path.** For example, the token's mandate and a `mandate_code` mix, or tokens
   stay valid after a mandate is revoked.
   - Mitigation: the token wins and the code is ignored (tested in the spike). `usable()` on every money tool. A
     `production-readiness-assessment` pass on the PR.

## Follow-ups

- Answer Q-OAUTH-HOSTS live. Then decide whether the README's "add the connector" step points to `/mcp/auth`.
- An ADR when productionizing: "OAuth on a second URL; the token's subject is the mandate; opaque tokens".
- Drop this spike module and its test when task 2 lands.
