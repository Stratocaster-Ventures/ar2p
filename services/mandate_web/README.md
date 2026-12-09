# Mandate web (`ar2p_mandate_web`)

The pages a shopper uses outside the chat: create a spending mandate, verify the CoDi phone with a $0.01 push, see the
mandate code once, edit or revoke it, and approve a store the agent asked for. Behavior and rules:
[`docs/features/mandate.md`](../../docs/features/mandate.md) §3–§5, [ADR 004](../../docs/adr/004-allowlist-grows-only-by-bank-approval.md),
[ADR 007](../../docs/adr/007-widening-a-mandate-needs-bank-approval.md).

Starlette app, server-rendered Jinja2 (autoescape), hand-written CSS, ~40 lines of vanilla JS (poll + copy). No build
step. On Lambda it runs under the Web Adapter like the MCP server (`run.sh`).

## Files

| File | What |
|------|------|
| `app.py` | Routes, CSRF on every POST, the platform Pey webhook |
| `flows.py` | Create/verify, reveal code, edit/revoke, store approve/decline, settle a paid push (no HTTP) |
| `rules.py` | Form → mandate document, `widens()` (ADR 007), JWS signing |
| `repo.py`, `dynamo_repo.py` | `Mandates` write side and `Approvals`, memory and DynamoDB |
| `web.py` | Security headers, CSP, cookies, client IP, templates, JSON logs |
| `deps.py` | Wiring: DynamoDB + KMS + Secrets Manager on Lambda; memory or DynamoDB Local + simulator locally |

Shared with the MCP server (one source of truth): `MandateRecord`/`StoreRequest` and their stores in
`ar2p_mcp.stores`/`ar2p_mcp.dynamo`, the wrong-code lock constants, `RateLimits`.

## Routes

| Route | What |
|-------|------|
| `GET /` | Landing page (Spanish): what AR2P is, how it works, why it's safe, the MCP server URL with a Copiar button, and "Demo: pagos simulados, sin dinero real" in the footer when `/m/pey-mode` is `double`. The MCP URL is `MCP_URL` if set, else `https://{PLATFORM_HOST}/mcp` (the stack's `McpUrl` output) |
| `GET/POST /m/new` | Form; POST creates the mandate (`PENDING_VERIFICATION`) and sends the $0.01 "Verificacion AR2P" push |
| `GET /m/privacidad` | Aviso de privacidad; the responsible party, domicile and ARCO contact come from deploy config |
| `GET /m/pey-mode` | `{"pey": "off" \| "double" \| "live"}`, checked by `scripts/dev_agent_run.py` before any push |
| `GET /m/{id}/a/{approval}` | Waiting / approved / expired / failed page for any $0.01 push; `…/status` is the JSON the page polls |
| `POST /m/{id}/code` | Reveals the code once, only to the browser that created the mandate (owner cookie) |
| `POST /m/{id}/resend` | Another verification push after the last one expired (max 3) |
| `GET /m/{id}` | The rules, masked phone, edit link |
| `GET/POST /m/{id}/edit` | Edit (`action=save`) or revoke (`action=revoke`), both with the code (ADR 007) |
| `GET/POST /m/{id}/stores/add?req=…` | Store request from `request_store_access`: Aprobar ($0.01 "Agregar tienda AR2P") or Rechazar |
| `POST /webhooks/pey/platform` | Pey `codi.pn.payment_received` for the platform key: Standard Webhooks verified, deduped by `webhook-id` |

## Approvals: one record per $0.01 push

`Approvals` (PK `approvalId`, which is the Pey `metadata.chargeId`) holds `kind` (`verify` | `store` | `change`),
`status`, `txnId`, and for `change` the proposed document and the mandate `version` it was made against.

```
CLAIMED ──push ok──▶ SENT ──paid (webhook or poll)──▶ PAID (effect applied once, or `note` says why not)
   │                   └──expires_at passed──▶ EXPIRED ──paid late──▶ PAID (money proves approval; ADR 004)
   └──Pey refused / rate limit──▶ FAILED
```

- The id is derived from the form's one-time `nonce` (or the store request and push number), and the record is
  created with `attribute_not_exists`: a double submit or a double tap gets the same approval and one push.
- `PeyOutcomeUnknown` leaves it `CLAIMED`: never resent; the webhook (by `chargeId`) or expiry settles it. A webhook
  can arrive before the create response; `chargeId` alone identifies the push.
- Settling checks amount = 0.01 and the transaction id, then applies the effect with a conditional write on the
  mandate `version` (and `lastApproval`), so redelivered webhooks and racing polls apply it once.

## Security

- Owner cookie `__Host-ar2p_owner` (Secure, HttpOnly, SameSite=Lax so it survives a link from the chat app): only
  the creating browser reveals the code and starts a widening edit (ADR 007).
- CSRF: double-submit cookie `__Host-ar2p_csrf` (Secure, HttpOnly, SameSite=Strict) + hidden field, plus an `Origin`
  check. The webhook is exempt and checks its signature instead.
