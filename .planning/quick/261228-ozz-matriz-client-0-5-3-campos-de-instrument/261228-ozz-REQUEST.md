# Requerimiento — matriz-client 0.5.3

Partir de la 0.5.2. Versión nueva: 0.5.3. El usuario aprobó implementar los cinco puntos
de abajo ("todos los puntos propuestos"), y dejar explícitamente AFUERA: (a) el caso
`currencyBalance: {}` (no tocar ese decode), (b) cualquier envío/cancelación de órdenes.

Las formas de abajo son observaciones EN VIVO (solo tipos, sin valores) contra
`api.bbsa.matrizoms.com.ar`, cuenta con 73 posiciones, 2026-12-28. Los fixtures de test
deben usar valores sintéticos, nunca datos reales de la cuenta.

## 1. `InstrumentDetail`: 7 campos que la API envía y el modelo no declara

`GET /rest/instruments/details` y `GET /rest/instruments/detail`. Presentes en los 13.665
instrumentos (hoy 7 `decode divergence` de tipo `extra` por llamada).

| Campo | Tipo observado | Declarar |
|---|---|---|
| `securityId` | str o null | `str \| None = None` |
| `securityIdSource` | str o null | `str \| None = None` |
| `settlType` | str o null | `str \| None = None` |
| `strike` | float o null | `float \| None = None` |
| `underlying` | str | `str \| None = None` |
| `securityType` | SIEMPRE null | `str \| None = None` (tipo supuesto por el nombre; decirlo en docstring y changelog) |
| `symbol` | SIEMPRE null | `str \| None = None` (ídem) |

Agregar al final del modelo, sin cambiar los existentes.

## 2. `Position`: 5 campos sin declarar

`GET /rest/risk/position/getPositions/{account}`. Item observado:

    {"buyPrice": float, "buySize": float, "instrument": obj, "originalBuyPrice": float,
     "originalBuySize": float|int, "originalSellPrice": float, "originalSellSize": int,
     "sellPrice": float, "sellSize": float, "symbol": str, "totalDailyDiff": float,
     "totalDiff": float, "tradingSymbol": str}
    instrument = {"settlType": int, "symbolReference": str}

- `instrument`: modelo anidado nuevo con `symbolReference: str | None`, `settlType: int | None`
  (acá `settlType` es ENTERO; en `InstrumentDetail` es texto: cada uno como llega).
- `originalBuyPrice`, `originalSellPrice`, `originalBuySize`, `originalSellSize`: `float | None`.

## 3. `DetailedPosition`: detalle por instrumento

`GET /rest/risk/detailedPosition/{account}`. Top-level observado:
`{"account": str, "totalMarketValue": float, "report": dict, "lastCalculation": int}`
(`totalDailyDiffPlain` NO vino). Claves de primer nivel de `report` observadas:
`BOND`, `CEDEAR`, `NEGOTIABLE_OBLIGATION`, `STOCK` (abiertas, no enumerar).

Cada entrada `report[tipo][instrumento]`:

    {"detailedPositions": list, "instrumentCurrentSize": float,
     "instrumentFilledSize": float|int, "instrumentInitialSize": float|int,
     "instrumentMarketValue": float}

Sin declarar hoy: `instrumentMarketValue` (`float | None`) y `detailedPositions`
(lista de objetos; modelo nuevo). Item de `detailedPositions` (25 campos; en las 73
entradas la lista tuvo exactamente 1 elemento):

    {"symbolReference": str, "settlType": int, "settlementDate": int, "contractType": str,
     "priceConversionFactor": float, "contractSize": float, "marketPrice": float,
     "currency": str, "exchangeRate": float, "contractMultiplier": float,
     "totalInitialSize": float|int, "buyInitialSize": float|int, "sellInitialSize": float|int,
     "buyInitialPrice": float|int, "sellInitialPrice": int,
     "totalFilledSize": float|int, "buyFilledSize": float|int, "sellFilledSize": float|int,
     "buyFilledPrice": float|int, "sellFilledPrice": float|int,
     "totalCurrentSize": float, "buyCurrentSize": float, "sellCurrentSize": float,
     "marketValue": float, "tradingSymbol": str}

Montos/tamaños/precios → `float | None`; `settlType` y `settlementDate` → `int | None`
(`settlementDate` parece epoch ms; no convertir).

### 3b. A verificar: `DetailedPosition.lastCalculation`

Está declarado `str | None` pero en vivo llega `int` (13 dígitos, epoch ms). Verificar si
hoy produce una divergencia de tipo. Si es así, es el mismo problema que tuvo
`Order.accountId` (tipo declarado que no coincide con el wire): corregir a `int | None`
y MARCARLO EXPLÍCITAMENTE en el changelog como corrección de tipo declarado (cambio
incompatible para quien dependiera de la anotación `str`; en runtime ya llegaba el int).
Si la doc del proveedor lo muestra como string en algún caso, aceptar ambas formas sin
divergencia y explicarlo.

## 4. Driver y snapshots (sin impacto en el paquete)

- Los 8 drifts de snapshots de esquema (F-81..F-88 en
  `.planning/verification/matriz-client-findings.md`) son contra baselines de agosto o
  de endpoints por cuenta sin baseline. Varios volverían a saltar aunque se renueven,
  porque (i) un mismo campo numérico llega como `int` o `float` según el valor y (ii) hay
  mapas con claves dinámicas (monedas, tipos de contrato, símbolos) y listas/objetos que
  a veces llegan vacíos o null. Hacer que la comparación de snapshots tolere (i) y (ii),
  respetando la regla existente D-25 (no sobreescribir baseline ante drift real). La
  renovación de los baselines en sí requiere una corrida en vivo: la hace el orquestador
  después; el plan debe dejar claro el mecanismo para renovarlos.
- Habilitar los probes async de la Risk API (`get_positions_async`,
  `get_detailed_positions_async`, `get_account_report_async`), hoy SKIPPED con
  "Risk API auth_basic out-of-scope for Phase 10 async paridad (D-09; Phase 11 CR-08)",
  ya que `matriz_client.aio` los soporta. Con el espaciado de Risk API existente
  (`_arisk_pause`). Mantener las convenciones del driver (PRIMARY_ACCOUNT, SKIPPED sin
  ella, solo lectura, salida sin cuenta/montos/identificadores) y actualizar los tests
  del driver que fijen el estado anterior.

## 5. Documentación

- `lastCalculation` es epoch en milisegundos (confirmado por observación en vivo:
  `1798486676113` ≈ 2026-12-28). Documentarlo en docstrings y README para
  `AccountReport` y `DetailedPosition`, sin convertir el valor.
- `CLAUDE.md` (raíz): dice que matriz-client está en v0.1.1 y que `matriz_client` no tiene
  cliente async (`aio.py` "absent in matriz", "No async support in matriz"). Corregir solo
  esas afirmaciones desactualizadas sobre matriz-client; no reescribir el resto.

## Entrega

- Versión 0.5.3 en `pyproject.toml`, `__version__`, `uv.lock`; snapshot de superficie.
- Entrada `### v0.5.3` en el changelog del README del paquete, indicando campos/modelos
  nuevos, los dos campos con tipo supuesto, y marcando explícitamente cualquier cambio
  incompatible (ver 3b). Si no hay ninguno, decirlo.
- Tests de decode con fixtures sintéticos de las formas de arriba, en `strict_decode`,
  sin divergencias, para sync y `matriz_client.aio`.
- Campos objeto (p. ej. `Position.instrument`) siguen la regla del repo: modelo vacío
  cuando falta, no `None`.
