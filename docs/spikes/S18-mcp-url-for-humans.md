# S18: what a person sees at the MCP URL

Date: Dec 12, 2026 · Time box: 30 min · Result: **pass**: keep the 405, add a plain-text hint; show the custom-domain
URL on the landing

## Question

A judge who clicks `https://app.ar2p.dev/mcp` in a browser got Chrome's "This page isn't working · HTTP ERROR 405".
Is that normal for remote MCP servers, and can we help a person without changing what MCP clients see?

## What we did

1. Opened eight well-known public remote MCP servers with a browser-like `GET` (`Accept: text/html`), Dec 12, 2026.
   Servers without sign-in answer **405** (plain text or a JSON-RPC error); servers with sign-in answer **401**. None
   serves an HTML page. One adds a docs link inside its 401 error body.
2. Checked the spec's rule for `GET` on a Streamable HTTP endpoint: the server returns an SSE stream or **405**. The
   body isn't specified; clients read the status only.
3. Checked our code: `NoStandaloneSSE` (outermost middleware) answers the `GET`, before the host check, with no body.
   The landing already shows the MCP URL as copyable text (not a link), derived from `PLATFORM_HOST` (execute-api),
   with an existing `MCP_URL` override.

## Result and decision

- Keep the 405 and `Allow: POST`; add a short Spanish `text/plain` body (fixed text, nothing reflected from the
  request) that says it's the MCP address, how to add it, and where the landing is.
- The stack sets `MCP_URL=https://<customDomain>/mcp` on the mandate web when a custom domain is passed, so the
  landing shows the short URL. Published URLs (UCP issuer, webhooks) stay on the execute-api host.
- No HTML page: more than the ecosystem does, and a second surface to keep styled.
- Submission copy presents the MCP URL as text to copy, never as a link.
