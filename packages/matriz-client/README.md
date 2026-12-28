# matriz-client

Cliente Python para la **MATBA ROFEX [Primary API v1.21](./documentation/primary_api_llm.md)** — API REST + WebSocket para trading electrónico en el mercado de derivados y valores de Argentina. Envuelve los endpoints públicos (segments, instruments, orders, market data, risk) en funciones tipadas con manejo automático del token.

## Instalación

```bash
uv add matriz-client
# o, dentro del workspace:
uv sync
```

## Configuración

El cliente lee credenciales desde variables de entorno (cargadas con `python-dotenv`):

| Variable | Descripción |
|---|---|
| `PRIMARY_USER` | Usuario de la API (requerido) |
| `PRIMARY_PASSWORD` | Password de la API (requerido) |
| `PRIMARY_BASE_URL` | URL base REST. Default: `https://api.remarkets.primary.com.ar` (sandbox reMarkets). |

Si usás `.env`, cargalo en tu app antes de instanciar — la librería ya llama a `load_dotenv()` al import.

## Uso — REST

El cliente hace login automáticamente en la primera llamada que requiera token y lo refresca antes de su expiración (24 h server-side). No es necesario llamar a `login()` explícitamente — solo está expuesto por si querés validar credenciales temprano.

```python
import matriz_client as primary

segments = primary.get_segments()
instruments = primary.get_instruments_by_segment("DDF")

snapshot = primary.get_market_data("DLR/DIC23", depth=5)
print(snapshot.BI, snapshot.OF)

resp = primary.new_order(
    symbol="DLR/DIC23",
    side="BUY",
    qty=10,
    account="REM6771",
    price=210.5,
)
print(resp.clientId, resp.proprietary)
```

### Pesos disponibles por plazo — `get_pesos`

`get_pesos(account_id)` devuelve los pesos (ARS) disponibles de una cuenta en plazo 0 y
plazo 1, como un `Pesos` inmutable con dos `float`: `t0` y `t1`.

```python
import matriz_client as primary
from matriz_client import aio

pesos = primary.get_pesos("<cuenta>")
print(pesos.t0, pesos.t1)

# async, misma semántica:
pesos = await aio.get_pesos("<cuenta>")
```

- `t0` / `t1` son el `available` de `"ARS"` en
  `accountData.detailedAccountReports["0" | "1"].currencyBalance.detailedCurrencyBalance`.
- **Si el plazo `"1"` no existe** (mercado cerrado) o no trae un saldo ARS, `t1 == t0`.
  Es un caso normal: no lanza error ni registra un warning.
- Si falta el plazo `"0"`, o el plazo `"0"` no trae un saldo ARS, lanza `PrimaryAPIError`
  con un mensaje que nombra la cuenta y qué faltó. Nunca devuelve `0` ni `None`.
- Hace **una sola** llamada HTTP, al mismo endpoint que `get_account_report`
  (`GET /rest/risk/accountReport/{account_id}`), y propaga los errores de red,
  autenticación y HTTP igual que él.
- No usa `currentCash` ni `availableToOperate`: esos montos suman todas las monedas
  valuadas en pesos, no solo ARS.

También está disponible como método de `Client` y de `AsyncClient`.

#### Desde un `AccountReport` ya pedido — `Pesos.from_account_report`

Si ya tenés el `AccountReport` (por ejemplo, porque llamaste a `get_account_report`),
`Pesos.from_account_report(report)` calcula los mismos `Pesos` **sin ninguna llamada
HTTP**:

```python
import matriz_client as primary
from matriz_client import Pesos, aio

report = primary.get_account_report("<cuenta>")
pesos = Pesos.from_account_report(report)

# async: la llamada HTTP es async, la extracción es la misma función pura.
report = await aio.get_account_report("<cuenta>")
pesos = Pesos.from_account_report(report)
```

- Aplica exactamente las mismas reglas que `get_pesos` (que usa esta misma función):
  `t1 == t0` si falta el plazo `"1"` o su saldo ARS; `PrimaryAPIError` si falta el plazo
  `"0"` o su saldo ARS, con el mismo mensaje.
- `account_id` es opcional y sólo se usa para nombrar la cuenta en ese mensaje de error.
  Si no se pasa, se usa `report.accountName`, que es el mismo identificador que reciben
  `get_account_report` y `get_pesos`.
- No hace I/O ni registra logs.

