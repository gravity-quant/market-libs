"""Offline tests for the ``main_matriz.py`` changes of matriz-client 0.5.3 (quick 261228-ozz).

Two driver changes, both offline here:

- **Tolerant schema snapshots.** ``_write_or_check_schema`` now treats a schema
  that is not equal but *compatible* with its baseline as PASS: ``int`` vs
  ``float``, ``null`` / empty list / empty dict against anything, and the
  dynamic-key maps the models declare (``_open_key_paths``). A key added to or
  removed from a normal dict is still drift, and D-25 still holds: a baseline is
  never overwritten.
- **Open-key redaction.** Baselines and drift findings are built from
  ``_redact_open_keys``: every dynamic-key map (symbols held, contract types,
  currencies, terms) collapses to one ``"<key>"`` entry, so no account holding
  reaches disk or the ledger; old un-redacted baselines are redacted on read.
- **Async Risk API probes.** ``get_positions_async``,
  ``get_detailed_positions_async`` and ``get_account_report_async`` call
  ``aio`` for real, spaced by ``_arisk_pause``, SKIPPED without
  ``PRIMARY_ACCOUNT``, and paired by the paridad reporter.

Everything runs against ``https://api.test`` through pytest-httpx: an unmocked
request fails the test, so no live call is possible. The bbsa base URL below is
used only as a venue key for the baseline filename. Synthetic values only.
"""

from __future__ import annotations

import ast
import inspect
import itertools
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import main_matriz
import pytest
from pytest_httpx import HTTPXMock

from matriz_client import AsyncClient

_BASE = "https://api.test"
_BBSA = "https://api.bbsa.matrizoms.com.ar"  # venue key only; never called
_ACCOUNT = "TEST-ACC-1"
_SYMBOL = "TEST - SYM - 24hs"
_AMOUNT = 31.5
_POSITIONS_URL = f"{_BASE}/rest/risk/position/getPositions/{_ACCOUNT}"
_DETAILED_URL = f"{_BASE}/rest/risk/detailedPosition/{_ACCOUNT}"
_REPORT_URL = f"{_BASE}/rest/risk/accountReport/{_ACCOUNT}"


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------


