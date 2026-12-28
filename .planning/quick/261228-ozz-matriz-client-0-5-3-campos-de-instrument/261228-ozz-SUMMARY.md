---
phase: quick-261228-ozz
plan: 01
subsystem: matriz-client
tags: [matriz-client, models, decode, risk-api, schema-snapshots, release]
requires: [matriz-client 0.5.2 (quick 261228-nx0)]
provides:
  - PositionInstrument, DetailedPositionItem models
  - InstrumentDetail +7 fields, Position +5 fields, InstrumentPositionReport +2 fields
  - DetailedPosition.lastCalculation int | None
  - main_matriz._schema_compatible / _open_key_paths / _SCHEMA_MODELS
  - real async Risk API probes in main_matriz.py
affects: [main_matriz.py live run, .planning/verification/schemas/matriz-client baselines]
tech-stack:
  added: []
  patterns: [Null Object nested model, model-derived open-key paths, driver-local tolerance]
key-files:
  created:
    - packages/matriz-client/tests/test_live_shapes_0_5_3.py
    - verification/test_main_matriz_0_5_3.py
  modified:
    - packages/matriz-client/src/matriz_client/models.py
    - packages/matriz-client/src/matriz_client/__init__.py
    - packages/matriz-client/tests/test_models.py
    - packages/matriz-client/tests/test_decode.py
    - packages/matriz-client/tests/test_core.py
    - verification/test_safemodel_diff_mapping_recursion.py
    - verification/snapshots/matriz-client-surface.txt
    - main_matriz.py
    - .github/workflows/ci.yml
    - packages/matriz-client/pyproject.toml
    - uv.lock
    - packages/matriz-client/README.md
    - CLAUDE.md
    - .planning/codebase/STACK.md
    - .planning/codebase/ARCHITECTURE.md
decisions:
  - "DetailedPosition.lastCalculation corrected str -> int (the only incompatible change); no string form accepted because the vendor doc never shows one"
  - "Snapshot tolerance is driver-local in main_matriz.py; open-key paths derive from model mapping hints, so verification/schema.py and other drivers stay untouched"
  - "Async Risk probes do not skip on token-auth failure (HTTP Basic, WR-04) and redact the account in ERROR-MAP text"
metrics:
  duration: ~45m
  completed: 2026-12-28
---

# Phase quick-261228-ozz Plan 01: matriz-client 0.5.3 Summary

matriz-client 0.5.3 declares every field that bbsa sends on the instrument and Risk endpoints: 7 new `InstrumentDetail` fields, `Position.instrument` (`PositionInstrument`) plus 4 `original*` fields, and `InstrumentPositionReport.instrumentMarketValue` plus `detailedPositions` (`DetailedPositionItem`, 25 fields). It also corrects `DetailedPosition.lastCalculation` to `int`. In `main_matriz.py`, the schema-snapshot comparison now tolerates int/float, null/empty and dynamic-key maps (D-25 unchanged), and the three async Risk API probes run for real.

## Commits

| Task | Commit | Description |
|------|--------|-------------|
| 1 | 5c38c3f (was afe3ad2) | Models (OZZ-1/2/3/3b), strict-decode tests on model, sync, Client, aio and AsyncClient, pinned-state tests updated, surface snapshot |
| 2 | 0ed3f18 (was 49c87e5) | `main_matriz.py` snapshot tolerance + async Risk probes, `verification/test_main_matriz_0_5_3.py`, ci.yml list |
| 3 | e67f2b3 (was 918dcc2) | Release 0.5.3 (pyproject, `__version__`, uv.lock), README v0.5.3, CLAUDE.md + codebase STACK/ARCHITECTURE |

## Requirement evidence

