# Live runs

One row per live run against the real Pey API (checklist: [reference/testing.md](reference/testing.md) §5). Live
runs need the maintainer's "go live", move real money (default $0.01 MXN) and only reach `CODI_TEST_PHONE`.

Never record a phone number, key, CLABE or full `transactionId`.

## 13–14 dic 2026: checkout de la tienda y tier 0 pagados

Mismas reglas que el 12 dic: $0.01 MXN, teléfono de prueba (`XX98`), cuenta del titular de la llave. Las
grabaciones de la tienda, del admin y del celular están en el video de la entrega, con datos personales difuminados.

| # | Fecha y hora (CDMX) | Qué corrió | Qué prueba | Nivel | Resultado |
|---|---------------------|------------|------------|-------|-----------|
| 10 | 13 dic, 17:36 | Compra normal en la tienda demo con "Pagar con CoDi (pey)" | Checkout → push CoDi → webhook firmado → pedido pagado, sin agente | Sin instalar (comprador) | **Pagado**, pedido #1018, en 35 s |
| 11 | 14 dic, 20:32–20:34 | La misma compra, grabada | Además: el bloque de la página de agradecimiento cambia de "Esperando aprobación" a "Pagado" sin recargar | Sin instalar (comprador) | **Pagado**, pedido #1021 |
| 12 | 14 dic, 20:39–20:41 | Un agente UCP sin nada de AR2P instalado crea y completa el checkout en nuestro handler | El tier 0 abierto cobra solo con el teléfono CoDi del comprador | Tier 0 (abierto) | **Pagado**, pedido #1022 |

### 11. Pedido #1021: el comprador ve "Pagado" en vivo

```
20:32:40  pedido #1021 creado (pendiente)
20:32:51  charge.requested   amount=0.01 phone=XX******98
20:34:04  webhook.queued
20:34:04  charge.paid
20:34:05  charge.settled     -> pedido #1021 Pagado en Shopify
```

### 12. Pedido #1022: cualquier agente UCP paga con CoDi

El agente hace POST a `/ucp/v1/checkout-sessions`, luego `complete` una sola vez, y sondea el GET cada ~3 s hasta
ver el pedido pagado. Cierra el pendiente de la corrida 6.

```
20:39:58  POST checkout-sessions -> ucp.checkout_created
20:40:41  POST complete          -> ucp.order_created, ucp.tier0.push
20:40:44  charge.requested       amount=0.01 phone=XX******98
20:41:34  charge.paid
20:41:35  charge.settled         -> pedido #1022 Pagado en Shopify
```

## 12 dic 2026: pruebas en vivo

Primer día con pey en vivo de punta a punta. Todo fue a $0.01 MXN, con la llave del comercio o de la plataforma, a
la cuenta del titular de esas llaves y al teléfono de prueba (aquí `XX98`). Las capturas están recortadas: sin
correos ni nombres, sin códigos `MDT-…` ni enlaces de edición, sin ids de carrito ni tokens en URLs, sin saldos ni
cuentas. Los asistentes se describen de forma genérica. Los eventos son los nombres de nuestros logs estructurados
(teléfono enmascarado, sin `transactionId`).

Niveles de confianza: los de [standards.md](standards.md) ("Two ways to pay" y "Trust levels"): **sin instalar** (el
comprador paga en el checkout de la tienda), **tier 0 abierto** (cualquier agente UCP, solo con el teléfono CoDi;
cerrado en las corridas 5–6, abierto en la tienda demo desde la noche del 12 dic con el PR #55) y **mandato** (servidor MCP
de AR2P, reglas de gasto firmadas). En todos, el dinero solo se mueve cuando el pagador aprueba en la app de su banco.

