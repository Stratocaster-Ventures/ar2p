---
name: aceptar-pagos-de-agentes
description: Explain to a Mexican Shopify merchant how to accept CoDi payments from AI agents with AR2P (install the AR2P Checkout app, connect their own Pey key and webhook, run the 0.01 MXN self-test, publish the agents.md section). Use when a store owner asks how to sell to agents. / Para comercios, aceptar pagos de agentes.
---

# Para comercios: aceptar pagos de agentes / For merchants: accept agent payments

This is an explanation for a store owner. No tool on this server onboards a merchant; do not call payment tools
for it. / Esto se explica, no se ejecuta con herramientas.

## How it works / Cómo funciona

- An agent builds the order in the store over UCP and MCP. The shopper approves the same CoDi charge in their bank
  app, inside their spending rules (limits, allowed stores, linked phone), checked on the server before any charge.
- The payment is a UCP payment handler, `dev.ar2p.codi_push`. The merchant charges through **their own** Pey
  account; money goes to the merchant, not to AR2P.

## Steps for the merchant / Pasos

1. Install the AR2P Checkout Shopify app from the install link (ask the AR2P team for it).
2. **Conecta tu llave**: paste a Pey API key made only for this store.
3. **Webhook**: copy the shown URL into portal.pey.mx → Desarrollador → ⚙ en tu llave → URL del Webhook, then
   paste the webhook secret (`whsec_…`) back in the app.
4. Create the manual payment method named exactly "Pagar con CoDi (pey)" (Shopify Settings → Payments).
5. **Prueba de $0.01**: run the self-test; the app shows "Pagado" when it passes.
6. **Hazte visible para agentes**: paste the app's `agents.md.liquid` template into the theme and press
   Verificar, so agents learn the store takes CoDi.
7. To be listed for agents, the AR2P maintainers register the store from its UCP profile; it must advertise
   `dev.ar2p.codi_push`.

Docs: https://github.com/Stratocaster-Ventures/ar2p-checkout/blob/main/docs/features/merchant-onboarding.md and
https://github.com/Stratocaster-Ventures/ar2p/blob/main/docs/features/protocol.md
