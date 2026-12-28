---
phase: quick-261228-lg1
plan: 01
subsystem: matriz-client
tags: [decode, models, matriz, release]
requires: []
provides:
  - "Order.accountId {\"id\": ...} unwrap (option b) on every Order/OrderReport path"
  - "depth-agnostic mapping pass in models.py"
  - "AvailableToOperate, AvailableToOperateCash, CurrencyBalance, CurrencyBalanceDetail public models"
  - "matriz-client 0.5.0"
affects: [matriz-client consumers reading Order.accountId, AccountReport, DetailedAccountReport]
tech-stack:
  added: []
  patterns:
    - "pre-walk copy-on-write wire normalization driven by a per-model class attribute"
    - "post-walk recursive mapping pass rebuilding nested frozen dataclasses via dataclasses.replace"
key-files:
  created:
    - packages/matriz-client/tests/test_live_shapes_0_5_0.py
  modified:
    - packages/matriz-client/src/matriz_client/models.py
    - packages/matriz-client/src/matriz_client/__init__.py
    - packages/matriz-client/tests/test_decode.py
    - packages/matriz-client/tests/test_models.py
    - packages/matriz-client/pyproject.toml
    - packages/matriz-client/README.md
    - verification/snapshots/matriz-client-surface.txt
    - verification/test_safemodel_diff_mapping_recursion.py
    - uv.lock
decisions:
  - "Option (b): Order.accountId stays str | None; {\"id\": x} is unwrapped pre-walk only when the key set is exactly {\"id\"}"
  - "lastCalculation kept as raw int (unit undocumented; samples consistent with epoch ms)"
  - "Object-valued new fields are non-optional Null Objects (surface gate forbids Model | None)"
  - "_wire_id_wrapped is an UNANNOTATED class attribute so it never appears in get_type_hints"
  - "Version 0.5.0 (minor bump: feature release adding public models/fields, no incompatible declared-type change)"
metrics:
  completed: 2026-12-28
  tasks: 3
  files: 10
---

# Quick 261228-lg1: matriz-client 0.5.0, decode divergences fixed — Summary

matriz-client 0.5.0 unwraps `Order.accountId` from `{"id": "5208"}` to `"5208"` while keeping the declared `str | None` type (option b). It declares the 8 missing fields plus 4 new currency-map models, and makes the matriz mapping axis decode maps inside nested models. `get_account_report` and `get_order_status`, both sync and `aio`, now emit zero `decode divergence` records for the shapes observed live against bbsa.

## Commits

| Task | Commit | Description |
|------|--------|-------------|
| 1 (RED) | fc9cf38 | Failing tests: accountId unwrap, nested mapping pass, guard supersession |
| 1 (GREEN) | da2d97e | `_normalize_wire` (accountId unwrap) + depth-agnostic `_apply_mapping_policy` |
| 2 | 5ab8575 | New fields and models, exports, live-shape sync/async tests, pinned tests, snapshot |
| 3 | 7663e49 | Version 0.5.0 (pyproject, `__version__`, uv.lock) + README changelog |

## Requirements: evidence

1. **`Order.accountId` stays `str | None` and decodes `{"id": "5208"}` to `"5208"`; a plain string still works, on every Order path.**
   - The declared type is unchanged. Surface snapshot: `accountId: 'str | None' = None` on both `Order` and `OrderReport`.
   - Every REST path (`get_order_status`, `get_order_history`, `get_active_orders`, `get_filled_orders`, `get_all_orders`, `get_order_by_exec_id`) goes through `_core.parse_* -> Order.from_api` (`_core.py:759,782,805,828,851,873`). Sync and aio share the same parsers.
   - The WS path goes through `ws_client.py:160 -> ExecutionReportFrame.from_api`, where `orderReport` is built by the walker. It is covered by the recursion in `_normalize_wire`.
   - Tests:
     - `test_order_accountId_object_is_unwrapped_silently`
     - `test_order_accountId_plain_string_still_decodes`
     - `test_order_report_accountId_is_unwrapped_through_the_walker`
     - `test_order_list_accountId_is_unwrapped_in_every_element`
     - `test_ws_execution_report_frame_unwraps_accountId_silently`
     - `test_sync/async_get_order_status_live_shape`
     - `test_sync_get_active_orders_live_shape`
   - Unknown wrappers (`{"id":"1","x":2}`, `{"foo":1}`, `{}`) are still reported as `type` divergences: `test_order_accountId_unknown_object_shape_is_still_reported`.
   - The caller's payload is never mutated (asserted).
2. **New optional fields.**
   - `Order`/`OrderReport`: `displayQty: int|None`, `iceberg: str|None`, `numericOrderId`, `originatingUsername`, `secondaryTradeID: str|None`.
   - `AccountReport`: `hasError: bool|None`, `lastCalculation: int|None`, `uncoveredMarginA3: float|None`.
   - `DetailedAccountReport`: `availableToOperate: AvailableToOperate`, `currencyBalance: CurrencyBalance`.
   - Currency maps: `detailedCash: dict[str, float]` and `detailedCurrencyBalance: dict[str, CurrencyBalanceDetail]`.
   - Visible in the regenerated `verification/snapshots/matriz-client-surface.txt` and pinned by `test_DetailedAccountReport_declares_the_observed_roster`.