| # | Hora (CDMX) | Qué corrió | Qué prueba | Nivel | Resultado |
|---|-------------|------------|------------|-------|-----------|
| 1 | 12:32–12:36 | Autoprueba de la tienda (AR2P Checkout), $0.01 | Llave de pey de la tienda, `whsec_` y cuenta receptora | n/a (prueba del comercio) | **Pagado** |
| 2 | 13:41 | Verificación del teléfono del mandato, $0.01 | Llave de la plataforma en vivo | n/a (alta del mandato) | **Pagado** |
| 3 | 13:44–13:46 | Compra de un agente por MCP con el código del mandato | Agente → mandato → push CoDi → webhook firmado → pedido pagado | Mandato | **Pagado**, pedido #1013 |
| 4 | 13:47 | El mismo agente intenta un artículo de $159 | El tope en vivo de $0.01 rechaza antes de enviar nada | Mandato | Rechazado, sin push |
| 5 | ~18:20 | Un agente compatible con UCP sin nada de AR2P instalado | Llega al checkout de la tienda con "Pagar con CoDi (pey)" | Sin instalar | Checkout listo, $0.01 |
| 6 | ~19:12 | El mismo agente hace POST a nuestro handler UCP REST | Un agente externo alcanza el handler; con el tier 0 cerrado responde 403 | Tier 0 (cerrado) | `403 agent_not_allowed` |
| 7 | 17:59 | Otro asistente con MCP agrega el conector por URL, sin login | Cualquier host MCP remoto descubre y usa las herramientas | Mandato (solo búsqueda) | Productos listados |
| 8 | ~19:25 | OAuth en `/mcp/auth`: registro por CIMD, inicio de sesión en nuestra página | El agente lee las reglas y arma el carrito sin ver el código | Mandato (OAuth) | Carrito de $0.01 sin código ni dirección |
| 9 | 19:48 | `pay_with_codi` solo con `checkout_id` (OAuth) | El pago sale del token, no de argumentos del modelo | Mandato (OAuth) | Push enviado; venció sin pagar (#1015) |

### 1. Autoprueba de la tienda, $0.01 (12:32)

El comercio presiona "Probar" en AR2P Checkout. pey acepta el cobro, el pagador lo aprueba en su app bancaria, el
sondeo de estado lo marca pagado y llega el webhook de pey con firma válida. Es el primer pago CoDi real de punta a
punta por AR2P: prueba la llave de la tienda, su secreto de webhook y la cuenta receptora.

```
12:32:23  shop.self_test_started   amount=0.01 phone=XX******98
12:36:33  shop.self_test_passed    via=status_poll
12:36:36  webhook.self_test        signature=verified
```

### 2. Verificación del mandato, $0.01 (13:41)

Al crear las reglas de gasto en `/m`, la plataforma envía $0.01 al teléfono que aprobará los pagos. El pagador lo
aprueba ("Operación exitosa · Verificacion AR2P" en su banco) y la página revela el código del mandato. Un intento
previo, con la plataforma aún en el simulador, lo rechazó el guard sin enviar nada.

```
13:41  push.sent              amount=0.01 phone=XX******98
13:41  push.paid
13:41  mandate.code_revealed
```

### 3. Compra de un agente por MCP, pedido #1013 pagado (13:44–13:46)

Un asistente de IA con conectores MCP remotos, en el celular del pagador, usa `https://app.ar2p.dev/mcp` con el
código del mandato: busca "Prueba CoDi · un centavo", crea el checkout y paga con CoDi. El servidor revisa el
mandato (tope, tienda permitida, teléfono ligado), firma la autorización de compra y la tienda envía el cobro con
**su propia** llave de pey. El pagador aprueba en su banco; el webhook firmado de pey marca el pedido pagado y la
tienda lo marca pagado en Shopify. El agente ve `paid` con `get_checkout_status` y el widget cambia a "Pagado ·
Pedido #1013".

```
13:44:28  ucp.checkout_created
13:44:48  ucp.order_created     order=#1013
13:44:50  charge.requested      amount=0.01 phone=XX******98
13:46:30  webhook.queued
13:46:30  charge.paid           paidVia=webhook
13:46:31  charge.settled        (Shopify orderMarkAsPaid)
```

![Widget "Pagado · Pedido #1013" en el chat y la notificación CoDi del banco, recortada](evidence/2026-12-12/03-agent-purchase-paid-1013.png)

### 4. $159 rechazado por el tope en vivo, sin push (13:47)

En el mismo chat el agente intenta un artículo de $159. El guard del cliente de pey lo rechaza antes de llamar a
pey: no sale ningún push y el agente recibe `MERCHANT_REFUSED` ("No se cobró nada"). El motivo ahora dice que la
tienda de prueba solo acepta $0.01 (ya corregido en AR2P Checkout). El pedido #1014, sin pagar, se canceló.

```
13:47  charge.failed  reason=guard_refused  (no push sent)
```

### 5. Un agente UCP sin nada instalado llega a "Pagar con CoDi (pey)" (~18:20)

Un agente compatible con UCP sin nada de AR2P instalado encuentra el endpoint MCP de UCP de la tienda, crea un
checkout de Shopify para "Prueba CoDi · un centavo" ($0.01, sin envío) y devuelve el enlace. Al abrirlo, el
checkout ofrece **Pagar con CoDi (pey)**. Notó que el `/.well-known/ucp` de Shopify no lista métodos manuales en
`payment_handlers`, así que el comprador elige CoDi en la página
([spike S19](spikes/S19-zero-install-agent-checkout.md)). Sin logs nuestros: todo pasa en Shopify.

![Checkout de Shopify con "Pagar con CoDi (pey)", $0.01 MXN, barra de URL recortada](evidence/2026-12-12/05-ucp-agent-checkout-codi.png)

### 6. El mismo agente llega a nuestro handler UCP REST: 403 (~19:12)

El mismo agente hace un POST real a `/ucp/v1/checkout-sessions` del endpoint UCP de AR2P Checkout y recibe nuestro
`403 agent_not_allowed` (un GET ahí da 404). Prueba que un agente externo alcanza el handler. En ese momento el tier 0
estaba cerrado y solo pasaba la plataforma con mandato. El PR #55 (y su par en AR2P Checkout) lo abrió esa misma
noche, apagado por defecto, con tope por pedido y límites por teléfono, tienda y checkout; en la tienda demo ya está
encendido. La corrida pagada de tier 0 llegó el 14 dic: pedido #1022 (corrida 12).

```
~19:12  POST /ucp/v1/checkout-sessions  -> 403 agent_not_allowed
```

### 7. Otro asistente agrega el conector por URL, sin login (17:59)

Otro asistente con MCP agrega `https://app.ar2p.dev/mcp` cuando se lo piden en el chat, sin iniciar sesión, y busca
en la tienda. Sin dinero: se detuvo antes del carrito.

```
17:59  list_stores, search_products x3, get_spending_rules
```

### 8. OAuth en `/mcp/auth`: reglas y carrito sin código (~19:25)

El asistente de la corrida 3, ahora en `https://app.ar2p.dev/mcp/auth`, recibe 401, descubre nuestro servidor de
autorización y se registra por CIMD. La persona inicia sesión en nuestra página `/oauth/login` escribiendo ahí su
código, nunca en el chat. El agente llama `get_spending_rules`, `list_stores`, `search_products` y
`create_checkout` sin `mandate_code` y sin dirección de envío: carrito de $0.01, sin pagar.

![Página de inicio de sesión de AR2P, con el nombre del host oculto](evidence/2026-12-12/08-oauth-login-page.png)

![Reglas de gasto y carrito de $0.01 sin código; enlace de edición e id del carrito ocultos](evidence/2026-12-12/08-rules-and-cart-no-code.png)

### 9. `pay_with_codi` solo con `checkout_id`: pedido #1015 en espera (19:48)

"paga" → el agente llama `pay_with_codi` con un solo argumento, `checkout_id`. El servidor toma el mandato del token
y responde `awaiting_bank_approval`; la tienda crea el pedido #1015 y envía la solicitud CoDi. El widget muestra
"Esperando aprobación $0.01". El pagador no estaba disponible ese día, así que la solicitud venció sin pagar. Lo que prueba esta corrida no
depende del pago: el cobro sale del mandato del token, no de argumentos del modelo. El flujo pagado de punta a
punta con reglas es el pedido #1013.

```
19:48  ucp.order_created   order=#1015
19:48  charge.requested    amount=0.01 phone=XX******98
```

![Llamada a pay_with_codi solo con checkout_id, id oculto](evidence/2026-12-12/09-pay-with-codi-checkout-id-only.png)

![Widget de AR2P "Esperando aprobación $0.01"](evidence/2026-12-12/09-widget-awaiting-approval.png)

### Cómo verificarlo tú

Desde la noche del 14 dic, en la tienda demo cualquiera puede pagar un centavo desde su propio celular (límites: 3
cobros cada 10 minutos y 5 al día por celular, 200 al día en la tienda; ADR 015 de AR2P Checkout). Sin dinero:

- `curl https://app.ar2p.dev/m/pey-mode` → `{"pey":"live"}`: la plataforma habla con pey en vivo.
- `curl https://app.ar2p.dev/.well-known/oauth-authorization-server` → los metadatos OAuth (RFC 8414) de
  `/mcp/auth`.
- `curl -i https://app.ar2p.dev/mcp` → `405` con un aviso en español: es la dirección del conector, no una página.
  Agrégala a tu asistente como conector MCP remoto para buscar en la tienda demo.

Las escenas animadas del video (instalación, reglas de gasto con pedidos de $649) son recreaciones. Las grabaciones
de los pedidos #1021 y #1022 y del celular son reales.
