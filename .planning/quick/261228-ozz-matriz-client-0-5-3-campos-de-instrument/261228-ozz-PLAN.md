---
phase: quick-261228-ozz
plan: 01
type: execute
wave: 1
depends_on: []
files_modified:
  - packages/matriz-client/src/matriz_client/models.py
  - packages/matriz-client/src/matriz_client/__init__.py
  - packages/matriz-client/tests/test_live_shapes_0_5_3.py
  - packages/matriz-client/tests/test_models.py
  - packages/matriz-client/tests/test_decode.py
  - packages/matriz-client/tests/test_core.py
  - verification/test_safemodel_diff_mapping_recursion.py
  - verification/snapshots/matriz-client-surface.txt
  - main_matriz.py
  - verification/test_main_matriz_0_5_3.py
  - .github/workflows/ci.yml
  - packages/matriz-client/pyproject.toml
  - uv.lock
  - packages/matriz-client/README.md
  - CLAUDE.md
  - .planning/codebase/STACK.md
  - .planning/codebase/ARCHITECTURE.md
autonomous: true
requirements: [OZZ-1, OZZ-2, OZZ-3, OZZ-3b, OZZ-4, OZZ-5, OZZ-REL]

must_haves:
  truths:
    - "InstrumentDetail decodes the 7 live fields (securityId, securityIdSource, settlType, strike, underlying, securityType, symbol) under strict_decode with zero decode divergences, sync and aio"
    - "Position decodes instrument (nested PositionInstrument, settlType int) and the 4 original* fields with zero divergences; an absent instrument is the empty falsy PositionInstrument, never None"
    - "DetailedPosition.report[type][symbol] decodes instrumentMarketValue and detailedPositions (list[DetailedPositionItem], 25 fields) with zero divergences, sync and aio"
    - "DetailedPosition.lastCalculation is int | None: an int epoch-ms decodes silently (on 0.5.2 it was a WARNING type divergence and MatrizDecodeError under strict)"
    - "main_matriz.py schema comparison tolerates int<->float, null, empty list/dict and dynamic-key maps, still reports real drift, and never overwrites a baseline (D-25)"
    - "The three async Risk API probes run against aio (spaced by _arisk_pause), are SKIPPED without PRIMARY_ACCOUNT, and are paired by the parity reporter"
    - "matriz-client is 0.5.3 everywhere (pyproject, __version__, uv.lock) with a v0.5.3 changelog marking the lastCalculation type correction as incompatible"
  artifacts:
    - path: "packages/matriz-client/src/matriz_client/models.py"
      provides: "PositionInstrument, DetailedPositionItem, widened InstrumentDetail/Position/InstrumentPositionReport, DetailedPosition.lastCalculation int"
      contains: "class DetailedPositionItem"
    - path: "packages/matriz-client/tests/test_live_shapes_0_5_3.py"
      provides: "strict-decode tests of the live shapes, model + sync + Client + aio + AsyncClient"
    - path: "main_matriz.py"
      provides: "_schema_compatible, _open_key_paths, _SCHEMA_MODELS, module-level _PARIDAD_EXCLUDED, real async Risk probes"
      contains: "def _schema_compatible"
    - path: "verification/test_main_matriz_0_5_3.py"
      provides: "offline tests for snapshot tolerance and async Risk probes"
    - path: "packages/matriz-client/README.md"
      provides: "### v0.5.3 changelog"
      contains: "### v0.5.3"
  key_links:
    - from: "models.InstrumentPositionReport.detailedPositions"
      to: "models.DetailedPositionItem"
      via: "list[DetailedPositionItem] decoded by _decode.walk_field inside the mapping axis"
      pattern: "detailedPositions: list\\[DetailedPositionItem\\]"
    - from: "main_matriz._write_or_check_schema"
      to: "main_matriz._schema_compatible"
      via: "replaces the strict equality check; D-25 branch unchanged"
      pattern: "_schema_compatible\\("
    - from: "main_matriz.probe_get_positions_async"
      to: "aclient.get_positions"
      via: "_arisk_pause then _ainvoke with skip_on_auth_failure=False"
      pattern: "aclient\\.get_positions"
---

<objective>
Release matriz-client 0.5.3 from 0.5.2, per `261228-ozz-REQUEST.md` (the source of truth; requirement IDs below map 1:1 to its sections):

- OZZ-1: declare the 7 undeclared `InstrumentDetail` fields.
- OZZ-2: declare the 5 undeclared `Position` fields, including a new nested model for `instrument`.
- OZZ-3: model the per-instrument detail of `DetailedPosition` (`instrumentMarketValue`, plus the `detailedPositions` list with a new item model).
- OZZ-3b: correct `DetailedPosition.lastCalculation` from `str | None` to `int | None`. This was measured offline during planning: an int value currently gives a WARNING `type` divergence (`.lastCalculation`, declared `str`, observed `int`) and `MatrizDecodeError` under `strict_decode`. The vendor doc shows it only as a number (`Primary-API.md:1791`, `:1893`), so no dual form is accepted.
- OZZ-4: in `main_matriz.py`, make the schema-snapshot comparison tolerant (int/float, null/empty, dynamic-key maps) without breaking D-25, and enable the three async Risk API probes.
- OZZ-5: documentation (`lastCalculation` is epoch ms; fix the stale matriz statements in the root `CLAUDE.md`).
- OZZ-REL: version 0.5.3, lock, surface snapshot, README changelog.