3. **Zero divergences.** `tests/test_live_shapes_0_5_0.py` contains 9 tests, all passing. The sync and aio `get_order_status`/`get_account_report` tests are mocked with pytest-httpx using the `{"status":"OK","order"|"accountData": ...}` envelopes, and they assert `_divergences(caplog) == []` on logger `matriz_client` at DEBUG.
   - The fixtures carry all 9 observed currencies with mixed int/float values.
   - Non-vacuity was checked once with a throwaway test (deleted afterwards): the same request path with an extra key and a bad wrapper produced `[('.bogus','extra'), ('.accountId','type')]`.
4. **Existing field names and types are unchanged.** The new fields were appended at the end of each class. The snapshot diff shows only additions; no existing parameter changed.
5. **Version and changelog.**
   - `0.5.0` is set in `pyproject.toml`, `__version__` and `uv.lock`. The `uv lock` diff is exactly 1 line, and `uv lock --check` passes.
   - README `### v0.5.0` opens with "**Sin cambios incompatibles en tipos declarados.**". It documents option (b) and why (a) was rejected, and adds a behavioral note for callers who were reading the leaked dict. It also covers the `iceberg` text type, the `lastCalculation` unit caveat (raw int, not converted), the Null Object defaults, and the nested-map decoder fix.
   - A `### v0.4.0` stub fills the gap in the history.

## Verification (final run, on HEAD 7663e49)

| Command | Result |
|---------|--------|
| `uv run pytest packages/matriz-client -q` | 646 passed, 0 failed |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 281 files already formatted |
| `uv run mypy` | Success, 75 source files |
| `uv run mypy packages/matriz-client/tests` | Success, 30 source files |
| `tools/check_decode_intactness.py` | Checks A-D pass; `_decode.py` hash matches CANONICAL_DIGEST (`_decode.py` untouched) |
| `tools/check_surface_types.py` | 0 violations |
| `tools/check_uniform_structure.py` | pass |
| `uv run lint-imports` | 5 kept, 0 broken |
| `uv lock --check` | pass |
| CI explicit `verification/` list (18 files from ci.yml) | 181 passed |

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] `_wire_id_wrapped` made an unannotated class attribute instead of `ClassVar[frozenset[str]]`**
- **Found during:** Task 1 GREEN
- **Issue:** A `ClassVar` annotation appears in `typing.get_type_hints`, which broke `test_null_object.py::test_property_aliases_are_invisible_to_get_type_hints` and a sibling test. Those tests compare the hint set to the dataclass fields.
- **Fix:** The attribute is unannotated on `_SafeModel` (`frozenset[str]()`) and on `Order`, so it is neither a field nor a hint. The reason is documented inline.
- **Commit:** da2d97e

**2. [Rule 3 - Blocking] `verification/test_safemodel_diff_mapping_recursion.py` updated (not in files_modified)**
- **Found during:** Task 2 verification. The file is in the plan's verify command and in the CI list.
- **Issue:** `test_the_differ_descends_one_level_into_detailed_account_reports` asserted that `currencyBalance`/`availableToOperate` are wire-only, which is the old deferred state.
- **Fix:** The fixture now carries the modelled subtrees. The test asserts that those two are no longer wire-only, and that the differ reports what is still dropped one level down: `availableToOperate.credit` and a vendor key inside `detailedCurrencyBalance{}`. The supersession is explained in its docstring.
- **Commit:** 5ab8575

**3. [Rule 1 - Test fixture] `_VENDOR_ACCOUNT_DATA` in test_decode.py now carries `detailedCash`**
- **Issue:** The truncated vendor-sample fixture had `cash` without `detailedCash`. Now that `detailedCash` is a declared map, an absent map inside a present object is a `missing` divergence, fatal under strict mode. This is the same contract as for top-level maps. The strict-mode extras test failed for that reason, not because of a regression.
- **Fix:** Added `detailedCash` from the vendor sample (`Primary-API.md:1863-1873`) and documented why. The expected extras were recomputed from the fixture: only `.detailedAccountReports{}.availableToOperate.credit` (model `AvailableToOperate`) remains, and the test asserts it is non-fatal under strict mode.
- **Commit:** 5ab8575

**4. Pinned-test adjustments (as planned):**
- `test_the_mapping_axis_touches_exactly_one_field_on_account_report` still asserts that the top-level axis visits only `.detailedAccountReports` and never `portfolio`. It now also expects the two nested currency-map paths.
- The guard's non-vacuity assertion for `AvailableToOperateCash`/`CurrencyBalance` was added in Task 2 rather than Task 1, so that the Task 1 commit stayed green before those models existed.

### Notes
- An absent nested map inside a PRESENT nested object reports `missing`, which is consistent with the top-level axis. A null or absent nested OBJECT reports nothing (lock 8 / NOBJ-02, tested).
- The local `.venv` lacked `market_data_client`, so 2 CI-listed verification files failed to collect. Running CI's own `uv sync --all-packages --all-extras --dev --frozen` fixed that. This only changed the venv, not repo files.
- STATE.md and ROADMAP.md were not touched, per the quick-task constraints. The orchestrator handles the docs commit.

## Known Stubs

None.

## Threat Flags

None. No new network, auth or file-access surface. T-lg1-01, 02 and 03 are mitigated as planned:
- 01: the wrapper must be exactly `{"id"}`, and normalization is copy-on-write.
- 02: recursion is hint-driven and the `{}` path marker is kept.
- 03: fixtures use fake identifiers only, and `.env` was never read.

## Self-Check: PASSED

- FOUND: packages/matriz-client/tests/test_live_shapes_0_5_0.py
- FOUND commits: fc9cf38, da2d97e, 5ab8575, 7663e49