**Por qué existe.** La Risk API responde **429** cuando recibe dos llamadas seguidas a
`GET /rest/risk/accountReport/{cuenta}` (se observa un límite de ~1 request por segundo).
Quien necesita el reporte y los pesos y llama `get_account_report` + `get_pesos` hace
dos requests al mismo endpoint: el segundo se reintenta, tarda 1,3–1,8 s y deja un
warning `retry attempt`. Con `Pesos.from_account_report` alcanza con una sola llamada.

## Uso — WebSocket

```python
import matriz_client as primary
from matriz_client import (
    ExecutionReportFrame,
    MarketDataFrame,
    PrimaryWsMessage,
    UnknownFrame,
)


def on_msg(msg: PrimaryWsMessage) -> None:
    if isinstance(msg, MarketDataFrame):
        print(msg.instrumentId.symbol, msg.marketData.BI, msg.marketData.OF)
    elif isinstance(msg, ExecutionReportFrame):
        print(msg.orderReport.clOrdId, msg.orderReport.status)
    elif isinstance(msg, UnknownFrame):
        print("unhandled frame:", msg.type, msg.raw)


primary.ws_connect(on_message=on_msg)  # login automático si hace falta
primary.ws_subscribe_market_data(["DLR/DIC23"], depth=5)
```

## Endpoints disponibles

REST (auth con `X-Auth-Token`, salvo Risk API que usa Basic):

| Función | Endpoint |
|---|---|
| `login()` | `POST /auth/getToken` |
| `get_segments()` | `GET /rest/segment/all` |
| `get_all_instruments()` / `get_instruments_details()` | `GET /rest/instruments/{all,details}` |
| `get_instrument_detail(symbol, market_id)` | `GET /rest/instruments/detail` |
| `get_instruments_by_cfi(cfi_code)` | `GET /rest/instruments/byCFICode` |
| `get_instruments_by_segment(segment_id, market_id)` | `GET /rest/instruments/bySegment` |
| `new_order(...)` / `replace_order(...)` / `cancel_order(...)` | `GET /rest/order/{newSingleOrder,replaceById,cancelById}` |
| `get_order_status` / `get_order_history` / `get_order_by_exec_id` | `GET /rest/order/{id,allById,byExecId}` |
| `get_active_orders` / `get_filled_orders` / `get_all_orders` | `GET /rest/order/{actives,filleds,all}` |
| `get_market_data(symbol, ...)` | `GET /rest/marketdata/get` |
| `get_trades(symbol, ...)` | `GET /rest/data/getTrades` |
| `get_positions(account)` (Risk, Basic Auth) | `GET /rest/risk/position/getPositions/...` |
| `get_detailed_positions(account)` (Risk) | `GET /rest/risk/detailedPosition/...` |
| `get_account_report(account)` (Risk) | `GET /rest/risk/accountReport/...` |
| `get_pesos(account)` (Risk) | `GET /rest/risk/accountReport/...` |

WebSocket:

| Función | Mensaje |
|---|---|
| `ws_connect(on_message, on_error, on_close)` | — |
| `ws_disconnect()` / `ws_is_connected()` | — |
| `ws_subscribe_market_data(symbols, ...)` | `{"type": "smd", ...}` |
| `ws_subscribe_order_reports(account, ...)` | `{"type": "os", ...}` |
| `ws_new_order(...)` / `ws_cancel_order(...)` | `{"type": "no" / "co", ...}` |

## Modelos tipados

`matriz_client` exporta `Literal` aliases (`Side`, `OrderType`, `TimeInForce`, `MarketId`, `SegmentId`, `CFICode`, `MarketDataEntry`, `OrderStatus`, `Currency`) y dataclasses safe-access (`SafeModel.from_api()`) para cada response. Los campos faltantes caen a defaults seguros (`[]`, modelo vacío, `None`, `{}`), por lo que `snapshot.SE.price` nunca lanza:

```python
from matriz_client import Side, OrderType, TimeInForce, Order, MarketDataSnapshot
```

`Order` (y por herencia `OrderReport`) trae `origClOrdId: str | None` desde 0.5.2: en
un pedido de cancelación es el `clOrdId` de la orden original (texto); en las demás
órdenes vale `None`.

`AccountReport.lastCalculation` y `DetailedPosition.lastCalculation` son `int`: un epoch
en **milisegundos** (confirmado en vivo el 2026-12-28). Se devuelven crudos, nunca se
convierten. Para obtener una fecha: `datetime.fromtimestamp(x / 1000, tz=UTC)`.

