---
phase: quick-261228-nx0
plan: 01
subsystem: matriz-client
tags: [matriz-client, release, decode, risk-api, driver]
requires: [matriz-client 0.5.1]
provides: [Order.origClOrdId, Pesos.from_account_report, main_matriz live checks 0.5.2]
affects: [packages/matriz-client, main_matriz.py, .github/workflows/ci.yml]
tech-stack:
  added: []
  patterns: [pure classmethod as single implementation shared by sync/async, injectable sleepers for rate-limit spacing]
key-files:
  created:
    - packages/matriz-client/tests/test_order_orig_cl_ord_id.py
    - packages/matriz-client/tests/test_pesos_from_account_report.py
    - verification/test_main_matriz_live_checks_0_5_2.py
  modified:
    - packages/matriz-client/src/matriz_client/models.py
    - packages/matriz-client/src/matriz_client/_core.py
    - packages/matriz-client/src/matriz_client/__init__.py
    - packages/matriz-client/pyproject.toml
    - packages/matriz-client/README.md
    - uv.lock
    - verification/snapshots/matriz-client-surface.txt
    - main_matriz.py
    - .github/workflows/ci.yml
decisions:
  - "Pesos.from_account_report is a classmethod on Pesos (pure, one entry point for sync and async); _core.pesos_from_account_report is a one-line delegate"
  - "Without account_id, the rule-4 error names report.accountName"
  - "Driver Risk API spacing _RISK_MIN_INTERVAL_S = 1.5 s, applied in _envelope_probe and the new pesos probes"
  - "Driver ERROR-MAP findings redact PRIMARY_ACCOUNT from the exception text"
metrics:
  duration: ~35 min
  completed: 2026-12-28
  tasks: 3
---

# Quick 261228-nx0: matriz-client 0.5.2 Summary

matriz-client 0.5.2 adds the text field `Order.origClOrdId: str | None` (the last field, inherited by `OrderReport`), which removes the last decode divergence seen against bbsa. It also adds the public `Pesos.from_account_report`, which builds pesos from an `AccountReport` with no HTTP call. `main_matriz.py` gains read-only live checks (typed order reads, get_pesos) and spaces Risk API calls. Everything is tested offline.

## Commits

| Task | Commit | Description |
|------|--------|-------------|
| 1 | 9e13ea6 | feat: Order.origClOrdId and Pesos.from_account_report (+ tests) |
| 2 | 98efed7 | feat: main_matriz live checks for 0.5.2 with Risk API spacing (+ offline test, ci.yml) |
| 3 | 9dced59 | chore: release matriz-client v0.5.2 (version, lock, snapshot, README) |

## Requirement evidence

### A: `Order.origClOrdId`
- `models.py`: `origClOrdId: str | None = None` comes right after `secondaryTradeID`. The test `test_orig_cl_ord_id_is_last_order_field_and_inherited` checks `fields(Order)[-1].name == "origClOrdId"`. In `OrderReport` the order is `[..., origClOrdId, wsClOrdId]`.
- Before the change, offline on 0.5.1 under strict decode, both REQUEST examples emitted exactly ONE record each: `('INFO', 'extra', '.origClOrdId', 'Order')`. Example 2 (`orderId: null`, no `instrumentId`/`execId`) had **no other divergence**, so there was nothing to report or widen.
- After the change, both examples decode under strict_decode with zero `decode divergence` records. `origClOrdId == "537047905008796"` / `"537042052008778"` and is a `str`. This holds at model level and over HTTP: `get_order_status` (example 1) and `get_all_orders` (example 2) on the sync module, `Client`, `matriz_client.aio` and `AsyncClient`, each with strict_decode on.
- An order without `origClOrdId` gives `None`, zero divergences and no WARNING+ records, on sync and async, module and client.
- A WS `ExecutionReportFrame` whose `orderReport` carries it decodes it with zero divergences, through inheritance.
- T-nx0-01: a numeric `origClOrdId` gives a WARNING `type` divergence in observable mode and `MatrizDecodeError` under strict. It is never coerced. In observable mode `_decode` leaves the raw value in place, which is existing behavior; `_decode.py` was not touched.
- A.5: `grep -i origclordid` over `packages/matriz-client/documentation/` (Primary-API.md and primary_api_llm.md) finds 0 matches. The replaceById response (Primary-API.md ~796-805) is `{clientId, proprietary}`, i.e. `NewOrderResponse`. The WS execution report sample does not have the field. So no other model was declared. The README v0.5.2 changelog says this, and notes that WS reports inherit the field through `OrderReport`.
- `_decode.py`: `git diff --quiet origin/main -- .../_decode.py` passes. `check_decode_intactness` is green.

### B: `Pesos.from_account_report(report, account_id=None) -> Pesos`
- The rule 1-4 logic and `_ars_available` moved from `_core.py` to `models.py` unchanged, with byte-identical error descriptions including the `get_pesos:` prefix. `_core.pesos_from_account_report` is now a one-line delegate, so `get_pesos` goes through the same code.
- `test_pesos_from_account_report.py` covers every rule 1-3 case plus int amounts:
  - The result equals `get_pesos` on the same mocked payload, on sync and aio.
  - In every rule-4 case (including text/bool amounts), both raise `PrimaryAPIError` with identical `str(exc)`.
  - Without `account_id`, the message names `report.accountName` and matches the message with an explicit id.
  - The pure call makes zero HTTP requests and logs nothing.
  - `inspect.signature(get_pesos)` is `"(account_id: 'str') -> 'Pesos'"` on both modules.
- `test_get_pesos.py` was not modified and passes.
- README: new subsection "Desde un `AccountReport` ya pedido — `Pesos.from_account_report`" with sync and async examples and the 429 motivation (~1 req/s, retry, 1.3–1.8 s, `retry attempt` warning).

