---
name: pedir-acceso-a-tienda
description: Ask to add a store to the user's allowed stores with request_store_access when a purchase is refused with MERCHANT_NOT_ALLOWED or list_stores shows allowed false. The user approves a 0.01 MXN CoDi request in their bank app. / Pedir acceso a una tienda nueva.
---

# Pedir acceso a una tienda nueva / Ask for access to a new store

New stores join the user's allowed stores only when the user approves in their bank app. You can ask; you cannot
add. / Tú pides; el usuario aprueba en su banco.

## When / Cuándo

- `pay_with_codi` refused with `MERCHANT_NOT_ALLOWED`, or
- `list_stores` (with the `mandate_code`) shows `allowed: false` for the store the user wants.

## Steps / Pasos

1. Ask: "¿Quieres agregar {tienda} a tus tiendas permitidas?" Continue only on a clear yes.
2. Call `request_store_access` with `store_id` and `mandate_code` (omit the code on a signed-in connector). Calling it again for the same store returns the
   same request; it does not create a second one.
3. Give the user the `url` and say: "Abre el enlace y aprueba la solicitud de $0.01 en la app de tu banco. Ese cobro
   no se reembolsa." The store is **not** added until they pay that request.
4. Before paying at that store, call `get_spending_rules`. Its `stores` list is the only truth. Call `pay_with_codi`
   for that store only after it appears there.

## Results / Resultados

| Result | Do this |
|--------|---------|
| `status: already_allowed` | The store is allowed; continue the purchase. |
| `status: pending` or `push_sent` | Give the link again; wait for the user. |
| `STORE_UNKNOWN` | Only stores from `list_stores` can be added; you can't add an arbitrary URL. |
| `RATE_LIMITED` | At most 3 new store requests per day; try tomorrow. |
| `MANDATE_*`, `CODE_LOCKED` | The user must fix their code or rules first. |

Never say a store was added or a rule changed. Requests expire after 24 hours.