Modelos públicos: `Segment`, `Instrument`, `InstrumentDetail`, `InstrumentId`, `Order`, `OrderReport`, `NewOrderResponse`, `MarketDataSnapshot`, `MarketDataLevel`, `MarketDataEntryValue`, `Trade`, `Position`, `PositionInstrument`, `DetailedPosition`, `InstrumentPositionReport`, `DetailedPositionItem`, `AccountReport`, `DetailedAccountReport`, `AvailableToOperate`, `AvailableToOperateCash`, `CurrencyBalance`, `CurrencyBalanceDetail`, `Pesos`, `MarketDataFrame`, `ExecutionReportFrame`, `UnknownFrame`, `PrimaryWsMessage`, `AccountId`.

## Excepciones

- `PrimaryAPIError(status, description, message)` — payload con `status == "ERROR"`.
- `AuthenticationError` — credenciales faltantes o respuesta de login sin `X-Auth-Token`.

## Referencia de la API

- [`documentation/primary_api_llm.md`](./documentation/primary_api_llm.md) — markdown LLM-friendly (26 KB).
- [`documentation/Primary-API.md`](./documentation/Primary-API.md) — markdown completo (60 KB).
- [`documentation/Primary-API.pdf`](./documentation/Primary-API.pdf) — PDF original (604 KB).

Conceptos clave:

- `clOrdId` identifica un request; `orderId` identifica la orden en la bolsa.
- Segmentos: `DDF` (derivados financieros), `DDA` (agro), `DUAL`, `MERV` (mercados externos).
- Entries de market data: `BI` (bid), `OF` (offer), `LA` (last), `OP` (open), `CL` (close), `SE` (settlement), `OI` (open interest).

## Desarrollo

```bash
uv run pytest packages/matriz-client
uv run ruff check packages/matriz-client
uv run mypy packages/matriz-client/src
```

## Changelog

### v0.5.3

**Un cambio incompatible: corrección de tipo declarado de `DetailedPosition.lastCalculation`**
(`str | None` -> `int | None`). La API lo envía como entero (epoch en milisegundos, 13
dígitos, en vivo y en `documentation/Primary-API.md:1791`). Con 0.5.2 cada
`get_detailed_positions` que lo traía registraba una `decode divergence` (`type`,
`.lastCalculation`, declarado `str`, observado `int`) y, con `strict_decode`, levantaba
`MatrizDecodeError`. En modo observable el valor ya llegaba como `int` en runtime, así
que lo único que se rompe es el código que dependía de la anotación `str` (mypy,
operaciones de texto). Es el mismo tipo de corrección que `Order.accountId` en 0.5.0.
La documentación del proveedor nunca lo muestra como texto, por eso no se acepta una
forma string. Es el único cambio incompatible de esta versión.

**Campos opcionales y modelos nuevos** (agregados al final de cada modelo, sin cambiar
nombre, tipo ni posición de los existentes), observados en vivo contra
`https://api.bbsa.matrizoms.com.ar` el 2026-12-28:

- `InstrumentDetail` (`get_instruments_details` / `get_instrument_detail`): `securityId`,
  `securityIdSource`, `settlType`, `underlying`, `securityType`, `symbol` (`str | None`)
  y `strike` (`float | None`). `securityType` y `symbol` vinieron **siempre `null`** en
  vivo: su tipo `str` es **supuesto por el nombre**, no observado.
- `settlType` es **texto** en `InstrumentDetail` y **entero** en `Position.instrument` y
  `DetailedPositionItem`: cada uno se declara como llega.
- `Position` (`get_positions`): `instrument` (modelo nuevo `PositionInstrument`, con
  `symbolReference: str | None` y `settlType: int | None`; cuando falta es un modelo vacío
  y falsy, nunca `None`) y `originalBuyPrice`, `originalSellPrice`, `originalBuySize`,
  `originalSellSize` (`float | None`).
- `InstrumentPositionReport` (`DetailedPosition.report[tipo][símbolo]`):
  `instrumentMarketValue: float | None` y `detailedPositions: list[DetailedPositionItem]`
  (modelo nuevo, 25 campos; `settlementDate` es epoch en milisegundos y no se convierte).
  El `detailedDailyDiff` que muestra la muestra del proveedor no se modela porque no se
  observó en vivo; si llega se reporta como divergencia `extra` no fatal.

