# 011: OAuth sign-in on a second MCP URL

Status: accepted (Dec 12, 2026)

## Context

Today the shopper pastes the mandate code into the chat once ([mcp-server.md](../features/mcp-server.md) §2). It works
in every host, but the code then sits in the conversation, the agent has to carry it into every money tool, and a
shopper has to repeat it in each new chat. MCP 2026-07-28 defines OAuth 2.1 for remote servers, and hosts that
support custom connectors can sign in once. Spike [S20](../spikes/S20-oauth-mcp-connector.md) showed that `mcp`
2.3.0 already ships the authorization-server plumbing, and that turning on the SDK's auth makes every request to the
MCP path need a token: there's no "optional bearer". Some hosts (for example ones that added our server "sin inicio
de sesión") can't sign in at all. Story US-17.

## Decision

- **Two URLs, one server.** `/mcp` stays authless with `mandate_code` in the arguments; a bearer sent there is
  ignored. `/mcp/auth` requires a bearer token for the resource `https://<issuer host>/mcp/auth` and runs the same
  tools on the same Lambda (an ASGI wrapper authenticates and rewrites the path).
- **The token's `subject` is the mandate id.** On `/mcp/auth` the mandate comes from the token, and any
  `mandate_code` argument is ignored, so an injected code can't switch mandates. `mandate_code` is optional in every
  tool schema; on `/mcp` the money tools refuse without one (`MANDATE_NOT_FOUND`).
- **Our own small authorization server** in the MCP Lambda, on the SDK's routes (`/authorize`, `/token`,
  `/register`, `/revoke`) plus our RFC 8414 and RFC 9728 documents (exact issuer string, CIMD and RFC 9207 `iss`
  advertised) and one page, `/oauth/login`, where the person types the mandate code on our site. It reuses the
  Argon2id check and the per-prefix lockout, adds a per-IP limit, and binds the form with a CSRF token.
- **Opaque tokens, stored as SHA-256 only** in `OAuthGrants` (DynamoDB, TTL), not JWTs. Codes live 5 min and are
  single use (conditional delete). Access tokens live 1 h. Refresh tokens live 30 days and rotate; a reused refresh
  token revokes its whole family. Client secrets are never stored: every client is public and PKCE (S256) bound.
- **Revoking the mandate on `/m` revokes its tokens:** each token check reads the mandate, and a `REVOKED` one is a
  401. Paused or expired mandates keep read access, and the money tools refuse them as before.
- **A token never widens a mandate.** It can do only what the code can do through the tools. It carries no access
  to `/m/{id}/edit`, so any widening still needs the code plus a bank approval (ADR 004, ADR 007).

## Alternatives

| Option | Why not |
|--------|---------|
| OAuth on `/mcp` itself | Every authless host breaks: the SDK answers 401 to any request without a token. |
| An optional bearer on `/mcp` | Hosts start OAuth only after a 401, so they would never sign in. |
| A hosted identity provider | It has no notion of our mandate code or lockout, needs per-host DCR support we can't verify, and adds a vendor and an account per shopper. |
| The authorization server in the mandate web Lambda | The SDK's AS routes are Starlette on the MCP app, and the code check, lockout and Mandates read already live there; the web would need all of it re-wired. |
| JWT access tokens signed with KMS | Revocation would still need a lookup (denylist), issuance adds KMS latency and cost, and the token would leak the mandate id. |
| A bank-push confirmation on every sign-in | Every connect would send a real $0.01 push, and the code already proves possession; the push stays the gate for widening. |

## Consequences

- Shoppers on hosts with OAuth connect `https://app.ar2p.dev/mcp/auth` once and never paste a code into a chat.
- Two URLs to document and support. `/mcp` stays the default until a live host test passes (Q-OAUTH-HOSTS).
- One more table (`OAuthGrants`), 14 more API routes, and three reads per authenticated request (token, family,
  mandate).
- Consent phishing is the remaining risk: a client can register and send a real `/authorize` link. The login page
  names the client and the redirect host; the worst case equals a leaked code today (Q-OAUTH-REDIRECTS).
- Not built: an "Apps conectadas" list with per-app revoke on `/m/{id}/edit` (needs a `byMandate` index), a CIMD
  cache shared across instances, and a `scope=` hint in the 401 (the SDK doesn't send one).