Explicitly OUT of scope (do not touch): the `currencyBalance: {}` decode case, any order entry or cancel, and `detailedDailyDiff`. `detailedDailyDiff` appears only in the vendor sample and in none of the 73 live elements, so it stays unmodelled and is reported as a non-fatal `extra` if it ever arrives.

Purpose: zero decode divergences against bbsa for instruments and Risk positions, and a snapshot harness that does not re-raise drift for int/float or dynamic-key noise.
Output: the updated package, driver and tests, plus release metadata. Do not commit anything; the orchestrator commits. No live API calls, and never read or print `.env`.
</objective>

<execution_context>
@$HOME/.claude/get-shit-done/workflows/execute-plan.md
@$HOME/.claude/get-shit-done/templates/summary.md
</execution_context>

<context>
@.planning/quick/261228-ozz-matriz-client-0-5-3-campos-de-instrument/261228-ozz-REQUEST.md
@.planning/quick/261228-nx0-matriz-client-0-5-2-order-origclordid-pe/261228-nx0-SUMMARY.md
@./CLAUDE.md
@packages/matriz-client/src/matriz_client/models.py
@packages/matriz-client/tests/test_live_shapes_0_5_0.py
@packages/matriz-client/tests/test_order_orig_cl_ord_id.py
@verification/test_main_matriz_live_checks_0_5_2.py

Facts the planner measured (do not re-derive):
- The mapping axis (`_mapping_value` / `_apply_mapping_policy`, models.py:210-525) already routes `report[type][symbol]` values through `_decode.walk_field` with the outer sink. A `list[Model]` field on `InstrumentPositionReport` is therefore decoded by the walker's own list branch, with path `.report{}{}.detailedPositions[]...`. No change to `_decode.py` or to the mapping helpers is needed, and `_decode.py` MUST stay byte-identical (`tools/check_decode_intactness.py`).
- `int` on a `float | None` field widens silently. `float` on an `int | None` field is a `type` divergence. So all sizes, prices and amounts are declared `float | None`, and only `settlType`/`settlementDate` (in Position/DetailedPositionItem) are declared `int`.
- Absent optional scalars and absent nested models decode silently (same as `Order.instrumentId` in nx0 example 2).
- `verification/schema.py::schema_of` is SHARED: `main_iol`, `main_higyrus`, `main_market_data`, `main_ambito_financiero` and `verification/safemodel_diff.py` all use it. The snapshot tolerance is therefore implemented driver-locally in `main_matriz.py`. `schema_of` and every other driver stay untouched, so other packages' drivers and tests are unaffected by construction.
- `verification/test_drift_dedupe_falsification.py` checks main_matriz only by AST. It requires exactly ONE `append_finding` titled "Schema drift en ..." with an `if drift_key in _seen_drift_keys:` guard ABOVE the `_next_fid()` above it, and a no-op `return ("PASS", ...)`. `verification/test_main_matriz_schema_snapshot_alignment.py` spies `_write_or_check_schema` with its exact 5-positional-arg signature. Both shapes must be preserved.
- No test pins the three async Risk stubs or their SKIPPED text. `_PARIDAD_EXCLUDED` is currently a local inside `main()` (main_matriz.py ~3624).
- Findings convention (`verification/findings.py`, Phase 39-07 ledger history): the ledger is append-only, and a status above OPEN (CONFIRMED/FIXED/EXPECTED/NO-FIX) is a human/operator promotion with a "Disposición" bullet. The executor must NOT edit `.planning/verification/matriz-client-findings.md`.
- Root `CLAUDE.md` sections between `<!-- GSD:stack-start source:codebase/STACK.md -->` and `<!-- GSD:architecture-start source:ARCHITECTURE.md -->` are generated by `gsd-tools generate-claude-md` from `.planning/codebase/STACK.md` and `.planning/codebase/ARCHITECTURE.md`. A regeneration would bring the stale text back, so the same statements are corrected in those two source files too.
</context>

<tasks>