Repo (no forma parte del wheel): `main_matriz.py` compara los snapshots de esquema
tolerando int/float, null/vacío y mapas de claves dinámicas sin sobrescribir baselines
(D-25), y ejecuta los probes async de la Risk API.

### v0.5.2

**Sin cambios incompatibles.** Es un campo opcional nuevo y una función pública nueva:
ningún campo, modelo o función existente cambia de nombre, tipo, firma ni
comportamiento.

**Campo opcional nuevo `Order.origClOrdId: str | None`** (default `None`, agregado al
final de los campos para no alterar el orden posicional). Lo hereda `OrderReport`.
Cuando se cancela una orden, la API crea un pedido de cancelación con su propio
`clOrdId`, y al consultarlo (`get_order_status` con el `clOrdId` del pedido, o su
entrada en `get_all_orders`) la respuesta trae `origClOrdId` con el `clOrdId` de la
orden original. Con 0.5.1 se registraba como `decode divergence` (`extra`,
`.origClOrdId`, modelo `Order`); era la única divergencia que quedaba contra
`https://api.bbsa.matrizoms.com.ar`. Es **texto** y se conserva así (no se convierte a
número). Cuando no viene (la orden original, `get_order_history`), vale `None`, sin
error y sin aviso.

Revisión de la documentación del proveedor (`documentation/Primary-API.md` y
`documentation/primary_api_llm.md`): `origClOrdId` **no aparece** en ninguna parte. No
está en la muestra de execution report del WebSocket ni en la respuesta de
`replaceById`, que sólo devuelve `{clientId, proprietary}` (`NewOrderResponse`). Por eso
no se declaró en ningún otro modelo. Si un execution report del WebSocket lo trae, se
decodifica igual, porque `ExecutionReportFrame.orderReport` es un `OrderReport`, que
hereda de `Order`.

**Nueva `Pesos.from_account_report(report, account_id=None) -> Pesos`**: obtiene los
pesos de un `AccountReport` ya pedido, sin llamada HTTP y con las mismas reglas que
`get_pesos`. Evita el 429 de la Risk API ante dos `accountReport` seguidos (ver
"Desde un `AccountReport` ya pedido"). `get_pesos` mantiene su firma y su
comportamiento: ahora delega en esta función.

Repo (no forma parte del wheel): el driver `main_matriz.py` suma chequeos en vivo de
`get_pesos`, de `Order.accountId` como `str` y de cero divergencias de decode en las
lecturas de órdenes, y espacia las llamadas a la Risk API.

### v0.5.1

**Nueva función `get_pesos(account_id) -> Pesos`**, en el módulo sync, en `Client`, en
`matriz_client.aio` y en `AsyncClient`, con la misma semántica en todas las superficies.
Devuelve los pesos (ARS) disponibles de la cuenta en plazo 0 y plazo 1 con una sola
llamada a `GET /rest/risk/accountReport/{account_id}`.

**Nuevo modelo público `Pesos`**: dataclass inmutable (`frozen`) con `t0: float` y
`t1: float`.

- `t0` / `t1` = `detailedCurrencyBalance["ARS"].available` de los plazos `"0"` / `"1"`.
- Si el plazo `"1"` no existe (mercado cerrado), o no trae `currencyBalance`, `"ARS"` o un
  `available` numérico, `t1 == t0`, sin error y sin warning.
- Si falta el plazo `"0"`, o no trae un saldo ARS numérico, lanza `PrimaryAPIError` con un
  mensaje que nombra la cuenta y qué faltó.
- No usa `currentCash` ni `availableToOperate`.

`DetailedAccountReport.currencyBalance` ya estaba declarado desde 0.5.0; esta versión no
cambia ningún modelo existente ni `get_account_report`.

Caso borde conocido: un plazo `"1"` con `currencyBalance: {}` (objeto sin
`detailedCurrencyBalance`) igual da `t1 == t0`, pero sigue registrando la divergencia de
decode `missing` que ya registraba `get_account_report` (fatal con `strict_decode`).

### v0.5.0

**Sin cambios incompatibles en tipos declarados.** Ningún campo existente cambia de
nombre ni de tipo. Esta versión corrige las divergencias entre los modelos y lo que
devuelve la API real, detectadas con 0.4.0 contra `https://api.bbsa.matrizoms.com.ar`
(cada una aparecía en el logger `matriz_client` como `decode divergence`). Se sube la
minor porque es una versión de features: agrega campos y modelos públicos (en la línea
0.x cada release sube la minor: 0.3.0 tuvo rupturas y 0.4.0 fue sólo un fix).

