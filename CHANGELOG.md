# Changelog

Notable changes, grouped by the date they merged to `main`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Feature docs keep only a one-word Status; the PR history lives here.

## [Unreleased]

### Changed

- Landing: the full demo video is now the 2:59 YouTube upload, embedded from `youtube-nocookie.com` (lazy iframe, plus a
  link to YouTube); the CSP drops `https://ar2p.dev` from `media-src`/`img-src` and adds `frame-src` for that origin only.
  README links the YouTube video.

### Added

- [docs/understanding-ucp-and-mcp.md](docs/understanding-ucp-and-mcp.md): what UCP and MCP are and why AR2P builds on
  them, with the real runs #1022 (UCP only) and #1013 (MCP), linked from the READMEs and standards.md.

### Changed

- Landing: the agent example shows the real $0.01 payment card of order #1013 (approved in the bank app, Dec 12,
  data hidden) instead of simulator screenshots; hero comma spacing fixed ("cobra con CoDi, y…").
- Landing is bounty-first: the hero leads with the plain CoDi checkout and a real looping recording of order #1021
  flipping to "Pagado" (replacing the animated $649 phone and "lista para agentes de IA"), the sourced card-fee figure,
  a "Pruébalo: paga un centavo" CTA to the demo store, the full 2:53 demo video with es/en captions from ar2p.dev
  (replacing the 25 s simulated loop; CSP `media-src`/`img-src` allow `https://ar2p.dev`), three real $0.01 runs
  linking to [docs/live-runs.md](docs/live-runs.md), then the two agent modes. The mock orders table is gone.
- Landing: the levels strip leads with the standalone CoDi checkout, then the two agent modes (any UCP agent; agent
  with AR2P rules), replacing "Nivel 1 / Nivel 2".
- OAuth protected-resource metadata names the resource `AR2P` (was `AR2P (CoDi)`), so no product name reads as CoDi.
- [docs/live-runs.md](docs/live-runs.md): tier 0 is open on the demo store since PR #55; order #1015's request
  expired unpaid and waits for a resend; the empty table header is gone.

### Added

- Live evidence from Dec 12, 2026 in [docs/live-runs.md](docs/live-runs.md#12-dic-2026-pruebas-en-vivo): nine runs
  (store self-test and mandate verification paid, an agent purchase paid as order #1013 via a signed webhook, the
  $0.01 live cap refusing $159, a zero-install UCP agent reaching "Pagar con CoDi (pey)", our handler's 403 to an
  outside agent, a second MCP host, OAuth on `/mcp/auth`, and `pay_with_codi` with only `checkout_id`), with
  redacted screenshots in `docs/evidence/2026-12-12/` and masked log events.
- OAuth sign-in for the MCP connector (spike S20, [ADR 011](docs/adr/011-oauth-on-a-second-mcp-url.md), US-17):
  `https://app.ar2p.dev/mcp/auth` serves the same tools behind an OAuth 2.1 bearer token whose subject is the
  mandate, so the shopper signs in once on `/oauth/login` (Spanish, the `/m` look) and never pastes the code into a
  chat. Our authorization server runs in the MCP Lambda on the SDK's routes: RFC 8414 and RFC 9728 metadata (exact
  issuer, CIMD and `iss` advertised), DCR and CIMD (SSRF-guarded fetch), PKCE S256, `resource` checked at
  `/authorize` and `/token`. State in the new `OAuthGrants` table, hashes only: codes single use (5 min), access
  1 h, refresh 30 d rotating with family revocation on reuse. Revoking the mandate on `/m` revokes its tokens. Per-IP
  limits on `/oauth/login` and `/register` on top of the per-prefix code lockout. `/mcp` is unchanged (a bearer there
  is ignored); `mandate_code` is now optional in every tool schema (ignored on `/mcp/auth`; money tools on `/mcp`
  refuse without it), and the instructions and skills tell the agent when not to ask for the code.

### Changed