- **REQUEST §1 (OZZ-1):** `InstrumentDetail` ends with `securityId, securityIdSource, settlType(str), strike(float), underlying, securityType, symbol`. Covered by `test_new_fields_are_appended_last_in_request_order` and `test_instrument_detail_strict_without_divergence[values|nulls]`, with zero divergences under strict. The docstring, the field comment and the README all say `securityType`/`symbol` are assumed `str`.
- **REQUEST §2 (OZZ-2):** `PositionInstrument(symbolReference: str|None, settlType: int|None)`. `Position.instrument` uses `field(default_factory=PositionInstrument.empty)`. Tests: `test_positions_strict_without_divergence` (int and float `originalBuySize`, zero divergences) and `test_position_without_instrument_is_empty_model_not_none` (falsy `PositionInstrument`, not None, zero divergences).
- **REQUEST §3 (OZZ-3):** `DetailedPositionItem` has 25 fields in REQUEST order. `settlType`/`settlementDate` are int, `currency` is plain `str`, and the rest are `float | None`. `InstrumentPositionReport` adds `instrumentMarketValue` and `detailedPositions: list[DetailedPositionItem]`. `test_detailed_position_strict_without_divergence` decodes the report keys BOND/CEDEAR/NEGOTIABLE_OBLIGATION/STOCK with no `totalDailyDiffPlain` and zero divergences.
- **REQUEST §3b (OZZ-3b):** Measured before the change: an int `lastCalculation` gave a WARNING `type` divergence (`.lastCalculation`, declared str, observed int). It is now `int | None`. The decision is pinned by `test_string_last_calculation_is_one_type_divergence` (exactly one `type` record on `.lastCalculation`) and `test_string_last_calculation_is_fatal_under_strict` (`MatrizDecodeError`). The README marks it as the only incompatible change.
- **Strict decode, all four surfaces:** `test_sync_module_strict`, `test_sync_client_strict`, `test_async_module_strict` and `test_async_client_strict` each mock `/rest/instruments/details`, `/rest/instruments/detail`, `/rest/risk/position/getPositions/TEST-ACC-1` and `/rest/risk/detailedPosition/TEST-ACC-1`. All have zero divergences.
- **REQUEST §4 tolerance (OZZ-4):** `_schema_compatible` rules (18 parametrized cases), the open-key map cases (report gains BOND/symbols, currency map gains EUR) and the drift case (report leaf gains `vendorNew`). `_open_key_paths` returns exactly the plan's five expected sets, and `_SCHEMA_MODELS` keys equal `_SCHEMA_FILES`. In a tmp `_SCHEMA_DIR`, `_write_or_check_schema` behaves as follows:
  - Compatible: PASS "... sin drift (tolerancia matriz: ...)", no finding, baseline bytes unchanged.
  - Real drift: FINDING plus exactly one "Schema drift en get_detailed_positions", baseline bytes unchanged (D-25).
  - Missing baseline: "escrito ...".
  - The AST locks still pass: `test_drift_dedupe_falsification.py` (1 drift site, guard, tuple no-op) and `test_main_matriz_schema_snapshot_alignment.py` (5-arg spy signature).
- **REQUEST §4 async Risk probes:**
  - With PRIMARY_ACCOUNT, each probe gives PASS with the sync detail: "1 positions", "account received", "accountName received".
  - Each awaits `_arisk_pause` once. With the real pause and an injected `_RISK_ASLEEP`, three consecutive calls sleep twice.
  - Without PRIMARY_ACCOUNT: SKIPPED "no PRIMARY_ACCOUNT env var", no HTTP request, no pause.
  - With `_auth_failed=True` they still run.
  - An upstream status=ERROR gives an async ERROR-MAP finding whose `actual` contains `<PRIMARY_ACCOUNT>` and never the account, symbol or amount.
  - `_PARIDAD_EXCLUDED` is a module-level `frozenset({"field_type_map","schema_snapshot"})`, and `_async_main` still calls all three probes (AST test).
- **REQUEST §5 (OZZ-5):** Epoch-ms docs are in the `DetailedPosition` docstring and field comment, the `AccountReport.lastCalculation` comment (now "CONFIRMED by live observation") and the README "Modelos tipados" paragraph. The four stale matriz statements were fixed in CLAUDE.md, `.planning/codebase/STACK.md` and `ARCHITECTURE.md`, and nothing else changed: the diff is 4 lines in CLAUDE.md, 1 in STACK.md and 3 in ARCHITECTURE.md.
- **Entrega (OZZ-REL):** 0.5.3 is set in pyproject, `__version__` and uv.lock (a single-line lock diff, and `uv lock --check` passes). The wheel built to the scratchpad is `matriz_client-0.5.3-py3-none-any.whl` and was not committed. README `### v0.5.3` is in place. The surface snapshot diff touches only the DetailedPosition/InstrumentDetail/InstrumentPositionReport/Position lines plus the 2 new class lines.