### C: `main_matriz.py` live checks
- `probe_order_reads_typed` (sync) and `probe_order_reads_typed_async` call the typed `get_active_orders`/`get_filled_orders`/`get_all_orders`. They also call `get_order_status`/`get_order_history` when sample ids are set, and `get_order_by_exec_id` when `_SAMPLE_EXEC_ID` is set. Each call is wrapped in `endpoint_scope`.
  - A non-str `accountId` gives FINDING plus one SHAPE finding (type names only).
  - Any divergence gives FINDING `"{n} decode divergence(s): Model.path kind"`, with no second finding.
  - Zero orders gives SKIPPED `"no orders returned"`.
  - Otherwise PASS `"{n} orders, accountId str, {m} with origClOrdId, 0 divergences"`.
  - SKIPPED without PRIMARY_ACCOUNT, and SKIPPED `"auth failed: ..."` on the token cascade.
- `probe_get_pesos` / `probe_get_pesos_async` run: pause, then typed `get_account_report`, then the ARS available read by hand (t1 falls back to t0), then `Pesos.from_account_report`, then pause, then `get_pesos`.
  - A mismatch gives one SHAPE finding that names the term (t0/t1), with no amounts and a note that balances can move between calls.
  - A `PrimaryAPIError` gives an ERROR-MAP finding with the account redacted.
  - The probe is not skipped on `_auth_failed` (Risk uses HTTP Basic, WR-04).
- Risk spacing:
  - `_RISK_MIN_INTERVAL_S = 1.5`, `_last_risk_call`, and injectable sleepers `_RISK_SLEEP`/`_RISK_ASLEEP`.
  - The pure `_risk_wait_seconds`, plus `_risk_pause()` / `_arisk_pause()`.
  - `_envelope_probe` calls `_risk_pause()` when `auth_basic_fn is not None`. The `expected_dict` set is intact.
- `_count_decode_divergences()` adds a handler to the `matriz_client` logger. It raises the logger to INFO only when needed and restores both the level and the handler on exit. A test checks this.
- Wiring: in `main()` the probes run after the sweep and before `field_type_map`. In `_async_main()` they run after `probe_get_account_report_async`. The docstrings were updated (async count 22 -> 24, module docstring).
- Offline test `verification/test_main_matriz_live_checks_0_5_2.py` has 32 tests and is enrolled in the ci.yml lint-job list. It covers:
  - spacing, including `_envelope_probe` spacing two consecutive account-report probes;
  - PASS, FINDING and SKIPPED, sync and async;
  - no leak of account, amounts or values into details or findings.

### Release
- Version 0.5.2 is set in `pyproject.toml`, in `__version__`, and in `uv.lock` (a single-line diff; `uv lock --check` passes). `uv build` produced `matriz_client-0.5.2-py3-none-any.whl` in the scratchpad; it was not committed.
- The snapshot diff is limited to the `Order` and `OrderReport` lines. Each gains `origClOrdId: 'str | None' = None`, and in `OrderReport` it comes before `wsClOrdId`.
- The README `### v0.5.2` entry states **"Sin cambios incompatibles."**

## Gate results (all run locally after Task 3)

| Gate | Result |
|------|--------|
| `uv lock --check` | pass |
| `uv run pytest packages/matriz-client -q` | 796 passed, 0 failed |
| `uv run ruff check .` | pass |
| `uv run ruff format --check .` | pass (285 files) |
| `uv run lint-imports` | 5 kept, 0 broken |
| `uv run mypy` | 0 issues (75 files) |
| `mypy packages/<pkg>/tests` x6 | 0 issues each (matriz: 33 files) |
| `tools/check_decode_intactness.py`, `check_uniform_structure.py`, `check_surface_types.py` | pass (0 violations) |
| `logging.basicConfig` / `logging.root` grep on packages/*/src | none |
| ci.yml verification list (19 files incl. new one) | 213 passed |
| Extra driver gates (single client instance, bare except, first_dict, schema_snapshot_alignment) | pass (in the 113-test Task 2 run) |
| `uv run pre-commit run --all-files` | all hooks passed |

Not run: the Python 3.13 leg, which the constraints say to skip so the local `.venv` is not switched. No live calls were made, and neither `main_matriz.py` nor `main_verify.py` was run against the network.

## Deviations from Plan

**1. [Rule 1 - Test correction] The numeric `origClOrdId` test**
- **Found during:** Task 1
- **Issue:** My first draft asserted that a numeric value is "not an int" after decoding. In observable mode the existing `_decode` keeps the raw value and reports a `type` divergence. It does not coerce or drop the value.
- **Fix:** The test now asserts the documented contract: one WARNING `type` divergence on `.origClOrdId` in observable mode, and `MatrizDecodeError` under strict. Library code was not changed.
- **Commit:** 9e13ea6

**2. [Rule 2 - Security] Account redaction in driver ERROR-MAP findings**
- **Found during:** Task 2
- **Issue:** The rule-4 `PrimaryAPIError` message (`get_pesos: account '...'`) and upstream error text can contain the account. The constraints forbid account numbers in findings.
- **Fix:** Added `_redact_account()`, which replaces `PRIMARY_ACCOUNT` with `<PRIMARY_ACCOUNT>` in the `actual` text of the new probes' ERROR-MAP findings. Tests assert no leak.
- **Commit:** 98efed7

Example 2 showed no divergence other than `origClOrdId`, so there was nothing to report on that point.

## Known Stubs

None.

## Self-Check: PASSED
- Created files exist: test_order_orig_cl_ord_id.py, test_pesos_from_account_report.py, test_main_matriz_live_checks_0_5_2.py.
- Commits 9e13ea6, 98efed7 and 9dced59 are on branch `feat/matriz-0-5-2`.