@pytest.fixture
def findings(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Isolate the driver's module state; record ``append_finding`` calls."""
    recorded: list[dict[str, Any]] = []

    def _append(pkg: str, **kwargs: Any) -> None:
        recorded.append({"pkg": pkg, **kwargs})

    counter = itertools.count(901)
    monkeypatch.setattr(main_matriz, "_PRIMARY_ACCOUNT", _ACCOUNT)
    monkeypatch.setattr(main_matriz, "append_finding", _append)
    monkeypatch.setattr(main_matriz, "_next_fid", lambda: f"F-{next(counter)}")
    monkeypatch.setattr(main_matriz, "_RISK_MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(main_matriz, "_last_risk_call", None)
    monkeypatch.setattr(main_matriz, "_auth_failed", False)
    monkeypatch.setattr(main_matriz, "_auth_failure_reason", "")
    monkeypatch.setattr(main_matriz, "_seen_drift_keys", set())
    return recorded


@pytest.fixture
def schema_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(main_matriz, "_SCHEMA_DIR", tmp_path)
    return tmp_path


@pytest.fixture
async def aclient() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        base_url=_BASE,
        username="u",
        password="p",
        token="t",
        token_expires_at=time.time() + 3600,
    ) as c:
        yield c


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every ``_arisk_pause`` await (spacing proof, no real sleep)."""
    recorded: list[str] = []

    async def _pause() -> None:
        recorded.append("pause")

    monkeypatch.setattr(main_matriz, "_arisk_pause", _pause)
    return recorded


def _finding_texts(findings: list[dict[str, Any]]) -> list[str]:
    return [str(v) for f in findings for k, v in f.items() if k not in {"pkg", "base_url"}]


def _assert_no_leak(texts: list[str]) -> None:
    for text in texts:
        for value in (_ACCOUNT, _SYMBOL, str(_AMOUNT)):
            assert value not in text, f"leaked {value!r} in {text!r}"


# ----------------------------------------------------------------------
# _schema_compatible
# ----------------------------------------------------------------------

_NO_OPEN: frozenset[str] = frozenset()


@pytest.mark.parametrize(
    ("expected", "actual", "compatible"),
    [
        ({"a": "str"}, {"a": "str"}, True),
        ("int", "float", True),
        ("float", "int", True),
        ("NoneType", "str", True),
        ({"a": "NoneType"}, {"a": {"b": "int"}}, True),
        ("str", "NoneType", True),
        ([], ["str"], True),
        (["str"], [], True),
        ([{"a": "int"}], [{"a": "float"}], True),
        ([{"a": "int"}], [{"a": "str"}], False),
        ({}, {"a": "int"}, True),
        ({"a": "int"}, {}, True),
        ({"a": "int"}, {"a": "int", "b": "str"}, False),
        ({"a": "int", "b": "str"}, {"a": "int"}, False),
        ("str", "int", False),
        ("bool", "int", False),
        ({"a": "int"}, ["int"], False),
        (["int"], {"a": "int"}, False),
    ],
)
def test_schema_compatible_rules(expected: Any, actual: Any, compatible: bool) -> None:
    assert main_matriz._schema_compatible(expected, actual, _NO_OPEN) is compatible


def _leaf(size: str = "int", **extra: str) -> dict[str, Any]:
    return {
        "detailedPositions": [{"settlType": "int", "marketValue": "float"}],
        "instrumentCurrentSize": size,
        "instrumentMarketValue": "float",
        **extra,
    }


def test_open_key_map_gaining_keys_is_compatible() -> None:
    open_paths = main_matriz._open_key_paths("get_detailed_positions")
    expected = {"account": "str", "report": {"STOCK": {"S1": _leaf()}}}
    actual = {
        "account": "str",
        "report": {"STOCK": {"S1": _leaf("float"), "S2": _leaf()}, "BOND": {"B1": _leaf()}},
    }
    assert main_matriz._schema_compatible(expected, actual, open_paths)


def test_currency_map_gaining_eur_is_compatible() -> None:
    open_paths = main_matriz._open_key_paths("get_account_report")
    detail = {"available": "float", "consumed": "int"}
    expected = {
        "detailedAccountReports": {
            "0": {"currencyBalance": {"detailedCurrencyBalance": {"ARS": detail}}}
        }
    }
    actual = {
        "detailedAccountReports": {
            "0": {"currencyBalance": {"detailedCurrencyBalance": {"ARS": detail, "EUR": detail}}},
            "1": {"currencyBalance": {"detailedCurrencyBalance": {"USD D": detail}}},
        }
    }
    assert main_matriz._schema_compatible(expected, actual, open_paths)


def test_report_leaf_gaining_a_field_is_not_compatible() -> None:
    open_paths = main_matriz._open_key_paths("get_detailed_positions")
    expected = {"report": {"STOCK": {"S1": _leaf()}}}
    actual = {"report": {"STOCK": {"S1": _leaf(vendorNew="int")}}}
    assert not main_matriz._schema_compatible(expected, actual, open_paths)


def test_without_open_paths_report_key_changes_are_drift() -> None:
    expected = {"report": {"STOCK": {"S1": _leaf()}}}
    actual = {"report": {"BOND": {"S1": _leaf()}}}
    assert not main_matriz._schema_compatible(expected, actual, _NO_OPEN)


# ----------------------------------------------------------------------
# _open_key_paths / _SCHEMA_MODELS
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("func_name", "expected"),
    [
        ("get_detailed_positions", {".report", ".report{}"}),
        (
            "get_account_report",
            {
                ".detailedAccountReports",
                ".detailedAccountReports{}.availableToOperate.cash.detailedCash",
                ".detailedAccountReports{}.currencyBalance.detailedCurrencyBalance",
            },
        ),
        ("get_instrument_detail", {".tickPriceRanges"}),
        ("get_instruments_details", {"[].tickPriceRanges"}),
        ("get_segments", set()),
    ],
)
def test_open_key_paths(func_name: str, expected: set[str]) -> None:
    assert main_matriz._open_key_paths(func_name) == frozenset(expected)


def test_schema_models_cover_exactly_the_schema_files() -> None:
    assert set(main_matriz._SCHEMA_MODELS) == set(main_matriz._SCHEMA_FILES)


# ----------------------------------------------------------------------
# _write_or_check_schema: tolerance + D-25
# ----------------------------------------------------------------------


def _write_baseline(func_name: str, schema: Any) -> Path:
    path = main_matriz._schema_path(func_name, _BBSA)
    path.write_text(json.dumps({"schema": schema}, indent=2) + "\n", encoding="utf-8")
    return path


def _detailed_payload(**leaf_extra: Any) -> dict[str, Any]:
    leaf = {
        "detailedPositions": [{"settlType": 2, "marketValue": _AMOUNT}],
        "instrumentCurrentSize": 3.0,
        "instrumentMarketValue": _AMOUNT,
        **leaf_extra,
    }
    return {
        "account": _ACCOUNT,
        "lastCalculation": 4102444800000,
        "report": {"STOCK": {_SYMBOL: leaf}, "BOND": {"TEST - BOND": leaf}},
    }


def _call(payload: Any) -> tuple[str, str]:
    return main_matriz._write_or_check_schema(
        "get_detailed_positions",
        main_matriz._ENDPOINT_TEMPLATES["get_detailed_positions"],
        {"account_id": "{account_id}"},
        payload,
        _BBSA,
    )


@pytest.mark.usefixtures("schema_dir")
def test_compatible_baseline_passes_without_finding_or_overwrite(
    findings: list[dict[str, Any]],
) -> None:
    baseline = {
        "account": "str",
        "lastCalculation": "int",
        "report": {
            "STOCK": {
                "OLD": {
                    "detailedPositions": [{"settlType": "int", "marketValue": "int"}],
                    "instrumentCurrentSize": "int",
                    "instrumentMarketValue": "float",
                }
            }
        },
    }
    path = _write_baseline("get_detailed_positions", baseline)
    before = path.read_bytes()
    status, detail = _call(_detailed_payload())
    assert status == "PASS"
    assert not detail.startswith("escrito")
    assert "tolerancia matriz" in detail
    assert findings == []
    assert path.read_bytes() == before


@pytest.mark.usefixtures("schema_dir")
def test_real_drift_is_one_finding_and_baseline_untouched(
    findings: list[dict[str, Any]],
) -> None:
    baseline = main_matriz.schema_of(_detailed_payload())
    path = _write_baseline("get_detailed_positions", baseline)
    before = path.read_bytes()
    status, detail = _call(_detailed_payload(vendorNew=1))
    assert status == "FINDING"
    assert detail.startswith("F-901|")
    assert len(findings) == 1
    assert findings[0]["title"] == "Schema drift en get_detailed_positions"
    assert path.read_bytes() == before
    # ``schema_of`` (shared, unchanged) keeps dict KEYS, so the open-map keys of
    # ``report`` (symbols) do appear in the drift texts; values never do. Check
    # the account and the amounts only.
    for text in _finding_texts(findings):
        assert str(_AMOUNT) not in text
        assert _ACCOUNT not in text


@pytest.mark.usefixtures("schema_dir")
def test_missing_baseline_is_written_once(findings: list[dict[str, Any]]) -> None:
    path = main_matriz._schema_path("get_detailed_positions", _BBSA)
    assert not path.exists()
    status, detail = _call(_detailed_payload())
    assert (status, detail) == ("PASS", f"escrito {path.name}")
    assert path.exists()
    assert findings == []


# ----------------------------------------------------------------------
# Open-key redaction (quick 261228-ozz follow-up)
# ----------------------------------------------------------------------

_SECRET_KEYS = (
    "TEST - HOLD - A",
    "TEST - HOLD - B",
    "TEST_CTYPE_X",
    "TEST_CTYPE_Y",
    "XCUR",
    "YCUR",
)


def _holdings_payload(*, extra_leaf: dict[str, Any] | None = None) -> dict[str, Any]:
    """Detailed-positions-like payload whose open keys are all synthetic secrets."""
    leaf_int = {
        "detailedPositions": [{"settlType": 2, "currency": "XCUR", "marketValue": 1}],
        "instrumentCurrentSize": 3,
        "instrumentMarketValue": None,
        **(extra_leaf or {}),
    }
    leaf_float = {
        "detailedPositions": [],
        "instrumentCurrentSize": 3.5,
        "instrumentMarketValue": 2.5,
        **(extra_leaf or {}),
    }
    return {
        "account": _ACCOUNT,
        "lastCalculation": 4102444800000,
        "report": {
            "TEST_CTYPE_X": {"TEST - HOLD - A": leaf_int},
            "TEST_CTYPE_Y": {"TEST - HOLD - B": leaf_float},
        },
    }


def _assert_no_secret_keys(text: str) -> None:
    for key in _SECRET_KEYS[:4]:
        assert key not in text, f"open key {key!r} leaked in {text[:200]!r}"


def test_redaction_collapses_both_open_levels_of_report() -> None:
    open_paths = main_matriz._open_key_paths("get_detailed_positions")
    redacted = main_matriz._redact_open_keys(main_matriz.schema_of(_holdings_payload()), open_paths)
    assert set(redacted["report"]) == {"<key>"}
    assert set(redacted["report"]["<key>"]) == {"<key>"}
    leaf = redacted["report"]["<key>"]["<key>"]
    # Union of the values: int/float -> float, null yields to float, [] yields to a sample.
    assert leaf["instrumentCurrentSize"] == "float"
    assert leaf["instrumentMarketValue"] == "float"
    assert leaf["detailedPositions"] == [
        {"currency": "str", "marketValue": "int", "settlType": "int"}
    ]
    _assert_no_secret_keys(json.dumps(redacted))


def test_redaction_is_order_independent_and_pure() -> None:
    open_paths = main_matriz._open_key_paths("get_detailed_positions")
    schema = main_matriz.schema_of(_holdings_payload())
    before = json.dumps(schema, sort_keys=True)
    swapped = {**schema, "report": dict(reversed(list(schema["report"].items())))}
    assert main_matriz._redact_open_keys(schema, open_paths) == main_matriz._redact_open_keys(
        swapped, open_paths
    )
    assert json.dumps(schema, sort_keys=True) == before


def test_redaction_collapses_account_report_term_and_currency_keys() -> None:
    open_paths = main_matriz._open_key_paths("get_account_report")
    detail = {"available": 1.0, "consumed": 0}
    payload = {
        "accountName": _ACCOUNT,
        "detailedAccountReports": {
            "0": {
                "availableToOperate": {"cash": {"detailedCash": {"XCUR": 1.0, "YCUR": 2}}},
                "currencyBalance": {"detailedCurrencyBalance": {"XCUR": detail, "YCUR": detail}},
            },
            "1": {"currencyBalance": {"detailedCurrencyBalance": {}}},
        },
    }
    redacted = main_matriz._redact_open_keys(main_matriz.schema_of(payload), open_paths)
    terms = redacted["detailedAccountReports"]
    assert set(terms) == {"<key>"}
    assert terms["<key>"]["availableToOperate"]["cash"]["detailedCash"] == {"<key>": "float"}
    balance = terms["<key>"]["currencyBalance"]["detailedCurrencyBalance"]
    assert balance == {"<key>": {"available": "float", "consumed": "int"}}
    text = json.dumps(redacted)
    for key in ("XCUR", "YCUR", '"0"', '"1"'):
        assert key not in text


def test_redaction_leaves_endpoints_without_open_maps_unchanged() -> None:
    schema = main_matriz.schema_of([{"symbol": "TEST - SYM", "buySize": 1.0}])
    assert (
        main_matriz._redact_open_keys(schema, main_matriz._open_key_paths("get_positions"))
        == schema
    )


@pytest.mark.usefixtures("schema_dir")
def test_written_baseline_has_no_open_keys(findings: list[dict[str, Any]]) -> None:
    status, _ = _call(_holdings_payload())
    assert status == "PASS"
    path = main_matriz._schema_path("get_detailed_positions", _BBSA)
    text = path.read_text(encoding="utf-8")
    _assert_no_secret_keys(text)
    assert '"<key>"' in text
    assert findings == []


@pytest.mark.usefixtures("schema_dir")
def test_drift_finding_texts_have_no_open_keys(findings: list[dict[str, Any]]) -> None:
    # Un-redacted OLD baseline (pre-0.5.3 format) carrying the secret keys.
    path = _write_baseline("get_detailed_positions", main_matriz.schema_of(_holdings_payload()))
    before = path.read_bytes()
    status, _ = _call(_holdings_payload(extra_leaf={"vendorNew": 1}))
    assert status == "FINDING"
    assert len(findings) == 1
    for text in _finding_texts(findings):
        _assert_no_secret_keys(text)
        assert _ACCOUNT not in text
    assert "vendorNew" in findings[0]["actual"]
    assert path.read_bytes() == before


@pytest.mark.usefixtures("schema_dir")
def test_unredacted_old_baseline_vs_live_is_not_false_drift(
    findings: list[dict[str, Any]],
) -> None:
    path = _write_baseline("get_detailed_positions", main_matriz.schema_of(_holdings_payload()))
    before = path.read_bytes()
    live = _holdings_payload()
    live["report"]["TEST_CTYPE_Z"] = {
        "TEST - HOLD - C": live["report"]["TEST_CTYPE_X"]["TEST - HOLD - A"]
    }
    status, detail = _call(live)
    assert status == "PASS"
    assert not detail.startswith("escrito")
    assert findings == []
    assert path.read_bytes() == before


@pytest.mark.usefixtures("schema_dir")
def test_redacted_baseline_vs_live_round_trips(findings: list[dict[str, Any]]) -> None:
    assert _call(_holdings_payload())[1].startswith("escrito")
    path = main_matriz._schema_path("get_detailed_positions", _BBSA)
    before = path.read_bytes()
    status, detail = _call(_holdings_payload())
    assert (status, detail) == ("PASS", f"{path.name} sin drift")
    status, _ = _call(_holdings_payload(extra_leaf={"vendorNew": 1}))
    assert status == "FINDING"
    assert len(findings) == 1
    assert path.read_bytes() == before


@pytest.mark.usefixtures("schema_dir")
def test_non_open_dict_key_change_is_still_drift(findings: list[dict[str, Any]]) -> None:
    assert _call(_holdings_payload())[1].startswith("escrito")
    path = main_matriz._schema_path("get_detailed_positions", _BBSA)
    before = path.read_bytes()
    live = _holdings_payload()
    del live["lastCalculation"]
    status, _ = _call(live)
    assert status == "FINDING"
    assert findings[0]["title"] == "Schema drift en get_detailed_positions"
    assert path.read_bytes() == before


# ----------------------------------------------------------------------
# Async Risk API probes
# ----------------------------------------------------------------------

_POSITIONS_BODY = {
    "status": "OK",
    "positions": [
        {
            "symbol": _SYMBOL,
            "buySize": 3.0,
            "buyPrice": _AMOUNT,
            "instrument": {"settlType": 2, "symbolReference": _SYMBOL},
            "originalBuySize": 3,
        }
    ],
}
_DETAILED_BODY = {
    "status": "OK",
    "detailedPosition": {
        "account": _ACCOUNT,
        "totalMarketValue": _AMOUNT,
        "lastCalculation": 4102444800000,
        "report": {
            "STOCK": {
                _SYMBOL: {
                    "instrumentCurrentSize": 3.0,
                    "instrumentMarketValue": _AMOUNT,
                    "detailedPositions": [{"symbolReference": _SYMBOL, "marketValue": _AMOUNT}],
                }
            }
        },
    },
}
_REPORT_BODY = {
    "status": "OK",
    "accountData": {"accountName": _ACCOUNT, "currentCash": _AMOUNT, "lastCalculation": 1},
}

_RISK_CASES = [
    (
        "probe_get_positions_async",
        "get_positions_async",
        _POSITIONS_URL,
        _POSITIONS_BODY,
        "1 positions",
    ),
    (
        "probe_get_detailed_positions_async",
        "get_detailed_positions_async",
        _DETAILED_URL,
        _DETAILED_BODY,
        "account received",
    ),
    (
        "probe_get_account_report_async",
        "get_account_report_async",
        _REPORT_URL,
        _REPORT_BODY,
        "accountName received",
    ),
]
_RISK_IDS = ["positions", "detailed_positions", "account_report"]


@pytest.mark.parametrize(("probe", "name", "url", "body", "detail"), _RISK_CASES, ids=_RISK_IDS)
async def test_async_risk_probe_passes_with_spacing(
    findings: list[dict[str, Any]],
    pauses: list[str],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
    probe: str,
    name: str,
    url: str,
    body: dict[str, Any],
    detail: str,
) -> None:
    httpx_mock.add_response(url=url, method="GET", json=body)
    result = await getattr(main_matriz, probe)(aclient)
    assert (result.name, result.status, result.detail) == (name, "PASS", detail)
    assert pauses == ["pause"]
    assert len(httpx_mock.get_requests()) == 1
    assert findings == []
    _assert_no_leak([result.detail])


async def test_async_risk_probes_are_spaced_by_the_real_pause(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
) -> None:
    """With the real ``_arisk_pause`` and an injected sleeper, 3 calls sleep twice."""
    sleeps: list[float] = []

    async def _asleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(main_matriz, "_RISK_MIN_INTERVAL_S", 1.5)
    monkeypatch.setattr(main_matriz, "_RISK_ASLEEP", _asleep)
    for _, _, url, body, _ in _RISK_CASES:
        httpx_mock.add_response(url=url, method="GET", json=body)
    results = [await getattr(main_matriz, probe)(aclient) for probe, *_ in _RISK_CASES]
    assert [r.status for r in results] == ["PASS", "PASS", "PASS"]
    assert len(sleeps) == 2
    assert all(0 < s <= 1.5 for s in sleeps)
    assert findings == []


@pytest.mark.parametrize(("probe", "name", "url", "body", "detail"), _RISK_CASES, ids=_RISK_IDS)
async def test_async_risk_probe_skipped_without_account(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    pauses: list[str],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
    probe: str,
    name: str,
    url: str,
    body: dict[str, Any],
    detail: str,
) -> None:
    monkeypatch.setattr(main_matriz, "_PRIMARY_ACCOUNT", None)
    result = await getattr(main_matriz, probe)(aclient)
    assert (result.name, result.status, result.detail) == (
        name,
        "SKIPPED",
        "no PRIMARY_ACCOUNT env var",
    )
    assert httpx_mock.get_requests() == []
    assert pauses == []
    assert findings == []


@pytest.mark.parametrize(("probe", "name", "url", "body", "detail"), _RISK_CASES, ids=_RISK_IDS)
async def test_async_risk_probe_runs_even_if_token_auth_failed(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    pauses: list[str],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
    probe: str,
    name: str,
    url: str,
    body: dict[str, Any],
    detail: str,
) -> None:
    """WR-04: Risk is HTTP Basic, independent of the X-Auth-Token login."""
    monkeypatch.setattr(main_matriz, "_auth_failed", True)
    monkeypatch.setattr(main_matriz, "_auth_failure_reason", "token login failed")
    httpx_mock.add_response(url=url, method="GET", json=body)
    result = await getattr(main_matriz, probe)(aclient)
    assert (result.name, result.status, result.detail) == (name, "PASS", detail)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize(("probe", "name", "url", "body", "detail"), _RISK_CASES, ids=_RISK_IDS)
async def test_async_risk_probe_upstream_error_is_redacted_finding(
    findings: list[dict[str, Any]],
    pauses: list[str],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
    probe: str,
    name: str,
    url: str,
    body: dict[str, Any],
    detail: str,
) -> None:
    httpx_mock.add_response(
        url=url,
        method="GET",
        json={
            "status": "ERROR",
            "description": f"Account {_ACCOUNT} not found",
            "message": _ACCOUNT,
        },
    )
    result = await getattr(main_matriz, probe)(aclient)
    assert result.name == name
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["class_"] == "ERROR-MAP"
    assert findings[0]["surface"] == "async"
    assert "<PRIMARY_ACCOUNT>" in findings[0]["actual"]
    _assert_no_leak([*_finding_texts(findings), result.detail])


# ----------------------------------------------------------------------
# Paridad pairing
# ----------------------------------------------------------------------


def test_paridad_excluded_is_module_level_and_pairs_risk() -> None:
    assert isinstance(main_matriz._PARIDAD_EXCLUDED, frozenset)
    assert frozenset({"field_type_map", "schema_snapshot"}) == main_matriz._PARIDAD_EXCLUDED


def test_async_main_still_calls_the_three_risk_probes() -> None:
    tree = ast.parse(inspect.getsource(main_matriz._async_main))
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert {
        "probe_get_positions_async",
        "probe_get_detailed_positions_async",
        "probe_get_account_report_async",
    } <= called