- Headers: strict CSP (`default-src 'none'`, scripts, styles and self-hosted fonts from self only), no inline
  JS, `frame-ancestors 'none'`, `Referrer-Policy: no-referrer` (the store link carries the request token), HSTS,
  `nosniff`, `Cache-Control: no-store` on pages.
- Rate limits (`RateLimits`): 5 creates per IP per hour; 6 platform pushes per phone per Mexico City day (keyed by a
  hash, never the phone), 10 per IP per hour; 3 pushes per verification and per store request; the MCP wrong-code
  lock on edits.
- Phones: normalized to 10 digits, KMS-encrypted (`phoneEnc`, context = mandate id), shown masked, never in a URL or
  log. The Pey client keeps its guard: outside prod it pushes only to `CODI_TEST_PHONE`, only $0.01.

## Run locally

```
uv run --all-packages pytest services/mandate_web/tests        # unit + simulator (in-process) + DynamoDB Local
uv run --all-packages python scripts/mandate_web_e2e.py --endpoint http://localhost:8000   # e2e table
uv run --all-packages --with playwright==1.58.0 python scripts/mandate_web_e2e.py --screens out/  # + screenshots
```

The e2e script starts the Pey simulator (test double) on :8095 and the server on :8097 against DynamoDB Local, and
drives the MCP service layer on the same tables. Screenshots of every page: `docs/features/img/mandate-web/`.

## Design tokens

The visual language for AR2P's user-facing surfaces, shared with the MCP pay widget (`ui://ar2p/pay.html`), the deck
and the Shopify app. Defined as CSS variables at the top of `static/app.css`; dark values apply under
`prefers-color-scheme: dark`.

**Feel.** Warm paper, ink and hairlines. One column, bold tight headline, short sentences. The page sits in one
hairline frame on paper. Colour is reserved for
state, shown as small **square** bullets. No gradients on frames, no coloured shadows, no emoji.

| Token | Light | Dark | Use |
|-------|-------|------|-----|
| `--paper` | `#f3f0ea` | `#12151c` | Page and frame |
| `--surface` | `#faf8f4` | `#181c24` | Cards, inputs |
| `--ink` | `#111111` | `#e9e6df` | Text, primary button, the mark, hero line drawing |
| `--ink-2` / `--muted` | `#33363b` / `#5b5f66` | `#c9c6bf` / `#a3a7ad` | Lede / hints (5.6:1 on paper) |
| `--line` / `--line-strong` | `#d9d4ca` / `#bfb8ab` | `#2c313a` / `#434955` | Hairlines / input borders |
| `--accent` | `#5e7c9b` | same | Slate blue: waiting bullet, the hero's travelling request, focus ring (not for text) |
| `--accent-text` | `#3f5a78` | `#9db4cc` | Links and slate text (6.2:1 on paper) |
| `--accent-soft` | `#e6eaee` | `#1d2531` | The $0.01 disclosure box, selected checkbox rows |
| Status bullets | waiting `#5e7c9b`, paid/ok `#2f7d4f`, expired `#c2611f`, failed/error `#b3261e` | same | 8 px squares; label text stays ink |

| Type | Value |
|------|-------|
| Families | **Geist** (variable) and **Geist Mono** 500, self-hosted in `static/fonts/` (SIL OFL 1.1, `OFL.txt`); system fallbacks |
| H1 | `clamp(2.125rem, 7vw, 3.25rem)`, weight 700, line-height 1.04, tracking `-0.03em` |
| Lede | 1.125rem, `--ink-2` |
| Body / small / xs | 1rem/1.5, 0.875rem, 0.75rem |
| Labels and legends | 0.875rem 500; legends 1.125rem 700 |

| Shape and space | Value |
|-----------------|-------|
| Spacing | 4 px base: 4, 8, 12, 16, 24, 32, 48, 64 |
| Radius | two only: 6 px controls (buttons, inputs, rows), 12 px cards and the frame. Labels are square. |
| Shadows | none; hairlines only |
| Focus | `0 0 0 2px var(--paper), 0 0 0 4px var(--accent)` on every interactive element |
| Content width | 36rem (forms), frame 72rem |

**Components.** Primary button: ink fill, 6 px radius, 44 px min height (52 px "lg", full width on mobile). Ghost
button: transparent with `--line-strong` border. Text-link button (`.btn-link`) for secondary actions like
"Rechazar". Badge: square-cornered label with a square bullet; `ok`/`warn`/`err`/`wait` variants (`wait` pulses
unless reduced motion). The create page opens with a hairline drawing (inline SVG): a store, a dashed wire and a
phone, with a slate square (the $0.01 request) travelling to the phone; it stands still under
`prefers-reduced-motion`. Facts lists: label left muted, value right, hairline
dividers. Money and dates go through the `mxn` ("$1,000.00 MXN") and `fecha` ("7 ene 2027, 18:00", Mexico City)
Jinja filters in `web.py`; never print raw ISO timestamps.