## Verification results (local, Python 3.12.11)

| Command | Result |
|---------|--------|
| `uv run pytest packages/matriz-client -q` | 814 passed |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 287 files already formatted |
| `uv run lint-imports` | 5 kept, 0 broken |
| `uv run mypy` | no issues, 75 source files |
| `uv run mypy packages/matriz-client/tests` | no issues, 34 source files |
| `tools/check_decode_intactness.py`, `check_uniform_structure.py`, `check_surface_types.py` | all pass (0 violations) |
| `_decode.py` vs origin/main | byte-identical |
| ci.yml verification list (20 files, including the new one) | 259 passed |
| extra driver locks (schema_snapshot_alignment, single_client_instance, first_dict, bare_except) | 12 passed |
| `uv run pre-commit run --all-files` | all hooks Passed |
| other packages (iol, higyrus, ambito, wallets, market-data) | 311 / 303 / 208 (+1 deselected) / 10 / 727 passed |

Not run or not green:
- The Python 3.13 CI leg was skipped. The local `.venv` was not switched, as instructed.
- `verification/test_matriz_sweep_snapshot.py` and `verification/test_main_matriz_login_fail_uniformity.py` fail. Both are documented accepted debt ("ACEPTADO COMO DEUDA DOCUMENTADA — no reparar", HARN-04, broken since Phase 15), are not in ci.yml, and are unrelated to this change. They were not touched.
- No live API call was made. `main_matriz.py` / `main_verify.py` were not run.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Strict-mode leak from the new sync HTTP tests**
- **Found during:** Task 1
- **Issue:** By design (Phase 29 D-03), sync `Client._request` binds `_decode.STRICT_DECODE` and leaves it bound. The new strict sync tests therefore leaked strict mode into later tests: 8 unrelated failures in `test_models.py`, `test_logging.py` and `test_order_orig_cl_ord_id.py`.
- **Fix:** Added an autouse `_restore_strict_decode` fixture in `test_live_shapes_0_5_3.py` that resets the ContextVar after each test. No source change.
- **Commit:** 5c38c3f

**2. [Scope note] Leak assertion on schema-drift findings narrowed**
- **Found during:** Task 2
- **Issue:** The shared `schema_of` (out of scope, must not change) keeps dict KEYS, so a drift finding for `get_detailed_positions` contains the `report` symbol keys (never values). The test asserts that the account and amounts do not leak, and documents that symbols as keys do appear.
- **Commit:** 0ed3f18

Commit trailer: the orchestrator later rewrote the three task commits to use `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>` (new hashes above). The follow-up commits use the same trailer.

## Threat Flags

| Flag | File | Description |
|------|------|-------------|
| threat_flag: info-disclosure (RESOLVED in follow-up) | main_matriz.py | `schema_of` records dictionary keys, so open-map keys (account holdings) reached baselines and drift findings. Fixed by `_redact_open_keys` (commit 23246dc); F-87 redacted (commit e619871). |

## Notes for the orchestrator's live run

- Renewal mechanism (documented in the `_write_or_check_schema` docstring): delete `.planning/verification/schemas/matriz-client/<slug>.bbsa.json`, run live, and commit the re-captured file. An empty or null baseline is tolerated against anything, so the stale `"report": {}` baseline must be renewed or detection stays blind.
- `probes_paired` in the paridad line grows by 3.

## Known Stubs

None.

## Follow-up: open-key redaction (requested by the orchestrator)

**Commits:** `23246dc` fix (driver + tests), `e619871` docs (F-87 ledger redaction).

**Code (`main_matriz.py`):**
- `_redact_open_keys(schema, open_paths)` is pure. At every open-key path it collapses the mapping to `{"<key>": merged}`, where `merged` is the union (`_merge_schemas`) of the already-redacted value schemas. A nested open level collapses too. An empty open map stays `{}`.
- Why the union: it is order-independent and stable under int/float/null/empty variants (int+float -> float, null and empty yield to the informative side), and it keeps every field seen in any value, so a field added inside a map is still drift. A real type conflict is resolved deterministically by the smallest sorted `json.dumps`.
- `_write_or_check_schema` (same 5-argument signature, single drift site, dedupe guard before `_next_fid()`, D-25 never overwrite):
  - writes the redacted schema;
  - redacts the committed baseline in memory before the equality and compatibility checks, so old and new baselines both work;
  - builds the dedupe digest and the finding's Expected/Actual from the redacted schemas.