**`Order.accountId` sigue siendo `str | None` (opción b)**

La API envía `"accountId": {"id": "5208"}`, no un string. Hasta 0.4.0 el decoder
reportaba la divergencia y dejaba pasar el `dict` en un campo tipado `str`, lo que
rompía a quien confiaba en el tipo (por ejemplo un `INSERT` con "expected str, got
dict"). Ahora el decoder desenvuelve `{"id": "..."}` y guarda el string, en **todos**
los endpoints que devuelven `Order`/`OrderReport`: estado de orden
(`get_order_status`), por `execId` (`get_order_by_exec_id`), historial
(`get_order_history`), activas (`get_active_orders`), operadas (`get_filled_orders`),
todas (`get_all_orders`) y los execution reports del WebSocket
(`ExecutionReportFrame.orderReport`). Aplica igual al cliente sync y a
`matriz_client.aio`, que comparten el mismo decode. La forma string plana se sigue
aceptando. Sólo se desenvuelve un objeto cuyas claves son exactamente `{"id"}`:
cualquier otra forma se sigue reportando como divergencia `type`.

Nota de comportamiento: quien, con 0.4.0 o anterior, leía el `dict` que se filtraba en
runtime (`order.accountId["id"]`) ahora recibe el `str` que el tipo siempre prometió.
Se descartó la opción (a) (modelo anidado `AccountId` en `Order.accountId`) porque
cambiaba el tipo declarado y rompía a todo consumidor que lee `order.accountId` como
`str`; la documentación del proveedor muestra la forma objeto en todas las muestras de
órdenes, así que (b) no rompe ningún otro endpoint.

**Campos nuevos (todos opcionales, default `None`, agregados al final)**

- `Order` (y por herencia `OrderReport`): `displayQty: int | None`,
  `iceberg: str | None`, `numericOrderId: str | None`,
  `originatingUsername: str | None`, `secondaryTradeID: str | None`. `iceberg` llega
  como **texto** (por ejemplo `"true"`), no como booleano, y se conserva así.
- `AccountReport`: `hasError: bool | None`, `lastCalculation: int | None`,
  `uncoveredMarginA3: float | None`. `lastCalculation` es el entero **crudo**: la
  documentación de Primary API no indica la unidad; las muestras (13 dígitos, por
  ejemplo `1669996836647`) son consistentes con epoch en **milisegundos**, pero no está
  confirmado, así que **no se convierte**.
- `DetailedAccountReport` (cada valor de `detailedAccountReports`):
  `availableToOperate: AvailableToOperate` y `currencyBalance: CurrencyBalance`.

**Modelos públicos nuevos**: `AvailableToOperate` (`cash`, `movements`, `total`,
`pendingMovements`), `AvailableToOperateCash` (`totalCash`,
`detailedCash: dict[str, float]`), `CurrencyBalance`
(`detailedCurrencyBalance: dict[str, CurrencyBalanceDetail]`) y
`CurrencyBalanceDetail` (`consumed`, `available`). Las claves de moneda son dinámicas
(observadas: `"ARS"`, `"U$S"`, `"USD C"`, `"USD D"`, `"USD DB"`, `"USD G"`,
`"USD MtR"`, `"USD R"`, `"USD UY"`) y se modelan como `dict[str, ...]`, no como campos
fijos. Los campos que son objetos (`availableToOperate`, `currencyBalance`, `cash`)
no son `None` cuando faltan: siguiendo la convención Null Object del repo, valen el
modelo vacío (falsy, `if report.currencyBalance:` sigue funcionando) y el acceso
encadenado nunca lanza. `availableToOperate.credit` y `errorDetail` no se modelan
(tipo desconocido); si llegan se reportan como `extra` no fatal.

**Fix del decoder: mapas dentro de modelos anidados**

Un campo `dict[...]` dentro de un modelo anidado ahora se decodifica igual que uno de
primer nivel: los valores salen tipados (enteros ensanchados a `float`, modelos en vez
de `dict` crudos) y un mapa ausente vale `{}` en lugar de `None`.

**Resultado**: con las formas observadas contra bbsa con 0.4.0, `get_account_report` y
`get_order_status` (sync y `aio`) ya no emiten ningún `decode divergence`.

### v0.4.0

- Fix: en el `Client` sync, el re-auth ante un 401 ahora invalida el `TokenStore` y
  obtiene un token nuevo (espejo del cliente `aio`, PR #18).

### v0.3.0

**Cuatro campos `dict[str, Any]` de los modelos de riesgo pasan a tipos concretos, y
`get_detailed_positions`/`get_account_report` dejan de decodificar desde el nivel de
anidamiento equivocado** (breaking, minor bump en línea 0.x — todo consumidor que lea
estos campos por clave necesita migrar).

**Ruptura: acceso por clave → atributo tipado**

| Antes (0.2.0 publicado) | Ahora (0.3.0) |
| --- | --- |
| `report.portfolio` era `dict[str, Any]` (siempre `{}` en la práctica) | `report.portfolio` es `float \| None` — chequear `is None`, no `== {}` |
| `detail.tickPriceRanges["0"]["tick"]` | `detail.tickPriceRanges["0"].tick` (`dict[str, TickPriceRange]`) |
| `pos.report["<acct>"]["<sym>"]["instrumentCurrentSize"]` | `pos.report["<acct>"]["<sym>"].instrumentCurrentSize` (`dict[str, dict[str, InstrumentPositionReport]]` — **dos** niveles) |
| `acct.detailedAccountReports["<k>"]["settlementDate"]` | `acct.detailedAccountReports["<k>"].settlementDate` (`dict[str, DetailedAccountReport]` — **un** nivel) |

Los cuatro campos afectados son `portfolio` y `detailedAccountReports` sobre
`AccountReport`, `tickPriceRanges` sobre `InstrumentDetail`, y `report` sobre
`DetailedPosition`.

`tickPriceRanges`, `report` y `detailedAccountReports` conservan el `dict` externo (la
clave sigue siendo el número de cuenta, el símbolo o el índice del rango, que viaja
como dato); lo que deja de ser `dict` es la **hoja**. Un acceso por clave sobre esa
hoja levanta `TypeError`: los modelos son dataclasses *frozen* con `slots` y no son
subscriptables.

**Corrección de comportamiento: unwrap del envelope de Risk**

`get_detailed_positions` y `get_account_report` decodificaban desde el nivel de
anidamiento equivocado y devolvían modelos con **todos** los campos en su default —
un `DetailedPosition` o un `AccountReport` vacío, sin error y sin registro de
divergencia. La corrección desenvuelve las claves de envelope del proveedor
`detailedPosition` y `accountData` antes de decodificar.

Bajo la disposición `strict-unwrap`, un body de Risk **plano** (sin envelope) ahora
**levanta** en lugar de decodificar en silencio. El efecto para el consumidor es de
dos caras: quien venía tolerando modelos de Risk todos-en-default ahora ve datos
reales — o un `PrimaryAPIError` donde antes veía un modelo vacío. Es un cambio de
comportamiento, no sólo de tipo, y no aparece en la tabla de arriba.

**Flip de truthiness — la parte que el typechecker NO atrapa**

`portfolio`, sobre `AccountReport`, era un `dict` que en la práctica llegaba
**siempre** `{}`, y
un dict vacío es falsy. Ahora es un escalar `float | None`. Un consumidor que ramifique
por comparación contra el dict vacío (`if report.portfolio == {}:`, `if not
report.portfolio:` escrito para atrapar ese `{}`) **deja de tomar esa rama, en
silencio**: no levanta, no rompe el build y mypy no dice una palabra, porque el tipo
declarado ahora es correcto. Revisar a mano cada chequeo sobre este campo antes de
actualizar, y migrar a `is None`.

**Aditivo, no breaking**

Nada de lo que sigue rompe código existente; se lista aparte de la tabla de migración
a propósito.

- **Seis alias `@property` sobre `MarketDataSnapshot`**, vistas de sólo lectura sobre
  las claves de wire ya existentes: `bids`/`offers` → `list[MarketDataLevel]` sobre
  `BI`/`OF`, y `last`/`settlement`/`close`/`open_interest` → `MarketDataEntryValue`
  sobre `LA`/`SE`/`CL`/`OI`. El acceso por clave sigue funcionando igual que antes.
  `OP` y los siete escalares extra de matriz quedaron **deliberadamente excluidos**.
- **Tipos nuevos en `__all__`:** `TickPriceRange`, `InstrumentPositionReport`,
  `DetailedAccountReport` y `MatrizDecodeError`.
- **Parámetro keyword-only `strict_decode`** (`bool | None`) en `Client`, `AsyncClient`
  y `configure`.