<task type="auto" tdd="true">
  <name>Task 1: Models for OZZ-1/2/3/3b + strict-decode tests (sync and aio) + surface snapshot</name>
  <files>packages/matriz-client/src/matriz_client/models.py, packages/matriz-client/src/matriz_client/__init__.py, packages/matriz-client/tests/test_live_shapes_0_5_3.py, packages/matriz-client/tests/test_models.py, packages/matriz-client/tests/test_decode.py, packages/matriz-client/tests/test_core.py, verification/test_safemodel_diff_mapping_recursion.py, verification/snapshots/matriz-client-surface.txt</files>
  <behavior>
    - InstrumentDetail synthetic payload (existing fields + securityId/securityIdSource/settlType as str, strike float, underlying str, securityType null, symbol null) under strict: no raise, zero `decode divergence` records, settlType is str, strike is float; a second variant with all 7 null also has zero divergences; the 7 names are the LAST 7 fields in REQUEST order.
    - Position payload of the REQUEST shape (instrument {settlType: int, symbolReference: str}, originalBuySize int in one item and float in another, originalSellSize int) under strict: zero divergences; `pos.instrument` is a PositionInstrument with settlType int; a Position without `instrument` has a falsy PositionInstrument (not None) and zero divergences; the 5 new names are the last 5 fields.
    - DetailedPosition payload with `report` keys BOND/CEDEAR/NEGOTIABLE_OBLIGATION/STOCK, each entry with instrumentCurrentSize/FilledSize/InitialSize (mixed int/float), instrumentMarketValue float and a one-element detailedPositions list carrying all 25 fields (int/float mixes as in the REQUEST, sellInitialPrice int), `lastCalculation` 1798486676113 and NO totalDailyDiffPlain: strict, zero divergences; leaf.detailedPositions[0] is DetailedPositionItem with settlType/settlementDate int and sizes float; lastCalculation is int and unconverted.
    - `DetailedPosition.from_api({"lastCalculation": "1798486676113"})` gives exactly one `type` divergence on `.lastCalculation` in observable mode and MatrizDecodeError under strict (pins the corrected declaration).
    - The same instruments/positions/detailed-position payloads over HTTP (pytest-httpx, base https://api.test, synthetic account TEST-ACC-1) on the sync module, Client, matriz_client.aio and AsyncClient, all with strict decode: zero divergences.
  </behavior>
  <action>
    Models (models.py). Append fields only at the END of each existing model. Never reorder or remove existing fields. Every new class is `@dataclass(frozen=True)` subclassing `_SafeModel`.
    (a) OZZ-1, `InstrumentDetail`: append, in this order, `securityId: str | None = None`, `securityIdSource: str | None = None`, `settlType: str | None = None`, `strike: float | None = None`, `underlying: str | None = None`, `securityType: str | None = None`, `symbol: str | None = None`. Add a comment block in the 0.5.0/0.5.2 style ("0.5.3 (quick 261228-ozz): observed live on bbsa in all 13,665 instruments ..."). State that `settlType` is TEXT here (in `Position` it is an int, and each is declared as it arrives). State that `securityType` and `symbol` were ALWAYS null live, so their `str` type is ASSUMED from the name. Put the same note in the class docstring.
    (b) OZZ-2: create `PositionInstrument` just above `Position`, with `symbolReference: str | None = None` and `settlType: int | None = None`, and a docstring giving its live provenance and the int-vs-text note. Append to `Position`: `instrument: PositionInstrument = field(default_factory=PositionInstrument.empty)` (a Null Object; the surface gate forbids `Model | None`), then `originalBuyPrice`, `originalSellPrice`, `originalBuySize`, `originalSellSize`, each `float | None = None`.
    (c) OZZ-3: create `DetailedPositionItem` just above `InstrumentPositionReport`, with the 25 fields in REQUEST order: `symbolReference: str | None`, `settlType: int | None`, `settlementDate: int | None` (epoch ms as observed, not converted), `contractType: str | None`, `currency: str | None`, `tradingSymbol: str | None`, and every other field (`priceConversionFactor`, `contractSize`, `marketPrice`, `exchangeRate`, `contractMultiplier`, the 15 `*InitialSize/*InitialPrice/*FilledSize/*FilledPrice/*CurrentSize` names, `marketValue`) as `float | None`, all defaulting to `None`. Keep the wire order of the REQUEST block. `currency` is plain `str`: live values such as "USD G" are not guaranteed to fit the `Currency` Literal, so do not use it. Its docstring records that `detailedDailyDiff` (vendor doc :1733-1742) was NOT observed in any of the 73 live elements and stays unmodelled; if it arrives it is a non-fatal `extra`. Append to `InstrumentPositionReport`: `instrumentMarketValue: float | None = None`, then `detailedPositions: list[DetailedPositionItem] = field(default_factory=list)`. Rewrite that class's docstring provenance: it is now LIVE-MEASURED (bbsa, 2026-12-28, an account with 73 positions, quick 261228-ozz) and no longer "vendor-documented, UNMEASURED". `detailedPositions` was the D-07-deferred subtree and is now modelled from that measurement. Keep the paragraphs on the closed roster, the int->float widening, and "no field is a mapping" (a list is not a mapping), trimming text that now contradicts the code.
    (d) OZZ-3b, `DetailedPosition`: change `lastCalculation: str | None` to `lastCalculation: int | None = None`. Comment that it is epoch MILLISECONDS (live `1798486676113` is about 2026-12-28; vendor `:1791` is a number), that the raw value is not converted, and that 0.5.2 declared `str` and produced a `type` divergence (fatal under strict). Expand the class docstring with the same epoch-ms note. Also update the `AccountReport.lastCalculation` comment: epoch ms is now CONFIRMED by live observation (not just inferred) and the value is still not converted (OZZ-5).
    (e) Add `PositionInstrument` and `DetailedPositionItem` to models `__all__` and to the `matriz_client/__init__.py` import block and `__all__`, alphabetically. Do NOT change `__version__` here (Task 3).
    Tests. Create `packages/matriz-client/tests/test_live_shapes_0_5_3.py` following the conventions of `test_order_orig_cl_ord_id.py` / `test_live_shapes_0_5_0.py`: module docstring, `_MESSAGE = "decode divergence"`, a `strict` fixture over `_decode.STRICT_DECODE`, `caplog` at DEBUG on the `matriz_client` logger, and HTTP mocks with the same client construction those files use. All values must be SYNTHETIC: no real account, symbol list or amounts from the live run. Envelope keys: `instruments` (details), `instrument` (detail), `positions`, `detailedPosition`. Risk URLs: `/rest/risk/position/getPositions/TEST-ACC-1` and `/rest/risk/detailedPosition/TEST-ACC-1`. Confirm each in `_core.py` before mocking.
    Update the tests that pin the old state (run the suite first to list them):
    - test_models.py: replace `test_InstrumentPositionReport_declares_only_the_vendor_documented_scalars` with a test of the measured roster. The names are the 3 old ones plus `instrumentMarketValue` and `detailedPositions`. The 4 scalars are `float | None`, `detailedPositions` is `list[DetailedPositionItem]`, and no field is a mapping.
    - test_decode.py: invert `test_report_deferred_detailedPositions_is_one_non_fatal_extra`. `detailedPositions` now decodes to `DetailedPositionItem` instances, and the vendor-only `detailedDailyDiff` inside the element is now the single non-fatal `extra`. Assert the path and model the code actually emits; measure them first (expected `.report{}{}.detailedPositions[].detailedDailyDiff` / `DetailedPositionItem`). In `test_an_n_key_mapping_emits_o1_records_not_on`, replace the `"detailedPositions": []` key with an undeclared synthetic key (e.g. `"vendorNew": 1`) so `counts[0] == 2` still means two distinct facts. Update the `_VENDOR_DETAILED_POSITION` comment about the omitted `lastCalculation`: it can now be included (int), so include it and keep the strict assertions green. Update the provenance comments near these tests to match.
    - test_core.py (~line 426-430): drop the `# type: ignore[comparison-overlap]`, which would now be an unused-ignore error under mypy strict. Assert `isinstance(result.lastCalculation, int)` and rewrite the comment (it was `str`, it is `int` since 0.5.3).
    - verification/test_safemodel_diff_mapping_recursion.py: `detailedPositions` is no longer wire-only. Give the fixture leaf one element carrying a vendor-only `detailedDailyDiff` plus `instrumentMarketValue`. Assert that `(".report{}{}", "detailedPositions")` and `(".report{}{}", "instrumentMarketValue")` are NOT in the wire-only set, and that `(".report{}{}.detailedPositions[0]", "detailedDailyDiff")` IS. Update the module comments that call the subtree deferred.
    Surface snapshot: run `uv run python verification/regen_snapshots.py`. Confirm with `git status` and `git diff` that the ONLY snapshot change is `verification/snapshots/matriz-client-surface.txt`, limited to the InstrumentDetail, Position, InstrumentPositionReport and DetailedPosition lines plus the two new class lines.
  </action>
  <verify>
    <automated>uv run pytest packages/matriz-client -q &amp;&amp; uv run ruff check . &amp;&amp; uv run ruff format --check . &amp;&amp; uv run lint-imports &amp;&amp; uv run mypy &amp;&amp; uv run mypy packages/matriz-client/tests &amp;&amp; uv run python tools/check_decode_intactness.py &amp;&amp; uv run python tools/check_uniform_structure.py &amp;&amp; uv run python tools/check_surface_types.py &amp;&amp; git diff --quiet origin/main -- packages/matriz-client/src/matriz_client/_decode.py &amp;&amp; ! grep -rnE --include='*.py' 'logging\.basicConfig\s*\(|logging\.root\.\w' packages/*/src/ &amp;&amp; uv run pytest -q verification/test_main_market_data_deep_chain.py verification/test_safemodel_diff_null_object_links.py verification/test_main_matriz_risk_envelope_keys.py verification/test_safemodel_diff_mapping_recursion.py verification/test_main_verify_classification.py verification/test_main_matriz_skip_line_shape.py verification/test_main_higyrus_skip_line_shape.py verification/test_run_evidence.py verification/test_main_iol_deep_chain.py verification/test_main_higyrus_deep_chain.py verification/test_main_matriz_deep_chain.py verification/test_cycle_closure_phase33.py verification/test_literal_census_venue_gate.py verification/test_public_surface.py verification/test_finding_count_consistency.py verification/test_findings_dedupe_by_title.py verification/test_drift_dedupe_falsification.py verification/test_probe_context_coverage.py verification/test_main_matriz_live_checks_0_5_2.py</automated>
  </verify>
  <done>Every case in `<behavior>` passes in test_live_shapes_0_5_3.py, on the model, sync module, Client, aio and AsyncClient. The old-state tests are updated, not deleted, and are green. `_decode.py` is unchanged. Only the matriz snapshot changed. All gates above pass.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 2: main_matriz.py — tolerant schema comparison (D-25 intact) and real async Risk probes (OZZ-4)</name>
  <files>main_matriz.py, verification/test_main_matriz_0_5_3.py, .github/workflows/ci.yml</files>
  <behavior>
    - `_schema_compatible`: equal schemas are compatible. "int" vs "float" is compatible. "NoneType" vs anything is compatible. `[]` vs a list is compatible, and two non-empty lists compare their single samples. `{}` vs a dict is compatible. A non-open dict with a different key set is NOT compatible. "str" vs "int", "bool" vs "int", and dict vs list are NOT compatible.
    - Open-key maps: at an open path, key names are never compared, and every actual value must be compatible with every expected value. A currency map gaining "EUR", or `report` gaining "BOND", is compatible. A `report` leaf gaining a new field (e.g. "vendorNew") is NOT compatible.
    - `_open_key_paths`: get_detailed_positions gives {".report", ".report{}"}; get_account_report gives {".detailedAccountReports", ".detailedAccountReports{}.availableToOperate.cash.detailedCash", ".detailedAccountReports{}.currencyBalance.detailedCurrencyBalance"}; get_instrument_detail gives {".tickPriceRanges"}; get_instruments_details gives {"[].tickPriceRanges"}; get_segments gives an empty set. The keys of `_SCHEMA_MODELS` equal the keys of `_SCHEMA_FILES`.
    - `_write_or_check_schema` in a tmp `_SCHEMA_DIR`: with a compatible-but-not-equal baseline it returns PASS with a detail that does not start with "escrito", emits no finding, and leaves the baseline file bytes unchanged. With real drift it returns FINDING plus exactly one "Schema drift en ..." finding, and the baseline bytes are unchanged (D-25). With a missing file it writes the file and returns "escrito ...".
    - Async Risk probes: with PRIMARY_ACCOUNT set and mocked bbsa-shaped Risk responses, get_positions_async gives PASS "{n} positions", get_detailed_positions_async gives PASS "account received", and get_account_report_async gives PASS "accountName received". Each awaits `_arisk_pause` before its call (via an injected `_RISK_ASLEEP` or a monkeypatched `_arisk_pause` recorder). Without PRIMARY_ACCOUNT each gives SKIPPED "no PRIMARY_ACCOUNT env var" and makes no HTTP call. With `_auth_failed=True` they still run (HTTP Basic, WR-04). An upstream status=ERROR gives an ERROR-MAP FINDING whose text does not leak the account. No detail or finding text contains the account, amounts or symbols.
    - `_PARIDAD_EXCLUDED` is a module-level frozenset equal to {"field_type_map", "schema_snapshot"}, and `_async_main` still calls the three Risk probes.
  </behavior>
  <action>
    Snapshot tolerance (per OZZ-4 (i)/(ii)), all inside main_matriz.py. Do not touch `verification/schema.py` or any other driver: the tolerance is matriz-scoped by construction.
    (1) Add `_SCHEMA_MODELS: dict[str, tuple[type, bool]]`, mapping each `_SCHEMA_FILES` key to (SafeModel class, payload-is-list), taken from the client return types:
    - Segment (list) for get_segments;
    - Instrument (list) for get_all_instruments, get_instruments_by_cfi_ESXXXX and get_instruments_by_segment;
    - InstrumentDetail (list) for get_instruments_details; InstrumentDetail (dict) for get_instrument_detail;
    - MarketDataSnapshot (dict) for get_market_data;
    - Trade (list) for get_trades;
    - Order (list) for get_active_orders, get_filled_orders, get_all_orders and get_order_history; Order (dict) for get_order_status and get_order_by_exec_id;
    - Position (list) for get_positions;
    - DetailedPosition (dict) for get_detailed_positions;
    - AccountReport (dict) for get_account_report.
    Verify each against `_core.py` parse functions, and import any class not already imported.
    (2) Add `_open_key_paths(func_name) -> frozenset[str]`, cached. It derives the dynamic-key map paths from the model's type hints with `typing.get_type_hints`, using the same vocabulary as `verification/safemodel_diff.py` (a hint whose origin subclasses `collections.abc.Mapping` is a map; `Optional` is stripped first). Path grammar matches the schema shape: root "" (or "[]" when the payload is a list), ".field" for a dict key, "[]" for a list element, "{}" for an open-map value. Recurse into nested models, list[Model] and mapping values (models are acyclic). Deriving from the models means a future mapping field is covered automatically, and the paths always agree with what the client already treats as open-keyed.
    (3) Add a pure function `_schema_compatible(expected, actual, open_paths, path="") -> bool` implementing exactly the rules in `<behavior>`. Do NOT tolerate key-set differences on non-open dicts: a new or removed field is real drift. Write a docstring explaining (i) and (ii), and also a residual this function does not cover: `schema_of` samples only the FIRST list element, so an optional key of list items (e.g. `origClOrdId` or `secondaryTradeID` on orders) can still flip a key set between runs. That is left visible on purpose, because tolerating it would hide genuinely new fields.
    (4) In `_write_or_check_schema`, replace only the line `if committed.get("schema") == actual_schema:`. Keep the equal case returning `"{name} sin drift"`. Add a compatible-but-not-equal case returning `("PASS", f"{file_path.name} sin drift (tolerancia matriz: int/float, null/vacío, claves dinámicas)")`. Leave the signature, the dedupe guard, `_next_fid()`, the single `append_finding` and its title, the no-op tuple return and the no-overwrite behavior exactly as they are. Extend the docstring with the baseline-renewal mechanism: D-25 never overwrites; to renew a stale baseline the operator deletes `.planning/verification/schemas/matriz-client/<slug>.<venue>.json` before a live run, the write-once branch re-captures it ("escrito ..."), and the new file is committed. Note that an empty (`[]`/`{}`) or null baseline is tolerated against anything, so a degenerate baseline blinds drift detection until it is renewed.
    Async Risk probes (OZZ-4, second bullet):
    (5) Give `_ainvoke` two keyword-only params whose defaults keep today's behavior for every existing caller: `skip_on_auth_failure: bool = True` and `pass_detail: Callable[[Any], str] | None = None`. The first gates the `_auth_failed` SKIPPED early return; the second, when given, produces the PASS detail.
    (6) Replace the bodies of `probe_get_positions_async`, `probe_get_detailed_positions_async` and `probe_get_account_report_async`, keeping their existing `@probe_context` decorators. If `_PRIMARY_ACCOUNT is None`, return SKIPPED "no PRIMARY_ACCOUNT env var" (same text as sync). Otherwise `await _arisk_pause()`, then `_ainvoke(aclient, "<name>_async", lambda: aclient.get_positions(account) / get_detailed_positions / get_account_report, skip_on_auth_failure=False, pass_detail=...)`. The PASS details mirror sync exactly: `f"{len(p)} positions"`, "account received", "accountName received". Never put the account, names or amounts in details. `_ainvoke`'s ERROR-MAP findings put `str(exc)` in `actual`; for these three probes, redact the account with `_redact_account` on that text (the same rule nx0 applied to the pesos probes), either via a small wrapper or a `redact` flag on `_ainvoke` that defaults to off.
    (7) Remove the obsolete "out-of-scope for Phase 10 ... (D-09; Phase 11 CR-08)" comment blocks near the stubs and in the async section header (~2404-2407 and ~2862-2867). Update the `_async_main` docstring: 24 results, all real async invocations, Risk ones spaced by `_arisk_pause`, read-only. Hoist `_PARIDAD_EXCLUDED` to a module-level `frozenset[str]` = {"field_type_map", "schema_snapshot"} with a comment that the Risk probes are paired since 0.5.3 (probes_paired grows by 3), and use it in `main()`. Update the module docstring line that counts or describes async probes if it mentions the Risk stubs.
    Tests: create `verification/test_main_matriz_0_5_3.py`, offline only, reusing the fixture style of `test_main_matriz_live_checks_0_5_2.py` (`findings` recorder fixture, `Client`/`AsyncClient` against https://api.test, `_RISK_MIN_INTERVAL_S=0.0`, synthetic `TEST-ACC-1`). For `_write_or_check_schema` tests, monkeypatch `main_matriz._SCHEMA_DIR` to tmp_path and reset `_seen_drift_keys` to an empty set. Use the base_url `https://api.bbsa.matrizoms.com.ar` string only as a venue key; never call it (pytest-httpx fails any unmocked request). Add `verification/test_main_matriz_0_5_3.py` to the explicit list of the "driver locks" step in `.github/workflows/ci.yml`. Never run `pytest verification/` as a whole directory.
  </action>
  <verify>
    <automated>uv run pytest -q verification/test_main_matriz_0_5_3.py &amp;&amp; uv run pytest packages/matriz-client -q &amp;&amp; uv run ruff check . &amp;&amp; uv run ruff format --check . &amp;&amp; uv run lint-imports &amp;&amp; uv run mypy &amp;&amp; uv run mypy packages/matriz-client/tests &amp;&amp; uv run python tools/check_decode_intactness.py &amp;&amp; uv run python tools/check_uniform_structure.py &amp;&amp; uv run python tools/check_surface_types.py &amp;&amp; uv run pytest -q verification/test_main_market_data_deep_chain.py verification/test_safemodel_diff_null_object_links.py verification/test_main_matriz_risk_envelope_keys.py verification/test_safemodel_diff_mapping_recursion.py verification/test_main_verify_classification.py verification/test_main_matriz_skip_line_shape.py verification/test_main_higyrus_skip_line_shape.py verification/test_run_evidence.py verification/test_main_iol_deep_chain.py verification/test_main_higyrus_deep_chain.py verification/test_main_matriz_deep_chain.py verification/test_cycle_closure_phase33.py verification/test_literal_census_venue_gate.py verification/test_public_surface.py verification/test_finding_count_consistency.py verification/test_findings_dedupe_by_title.py verification/test_drift_dedupe_falsification.py verification/test_probe_context_coverage.py verification/test_main_matriz_live_checks_0_5_2.py verification/test_main_matriz_0_5_3.py &amp;&amp; uv run pytest -q verification/test_main_matriz_schema_snapshot_alignment.py verification/test_main_matriz_uses_single_client_instance.py verification/test_main_matriz_first_dict.py verification/test_main_drivers_bare_except.py verification/test_main_matriz_login_fail_uniformity.py verification/test_matriz_sweep_snapshot.py</automated>
  </verify>
  <done>Every `<behavior>` case passes. Existing driver locks stay green: dedupe AST (1 matriz drift site, tuple-PASS no-op), snapshot-alignment spy signature, single-client AST, probe_context coverage, no bare except. `schema_of` and the other drivers are unchanged (`git diff --quiet -- verification/schema.py main_iol.py main_higyrus.py main_market_data.py main_ambito_financiero.py`). ci.yml lists the new test file. No live call was made.</done>
</task>

<task type="auto">
  <name>Task 3: Release 0.5.3 + docs (OZZ-REL, OZZ-5, changelog wording for OZZ-3b)</name>
  <files>packages/matriz-client/pyproject.toml, packages/matriz-client/src/matriz_client/__init__.py, uv.lock, packages/matriz-client/README.md, CLAUDE.md, .planning/codebase/STACK.md, .planning/codebase/ARCHITECTURE.md</files>
  <action>
    Version, mirroring commit 9dced59: set `version = "0.5.3"` in packages/matriz-client/pyproject.toml and `__version__ = "0.5.3"` in `__init__.py`. Run `uv lock`; the uv.lock diff must be the single matriz-client version line, and `uv lock --check` must pass. Build to the scratchpad only with `uv build --package matriz-client --out-dir /private/tmp/claude-501/s/158733431147/scratchpad/dist-ozz` and confirm the wheel is named `matriz_client-0.5.3-py3-none-any.whl` (do not commit build output).
    README (packages/matriz-client/README.md):
    - In "Modelos tipados", add a short paragraph: `AccountReport.lastCalculation` and `DetailedPosition.lastCalculation` are `int` epoch MILLISECONDS (confirmed live 2026-12-28), returned raw and never converted, with a one-line conversion hint (`datetime.fromtimestamp(x / 1000, tz=UTC)`) as prose.
    - Add `PositionInstrument`, `DetailedPositionItem` and the missing `InstrumentPositionReport` to the "Modelos públicos" list.
    - Insert `### v0.5.3` above `### v0.5.2`. Its first block is bold: **Un cambio incompatible: corrección de tipo declarado de `DetailedPosition.lastCalculation`** (`str | None` -> `int | None`). The API sends it as an int (13-digit epoch ms, live and in `Primary-API.md:1791`). With 0.5.2 each `get_detailed_positions` that carried it logged a `decode divergence` (`type`, `.lastCalculation`, declared `str`, observed `int`) and raised `MatrizDecodeError` under `strict_decode`. In observable mode the value already arrived as an `int` at runtime, so the only thing that breaks is code relying on the `str` annotation (mypy, string operations). Same class of fix as `Order.accountId` in 0.5.0. The vendor doc never shows it as a string, so no string form is accepted.
    - Then list the new optional fields and models, with no other incompatible changes:
      - the 7 `InstrumentDetail` fields, flagging `securityType` and `symbol` as always null live, so their `str` type is assumed from the name;
      - `settlType` is text in `InstrumentDetail` and int in `Position.instrument` / `DetailedPositionItem`;
      - `Position.instrument` (new `PositionInstrument`, an empty falsy model when absent, never `None`) and the 4 `original*` fields;
      - `InstrumentPositionReport.instrumentMarketValue` and `.detailedPositions` (new `DetailedPositionItem`, 25 fields; `settlementDate` is epoch ms, not converted); `detailedDailyDiff` from the vendor sample is not modelled because it was not observed live.
    - Close with a "Repo (no forma parte del wheel)" line: `main_matriz.py` compares snapshots tolerating int/float, null/empty and dynamic-key maps without overwriting baselines (D-25), and runs the async Risk API probes.
    - Write in Spanish, matching the existing entries. Do not mention the `currencyBalance: {}` case.
    CLAUDE.md (OZZ-5), changing ONLY these stale matriz statements and nothing else:
    - stack list `matriz-client` v0.1.1 becomes v0.5.3, with the description noting HTTP REST sync+async + WebSocket;
    - the `<pkg>.aio` component-table row adds matriz to the list of async counterparts;
    - "(present in ambito, higyrus, iol, wallets; absent in matriz)" is corrected to say `aio.py` is also present in matriz (`matriz_client.aio` module functions and `AsyncClient`);
    - the "No async support in matriz" bullet becomes an "Async in matriz" bullet: `matriz_client.aio` / `AsyncClient` mirror the sync REST surface including the Risk API, and WebSocket streaming stays in `ws_client.py` (daemon thread).
    Apply the same four corrections, verbatim, to `.planning/codebase/STACK.md` (line ~76) and `.planning/codebase/ARCHITECTURE.md` (lines ~50, ~85, ~197). These are the sources `gsd-tools generate-claude-md` renders into the `GSD:stack`/`GSD:architecture` marker sections, so a regeneration will not bring the stale text back. Leave the GSD markers and every other line untouched.
  </action>
  <verify>
    <automated>uv lock --check &amp;&amp; grep -q '^version = "0.5.3"' packages/matriz-client/pyproject.toml &amp;&amp; grep -q '__version__ = "0.5.3"' packages/matriz-client/src/matriz_client/__init__.py &amp;&amp; grep -q '### v0.5.3' packages/matriz-client/README.md &amp;&amp; ! grep -nE 'absent in matriz|No async support in matriz|`matriz-client` v0\.1\.1' CLAUDE.md .planning/codebase/STACK.md .planning/codebase/ARCHITECTURE.md &amp;&amp; uv run pytest packages/matriz-client -q &amp;&amp; uv run ruff check . &amp;&amp; uv run ruff format --check . &amp;&amp; uv run lint-imports &amp;&amp; uv run mypy &amp;&amp; uv run mypy packages/matriz-client/tests &amp;&amp; uv run python tools/check_decode_intactness.py &amp;&amp; uv run python tools/check_uniform_structure.py &amp;&amp; uv run python tools/check_surface_types.py &amp;&amp; uv run pytest -q verification/test_main_market_data_deep_chain.py verification/test_safemodel_diff_null_object_links.py verification/test_main_matriz_risk_envelope_keys.py verification/test_safemodel_diff_mapping_recursion.py verification/test_main_verify_classification.py verification/test_main_matriz_skip_line_shape.py verification/test_main_higyrus_skip_line_shape.py verification/test_run_evidence.py verification/test_main_iol_deep_chain.py verification/test_main_higyrus_deep_chain.py verification/test_main_matriz_deep_chain.py verification/test_cycle_closure_phase33.py verification/test_literal_census_venue_gate.py verification/test_public_surface.py verification/test_finding_count_consistency.py verification/test_findings_dedupe_by_title.py verification/test_drift_dedupe_falsification.py verification/test_probe_context_coverage.py verification/test_main_matriz_live_checks_0_5_2.py verification/test_main_matriz_0_5_3.py &amp;&amp; uv run pre-commit run --all-files</automated>
  </verify>
  <done>0.5.3 is set in pyproject, `__version__` and uv.lock (single-line lock diff). The wheel name is confirmed in the scratchpad. The README v0.5.3 entry marks the lastCalculation correction as the ONLY incompatible change and names both assumed-type fields. CLAUDE.md and its two codebase sources no longer contain the stale matriz statements, and nothing else in them changed. All gates pass, including pre-commit.</done>
</task>

</tasks>

<threat_model>
## Trust Boundaries

| Boundary | Description |
|----------|-------------|
| Primary API -> models | Untrusted wire JSON decoded by `from_api` / the mapping axis |
| driver -> committed artifacts | `main_matriz.py` writes findings/baselines that are committed to git |

## STRIDE Threat Register

| Threat ID | Category | Component | Disposition | Mitigation Plan |
|-----------|----------|-----------|-------------|-----------------|
| T-ozz-01 | Tampering | `_schema_compatible` tolerance | mitigate | Key-set differences on non-open dicts stay drift; open paths derive only from declared mapping fields; a test proves a new leaf field in `report` is still FINDING and that the baseline bytes never change (D-25) |
| T-ozz-02 | Information disclosure | async Risk probe details/findings | mitigate | Details are fixed strings or counts mirroring sync; ERROR-MAP text goes through `_redact_account`; a test asserts no account, amount or symbol leaks |
| T-ozz-03 | Information disclosure | test fixtures | mitigate | Synthetic values only (TEST-ACC-1, fake symbols and amounts); `.env` is never read or printed |
| T-ozz-04 | Denial of service | Risk API 429 | mitigate | Every async Risk call awaits `_arisk_pause` (1.5 s spacing), proven by test |
| T-ozz-05 | Tampering | `_decode.py` cross-package hash | mitigate | Not modified; `check_decode_intactness.py` + `git diff --quiet` gate |
</threat_model>

<verification>
- Source audit, every REQUEST item covered:
  - §1 -> Task 1(a); §2 -> Task 1(b); §3 -> Task 1(c); §3b -> Task 1(d) and the Task 3 changelog.
  - §4 tolerance -> Task 2 (1)-(4); §4 async Risk probes -> Task 2 (5)-(7).
  - §5 epoch-ms docs -> Task 1(d) and the Task 3 README; §5 CLAUDE.md -> Task 3.
  - Entrega -> Task 3 (version/lock/changelog) and Task 1 (snapshot, sync+aio strict tests, Null Object `Position.instrument`).
- Exclusions honored: the `currencyBalance: {}` decode is untouched; no order entry/cancel and no `ws_*` calls; `detailedDailyDiff` is not modelled.
- After execution, the orchestrator's live run (not the executor) does the following:
  1. Delete the stale bbsa baselines so the write-once path re-captures them: get-instruments-details, get-instrument-detail, get-market-data, get-active-orders, get-filled-orders, get-all-orders, get-positions, get-detailed-positions and get-account-report, each as `.bbsa.json` under `.planning/verification/schemas/matriz-client/`. Keep the `.remarkets.json` files.
  2. Run `main_matriz.py` against bbsa with PRIMARY_ACCOUNT, then commit the re-captured baselines.
  3. Expect field_type_map to stop emitting F-67..F-80, schema_snapshot to stop emitting F-81..F-88, and zero decode divergences for the instrument and Risk endpoints.
  4. The F-67..F-88 entries stay OPEN in the append-only ledger until the operator promotes them with a Disposición bullet (F-67..F-80 -> FIXED, citing test_live_shapes_0_5_3.py; F-81..F-88 -> NO-FIX/EXPECTED as stale or empty baselines). The executor does not edit the findings file.
</verification>

<success_criteria>
- `uv run pytest packages/matriz-client` is green, and the new strict-decode tests show zero divergences for all three REQUEST shapes on sync, Client, aio and AsyncClient.
- `DetailedPosition.lastCalculation` is `int | None`, and the README v0.5.3 entry flags it as the only incompatible change.
- The snapshot comparison is tolerant only for int/float, null/empty and model-declared dynamic-key maps; D-25 is unchanged; other drivers and `schema_of` are untouched.
- The three async Risk probes are live-capable, spaced, SKIPPED without an account, and paired.
- Version 0.5.3 is consistent across pyproject, `__version__`, uv.lock, the wheel name and the surface snapshot.
- Every CI gate in `.github/workflows/ci.yml` passes locally, including the explicit verification list (20 files).
</success_criteria>

<output>
Create `.planning/quick/261228-ozz-matriz-client-0-5-3-campos-de-instrument/261228-ozz-SUMMARY.md` when done
</output>
