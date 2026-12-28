# Requerimiento del usuario — matriz-client 0.5.2

Partir de la 0.5.1. Versión nueva: 0.5.2. Tres cambios en la misma versión.

## Cambio A (verbatim del usuario): campo `origClOrdId` en `Order`

### Objetivo

Agregar el campo `origClOrdId` al modelo `Order`, para que deje de registrarse como
`decode divergence`. Es la única divergencia que queda contra la API real
(https://api.bbsa.matrizoms.com.ar) con la 0.5.1.

### Qué se observó

Cuando se cancela una orden, la API crea un pedido de cancelación con su propio
`clOrdId`. Al consultar ese pedido, la respuesta trae `origClOrdId` con el `clOrdId`
de la orden original. La 0.5.1 lo registra así:

    decode divergence: divergence='extra', field_path='.origClOrdId',
    declared_type='-', observed_type='str', model='Order'

Aparece en dos endpoints:

1. `GET /rest/order/id` consultando el `clOrdId` del pedido de cancelación
   (`get_order_status`). Cancelación ya procesada:

    {"status":"OK","order":{
      "orderId":"O0TzdWT6WHKG-18327204",
      "clOrdId":"537047907008797",
      "proprietary":"ISV_PBCP_...",
      "execId":"MERVE0TzdRd5Bt0Z",
      "accountId":{"id":"5208"},
      "instrumentId":{"marketId":"ROFX","symbol":"MERV - XMEV - AAPL - 24hs"},
      "price":27000,"orderQty":1,"ordType":"LIMIT","side":"BUY","timeInForce":"DAY",
      "transactTime":"20261228-16:58:27.249-0300",
      "avgPx":0,"lastPx":0,"lastQty":0,"cumQty":0,"leavesQty":1,
      "iceberg":"true","displayQty":0,
      "status":"CANCELLED","text":"Cancelled by Owner",
      "numericOrderId":"18327204",
      "origClOrdId":"537047905008796",
      "originatingUsername":"ISV_PBCP_..."}}

2. `GET /rest/order/all` (`get_all_orders`), en la entrada del pedido de cancelación.
   Cancelación todavía pendiente:

    {"orderId":null,
     "clOrdId":"537042052008787",
     "proprietary":"ISV_PBCP_...",
     "accountId":{"id":"5208"},
     "price":30060,"orderQty":1,"ordType":"LIMIT","side":"SELL","timeInForce":"DAY",
     "transactTime":"20261228-15:20:52.473-0300",
     "iceberg":"true","displayQty":0,
     "status":"PENDING_CANCEL","text":"Pendiente de Cancelacion",
     "origClOrdId":"537042052008778"}

No aparece en la orden original: ni en `get_order_status` con su propio `clOrdId`,
ni en `get_order_history` (`/rest/order/allById`), ni en la respuesta de
`cancel_order` (`/rest/order/cancelById`), que solo devuelve `clientId` y
`proprietary`.

### Cambio pedido

1. Agregar a `Order` el campo `origClOrdId: str | None = None`, al final de la
   lista de campos, para no alterar el orden posicional existente. `OrderReport`
   lo hereda.
2. Es texto: no convertirlo a número.
3. Cuando no viene, vale `None`, sin error y sin aviso.
4. No cambiar ningún otro campo, modelo ni función.
5. Revisar en la documentación del proveedor (`documentation/Primary-API.md`) si
   `origClOrdId` aparece también en los execution reports del WebSocket o en la
   respuesta de reemplazo de órdenes. Si aparece con otro tipo o en un modelo que
   no hereda de `Order`, declararlo ahí también e indicarlo en el changelog.

### Tests

- Decodificar los dos ejemplos de arriba con `strict_decode` activado no debe
  lanzar ni registrar divergencias, y `origClOrdId` debe quedar con el valor de
  texto del ejemplo.
- Una orden sin `origClOrdId` decodifica con `origClOrdId is None` y sin
  divergencias.
- Cubrir el cliente sync y `matriz_client.aio`.

### Entrega

- `__version__` y el nombre del wheel en 0.5.2.
- Entrada "v0.5.2" en el changelog del README, indicando que es un campo opcional
  nuevo y que no hay cambios incompatibles.

Nota: en el ejemplo 2, `"orderId": null` y faltan campos (`instrumentId`, `execId`, etc.);
con `strict_decode` ese ejemplo tampoco debe lanzar ni registrar divergencias. Si lo hace
por un motivo distinto de `origClOrdId`, NO ampliar el alcance en silencio: reportarlo.

## Cambio B (aprobado por el usuario): obtener `Pesos` desde un `AccountReport` ya pedido

Motivo (observado en vivo el 2026-12-28, cuenta 5208): la Risk API responde 429 ante dos
llamadas consecutivas a `GET /rest/risk/accountReport/{account}` (~1 por segundo). Quien
necesita el reporte y los pesos hoy hace dos requests (`get_account_report` + `get_pesos`);
el segundo se reintenta, tarda 1,3–1,8 s y deja un warning `retry attempt`.

Pedido: exponer en la API pública la forma de obtener `Pesos` a partir de un `AccountReport`
ya obtenido, sin HTTP. La lógica ya existe como función interna
`_core.pesos_from_account_report(report, account_id)`. Mismas reglas que `get_pesos`
(t1 = t0 si falta el plazo "1" o su ARS; `PrimaryAPIError` nombrando la cuenta y qué faltó
si falta el plazo "0" o su ARS; nunca 0 ni None). `get_pesos` no cambia de firma ni de
comportamiento. Documentarlo en el README (con el motivo del 429) y en el changelog.

## Cambio C (aprobado por el usuario): comprobaciones en vivo en el driver `main_matriz.py`

Llevar al driver en vivo del repo las comprobaciones que hoy solo existen en un script
temporal: probe de `get_pesos` (y que coincide con `ARS.available` del account report),
chequeo de `Order.accountId` como `str` en las lecturas de órdenes, y cero
`decode divergence` en esas llamadas, espaciando las llamadas a la Risk API para no
disparar el 429. Respetar las convenciones del driver (probes account-scoped con
`PRIMARY_ACCOUNT`, SKIPPED cuando falta, allowlist de venue, solo lectura: nunca enviar ni
cancelar órdenes).