**What gets redacted, per `_SCHEMA_FILES` endpoint:**
- `get_detailed_positions`: `report` (contract-type keys) and `report{}` (symbol keys, i.e. holdings).
- `get_account_report`: `detailedAccountReports` (term keys "0"/"1"), `...availableToOperate.cash.detailedCash` and `...currencyBalance.detailedCurrencyBalance` (currency keys).
- `get_instrument_detail`: `tickPriceRanges` keys. `get_instruments_details`: `[].tickPriceRanges` keys.
- No change: `get_segments`, `get_all_instruments`, `get_instruments_by_cfi_ESXXXX`, `get_instruments_by_segment`, `get_market_data`, `get_trades`, `get_active_orders`, `get_filled_orders`, `get_all_orders`, `get_order_status`, `get_order_history`, `get_order_by_exec_id`, `get_positions`. Their schemas have no open maps; list items and values are recorded as types only.

**Tests:** 9 new offline tests in `verification/test_main_matriz_0_5_3.py` (55 in the file). They cover:
- nested collapse, order independence and purity;
- account-report terms and currencies;
- no-op for endpoints without maps;
- a written baseline and a drift finding with no synthetic keys;
- old un-redacted baseline vs live: no false drift;
- redacted round trip, with a new leaf field still reported;
- a key removed from a non-open dict still reported;
- the baseline never overwritten.

**Ledger:** In F-87, only the `- **Actual:**` line changed (59,766 chars down to 940; 4 contract types and 73 symbols collapsed). `- **Expected:**` was already `"report": {}` and stays byte-identical. A `- **Redacción:**` bullet was added. The ledger-pinning tests pass (39 passed).

**Other exposure found (not changed):**
- F-14, F-15, F-63, F-64: `Actual` carries the sample order `clOrdId:proprietary` from the remarkets era. This is an order identifier, not this account's.
- F-88: the `Actual` lists the account-report currency keys and terms "0"/"1". These are currencies, not instrument holdings; the driver now redacts them on future runs.
- F-11, F-12: `REM7374` is the vendor-doc sample account.
- F-13, F-66 and the header: a resolved public sample instrument symbol (first instrument from the listing, not a holding).
- Committed baselines: `.planning/verification/schemas/higyrus-client/get-posiciones.json`, `get-movimientos.json` and `get-posicion-valuada.json` have `sample_params.id_cuenta: "5208"`. The account number is in another package's baselines, which is out of scope here.
- No matriz baseline, the `run-evidence/matriz-client.json` file or `captures/matriz-instruments-details.json` (remarkets public instruments) contains the account number, holdings or order ids.

**Baselines to delete before the live re-capture** (bbsa only, keep `.remarkets.json`), under `.planning/verification/schemas/matriz-client/`: `get-instruments-details.bbsa.json`, `get-instrument-detail.bbsa.json`, `get-market-data.bbsa.json`, `get-active-orders.bbsa.json`, `get-filled-orders.bbsa.json`, `get-all-orders.bbsa.json`, `get-positions.bbsa.json`, `get-detailed-positions.bbsa.json`, `get-account-report.bbsa.json`. Also recommended: `get-trades.bbsa.json` (its schema is the degenerate `[]`, which blinds drift detection).

**Gates after the follow-up:**
- `pytest packages/matriz-client`: 814 passed.
- `ci.yml` verification list (20 files): 268 passed. Extra driver locks: 12 passed.
- ruff check: pass. ruff format --check: 287 files formatted.
- lint-imports: 5 kept, 0 broken.
- mypy: 75 files, no issues. mypy on matriz tests: 34 files, no issues.
- CI tools: pass. pre-commit: all hooks passed.

## Self-Check: PASSED

- FOUND: packages/matriz-client/tests/test_live_shapes_0_5_3.py
- FOUND: verification/test_main_matriz_0_5_3.py
- FOUND commits: 5c38c3f, 0ed3f18, e67f2b3, 23246dc, e619871