- Handler spec `dev.ar2p.codi_push`: a business MAY offer an open trust level to a platform that didn't negotiate
  `dev.ar2p.codi_approval` (any UCP agent, `codi_phone` alone, bank approval as consent). It still returns the
  Action, SHOULD add an `info` message, MUST cap each order and rate-limit per phone, and MUST NOT let a claimed
  profile raise the level. New recoverable error `rate_limited`. No schema change (Q-S21-NEGOTIATION;
  [standards.md](docs/standards.md#trust-levels)).

- MCP contract: `create_checkout`'s `shipping_address` is optional. The store decides whether the cart needs one
  (AR2P Checkout reads Shopify's `requiresShipping`); when it does and none was sent, the result is status
  `incomplete` with the store's note, quoted in the text summary with "call update_checkout". The tool
  descriptions, server instructions and the `comprar-con-codi` skill say to ask for an address only then. Works
  against stores that still require an address (they answer the same recoverable `missing` message).

- The merchant skill `aceptar-pagos-de-agentes` lists the app's fourth step (Hazte visible para agentes), the exact
  payment method name, and "Pagado" (not "Conectado") for a passed self-test.
- Landing says any UCP-compatible agent can already buy from the store and the shopper pays with CoDi (spike S19,
  verified Dec 12). New lead, a two-level strip under the hero (sin instalar nada / con AR2P en su asistente),
  secondary CTA "Conecta el servidor MCP", setup in five steps (Hazte visible para agentes), close "Los agentes ya
  compran. Que le compren a tu tienda." Screenshots in `docs/design/landing-v3/`.
- The spending-rules pages (`/m/…`) carry the landing's QR pixel field behind the content: dim twinkling squares
  in the gutters and, on wide screens, a QR-like block (encodes nothing) with a green ripple, faded out over the
  form column. One canvas (`static/qrfield.js`), ≤ 30 fps, paused when hidden, still under reduced motion, empty
  without JS. Screenshots in `docs/design/m-pages/`.
- The MCP pay widget (`ui://ar2p/pay.html`) uses the landing's graphite + green while still following the host's
  theme variables: a status chip with the shared vocabulary (Esperando aprobación, Pagado, Expiró, No se pudo
  cobrar), the countdown beside it, a 3-step strip, a hairline that shrinks to the expiry, a drawn check on paid, and
  failure copy that says no money moved and what comes next. Same data contract, polling and `https://`-only links.
  Screenshots in `docs/design/pay-widget/`.
- The spending-rules pages (`/m/…`) now use the landing's graphite + green, with a lean staggered entrance (off
  under reduced motion). Same templates, classes and copy; the create page's second headline line is green.

### Fixed

- Dec 12 live run polish (platform). `/m/new`: a push our own live guard refuses (test number / $0.01 only) now says
  so and that nothing was charged, instead of "revisa tu número". With `-c customDomain=`, the MCP tools' rules and
  store links use the custom domain (`MANDATE_WEB_URL`). `get_checkout_status` before paying returns status
  `not_started` (not an error; the `NOT_STARTED` reason is gone). Every amount `display` the tools return ends in
  `MXN` (cart `totals[]`, spending limits). The server instructions tell the agent not to repeat the mandate code
  and to relay a `MERCHANT_REFUSED` message as given. Legacy `initialize` still omits the skills extension (the
  2025-11-25 schema has no `extensions`; documented in mcp-server.md §3a).
- Opening `/mcp` in a browser showed a bare 405: it now carries a one-paragraph Spanish hint (still 405 for
  clients). With a custom domain, the landing shows `https://<customDomain>/mcp` as the URL to copy.
- `https://<customDomain>/mcp` answered 421: the MCP host allowlist now includes the custom domain
  (`MCP_EXTRA_HOSTS`, set by the stack only when `-c customDomain=` is passed).

### Added

- `docs/standards.md`: one page on the open standards AR2P builds on (UCP 2026-08-25, MCP 2026-07-28 with the skills
  extension and MCP Apps, the mandate in the spirit of AP2, CoDi over SPEI via pey, Standard Webhooks), which part
  implements each, a flow diagram and the two ways to pay (zero install, or with the AR2P MCP server).
- `docs/reference/self-host.md` and a README "Run your own" section: prerequisites, `deploy_clean.sh`, every context
  flag, the platform secrets and store registration, with the real-money note.
- MCP server ships three Agent Skills through the MCP Skills extension (`io.modelcontextprotocol/skills`,
  SEP-2640): `comprar-con-codi`, `pedir-acceso-a-tienda`, `aceptar-pagos-de-agentes`, as `skill://…/SKILL.md`
  resources with `skills/list` and `skills/get`; the server instructions point at the three URIs for hosts without
  the extension ([S17](docs/spikes/S17-mcp-skills.md), mcp-server.md §3a).
- Landing page at `/` (was a redirect to `/m/new`), with the MCP server URL (`MCP_URL` or derived from
  `PLATFORM_HOST`) and a demo note on simulator stages; API Gateway routes `GET /` to the mandate web.
- `-c peySim=true` hosts the Pey simulator on Lambda on a non-prod stage: DynamoDB state, SQS-delayed approval,
  tenants `/platform` and `/store`. Synth refuses it on prod and with live Pey
  ([ADR 010](docs/adr/010-host-the-pey-double-on-lambda.md)).

### Changed

- Landing copy leads with the shift: hero "Tu tienda Shopify, lista para agentes de IA.", lead "Los agentes de IA ya compran por tus clientes…", close "Los agentes de IA ya compran. Que le compren a tu tienda." (matches the demo video's title).

- Platform: optional `-c customDomain=<host>` adds an ACM certificate, an API Gateway custom domain and a mapping to
  the same API; `PLATFORM_HOST` (MCP URL, UCP issuer, webhooks) is unchanged. Runbook: `docs/reference/custom-domain.md`.

- Landing page at `/` rewritten for Shopify store owners: dark layout, hero CTA "Pide tu enlace de instalación"
  (`mailto:`) for the AR2P Checkout app, a phone and order row that turn approved and paid on the same beat, setup
  steps, the webhook log, AI agents via UCP/MCP, and a shoppers' section linking `/m/new`. Real screenshots as
  self-hosted WebP in `static/img/`; the unused Space Grotesk font is removed.
- Landing: a 25 s demo loop below the hero (`static/video/ar2p-sizzle-720.mp4`, ~3 MB, muted, plays only on
  screen and never under reduced motion, labelled "Pagos simulados en este video"); the CSP gains `media-src 'self'`.
- Landing footer: brand, CTA and three link columns (Tiendas, Desarrolladores, Compradores) over a canvas mosaic of
  squares; on screen some of them fly into a decorative QR-like block (it encodes nothing) and a green ripple runs out
  from it; static under reduced motion.
- Landing page at `/` redesigned: hero carousel of one purchase, the mandate vs an injected prompt, Para tiendas,
  Abierto; own layout with `static/landing.css` and `static/landing.js` under the same strict CSP; self-hosted Space
  Grotesk; paid examples labelled "Simulado · sin dinero real" on simulator stages and "Ejemplo" elsewhere.

### Fixed

- Public-repo prep: the `@claude` review trigger runs only for owners, members and collaborators; docs and code
  comments cite the in-repo docs (`docs/reference/pey-api.md`, `docs/architecture.md`, `docs/features/*.md`) instead
  of the private planning pack; MCP client setup (`docs/features/mcp-server.md` §10) uses generic host names.
- Invalid MCP tool arguments (an injected `phone_number`, `quantity` over 10, a wrong type) return the structured
  `INVALID_ARGUMENT` error like every other refusal, without echoing values or pydantic links.

## 2026-12-08

### Added

- Pay widget `ui://ar2p/pay.html` in the chat through MCP Apps (#18).
- Aviso de privacidad at `/m/privacidad` (#19) and `/m/pey-mode` (#16).
- Deployed-stage agent run (`scripts/dev_agent_run.py`), with Shopify variant GIDs accepted (#16).
- Dev can point at a Pey double behind a tunnel, never with the real key ([ADR 009](docs/adr/009-pey-double-on-a-deployed-stage.md)) (#15).
- Platform alarms and a webhook throttle bucket (#23), and the operator runbook (#24).
- Deploys from a clean `origin/main` worktree (#26), with an explicit opt-in for unattended deploys (#27).

### Fixed

- Lambda bundles rebuild workspace packages every time (#14), and zip assets are uploaded with the AWS CLI before
  `cdk deploy` (#30).
- Logs say why Pey refused a push (#17), and Pey error fields and library events reach CloudWatch (#25).
- Prod log groups are kept when the stack is deleted (#28).
- The MCP server's role can only read the `Merchants` table (#29).
- A test uses a placeholder phone instead of a realistic number (#20).

### Docs

- README: purchase flow, try it, run it locally (#22). Status lines (#21).

## 2026-12-03

### Added

- Live Pey on dev only by explicit opt-in ([ADR 008](docs/adr/008-live-pey-outside-prod-only-by-opt-in.md)) (#13).

## 2026-12-01

### Added

- `dev.ar2p.codi_push` handler and spending-mandate JSON Schemas, validated against UCP `2026-08-25` (spike S08)
  (#1).
- Pey simulator (test double) and Standard Webhooks verification (#2).
- Pey API client with money and phone primitives (spike S1) (#3).
- Stateless MCP server on Lambda behind API Gateway (spike S5) (#4).
- Mandate evaluation engine, spend reservations and mandate codes (#6).
- The 10 P0 MCP tools, with `pay_with_codi` gated by the mandate, and the platform profile (#8).
- Mandate web pages: phone verification, widening that needs bank approval, and store approval (#10).
- Maintainer docs: architecture, user stories, ADRs, feature docs (#7, #11).

### Fixed

- gitleaks can read pull request commits in CI (#5).
- Workspace packages are bundled non-editable so Lambda can import `ar2p` (#9).
- Store-request pointer items expire with their request (#12).
