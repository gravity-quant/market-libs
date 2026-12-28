"""Offline tests for the matriz-client 0.5.2 live checks of ``main_matriz.py`` (quick 261228-nx0).

The driver gained three read-only, ``PRIMARY_ACCOUNT``-scoped checks (sync + async):

- ``probe_get_pesos`` / ``probe_get_pesos_async``: ``get_pesos`` equals the ARS
  ``available`` of terms "0"/"1" read by hand from ``get_account_report``, and
  ``Pesos.from_account_report`` (no HTTP) equals both;
- ``probe_order_reads_typed`` / ``probe_order_reads_typed_async``: every typed
  ``Order.accountId`` is a ``str`` and the order reads log zero
  ``decode divergence`` records;
- Risk API spacing: every driver Risk call (``_envelope_probe`` with HTTP Basic
  and the new pesos probes) waits ``_RISK_MIN_INTERVAL_S`` since the previous one,
  because bbsa answered 429 to back-to-back ``accountReport`` calls (2026-12-28).

Everything runs against ``https://api.test`` through pytest-httpx: an unmocked
request fails the test, so no live call is possible. Fake values only.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import main_matriz
import pytest
from pytest_httpx import HTTPXMock

from matriz_client import AsyncClient, Client

_BASE = "https://api.test"
_ACCOUNT = "TEST-ACC-1"
_REPORT_URL = f"{_BASE}/rest/risk/accountReport/{_ACCOUNT}"
_ACTIVE_URL = f"{_BASE}/rest/order/actives?accountId={_ACCOUNT}"
_FILLED_URL = f"{_BASE}/rest/order/filleds?accountId={_ACCOUNT}"
_ALL_URL = f"{_BASE}/rest/order/all?accountId={_ACCOUNT}"

_T0 = 276915.84
_T1 = 250000.5
_T0_MOVED = 123456.78


# ----------------------------------------------------------------------
# Payload builders
# ----------------------------------------------------------------------


def _term(ars: float | None, *, settle: int = 0) -> dict[str, Any]:
    return {
        "currencyBalance": {
            "detailedCurrencyBalance": {
                "ARS": {"consumed": 140.0, "available": ars},
                "USD D": {"consumed": 0.0, "available": 444.58},
            }
        },
        "settlementDate": 1798426800000 + settle,
    }


def _report(terms: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "OK",
        "accountData": {
            "accountName": _ACCOUNT,
            "currentCash": 1016417.96,
            "detailedAccountReports": terms,
        },
    }


_LIVE_REPORT = _report({"0": _term(_T0), "1": _term(_T1, settle=86400000)})


def _order(**extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "orderId": "1128056",
        "clOrdId": "cl-1",
        "proprietary": "PBCP",
        "accountId": {"id": _ACCOUNT},
        "instrumentId": {"marketId": "ROFX", "symbol": "TEST/ENE27"},
        "price": 189.5,
        "orderQty": 10,
        "ordType": "LIMIT",
        "side": "BUY",
        "timeInForce": "DAY",
        "transactTime": "20261228-11:22:33.444-0300",
        "status": "NEW",
        "text": "Aceptada",
        "iceberg": "true",
        "displayQty": 0,
    }
    payload.update(extra)
    return payload


def _orders(*orders: dict[str, Any]) -> dict[str, Any]:
    return {"status": "OK", "orders": list(orders)}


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
    monkeypatch.setattr(main_matriz, "_SAMPLE_CL_ORD_ID", None)
    monkeypatch.setattr(main_matriz, "_SAMPLE_PROPRIETARY", None)
    monkeypatch.setattr(main_matriz, "_SAMPLE_EXEC_ID", None)
    return recorded


@pytest.fixture
def client() -> Iterator[Client]:
    with Client(
        base_url=_BASE,
        username="u",
        password="p",
        token="t",
        token_expires_at=time.time() + 3600,
    ) as c:
        yield c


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


def _assert_no_leak(texts: list[str], *values: str) -> None:
    for text in texts:
        for value in (_ACCOUNT, *values):
            assert value not in text, f"leaked {value!r} in {text!r}"


def _finding_texts(findings: list[dict[str, Any]]) -> list[str]:
    return [str(v) for f in findings for k, v in f.items() if k not in {"pkg", "base_url"}]


# ----------------------------------------------------------------------
# Risk API spacing
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("last", "now", "interval", "expected"),
    [
        (None, 100.0, 1.5, 0.0),
        (100.0, 101.5, 1.5, 0.0),
        (100.0, 105.0, 1.5, 0.0),
        (100.0, 100.5, 1.5, 1.0),
        (100.0, 100.0, 1.5, 1.5),
    ],
)
def test_risk_wait_seconds(
    last: float | None, now: float, interval: float, expected: float
) -> None:
    assert main_matriz._risk_wait_seconds(last, now, interval) == pytest.approx(expected)


def test_risk_min_interval_default() -> None:
    assert main_matriz._RISK_MIN_INTERVAL_S >= 1.0


@pytest.mark.usefixtures("findings")
def test_envelope_probe_spaces_risk_calls(
    monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock, client: Client
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(main_matriz, "_RISK_MIN_INTERVAL_S", 1.5)
    monkeypatch.setattr(main_matriz, "_RISK_SLEEP", sleeps.append)
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT, is_reusable=True)
    first, _ = main_matriz.probe_get_account_report(client)
    second, _ = main_matriz.probe_get_account_report(client)
    assert (first.status, second.status) == ("PASS", "PASS")
    assert len(sleeps) == 1
    assert 0 < sleeps[0] <= 1.5


# ----------------------------------------------------------------------
# get_pesos probes
# ----------------------------------------------------------------------


def test_get_pesos_skipped_without_account(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    httpx_mock: HTTPXMock,
    client: Client,
) -> None:
    monkeypatch.setattr(main_matriz, "_PRIMARY_ACCOUNT", None)
    result = main_matriz.probe_get_pesos(client)
    assert (result.name, result.status, result.detail) == (
        "get_pesos",
        "SKIPPED",
        "no PRIMARY_ACCOUNT env var",
    )
    assert httpx_mock.get_requests() == []
    assert findings == []


async def test_get_pesos_async_skipped_without_account(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
) -> None:
    monkeypatch.setattr(main_matriz, "_PRIMARY_ACCOUNT", None)
    result = await main_matriz.probe_get_pesos_async(aclient)
    assert (result.name, result.status, result.detail) == (
        "get_pesos_async",
        "SKIPPED",
        "no PRIMARY_ACCOUNT env var",
    )
    assert httpx_mock.get_requests() == []
    assert findings == []


def test_get_pesos_pass(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT, is_reusable=True)
    result = main_matriz.probe_get_pesos(client)
    assert (result.name, result.status) == ("get_pesos", "PASS")
    assert "0 divergences" in result.detail
    assert len(httpx_mock.get_requests()) == 2
    assert findings == []
    _assert_no_leak([result.detail], str(_T0), str(_T1))


async def test_get_pesos_async_pass(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT, is_reusable=True)
    result = await main_matriz.probe_get_pesos_async(aclient)
    assert (result.name, result.status) == ("get_pesos_async", "PASS")
    assert len(httpx_mock.get_requests()) == 2
    assert findings == []


def test_get_pesos_mismatch_is_finding_without_amounts(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT)
    httpx_mock.add_response(
        url=_REPORT_URL,
        method="GET",
        json=_report({"0": _term(_T0_MOVED), "1": _term(_T1, settle=86400000)}),
    )
    result = main_matriz.probe_get_pesos(client)
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["class_"] == "SHAPE"
    assert findings[0]["surface"] == "sync"
    assert "t0" in findings[0]["actual"]
    _assert_no_leak([result.detail, *_finding_texts(findings)], str(_T0), str(_T0_MOVED))


async def test_get_pesos_async_mismatch_is_finding_without_amounts(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT)
    httpx_mock.add_response(
        url=_REPORT_URL,
        method="GET",
        json=_report({"0": _term(_T0_MOVED), "1": _term(_T1, settle=86400000)}),
    )
    result = await main_matriz.probe_get_pesos_async(aclient)
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["surface"] == "async"
    _assert_no_leak([result.detail, *_finding_texts(findings)], str(_T0), str(_T0_MOVED))


def test_get_pesos_missing_term_0_is_error_map_finding(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    httpx_mock.add_response(
        url=_REPORT_URL,
        method="GET",
        json=_report({"1": _term(_T1, settle=86400000)}),
        is_reusable=True,
        is_optional=True,
    )
    result = main_matriz.probe_get_pesos(client)
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["class_"] == "ERROR-MAP"
    _assert_no_leak([result.detail, *_finding_texts(findings)], str(_T1))


async def test_get_pesos_async_missing_term_0_is_error_map_finding(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    httpx_mock.add_response(
        url=_REPORT_URL,
        method="GET",
        json=_report({"1": _term(_T1, settle=86400000)}),
        is_reusable=True,
        is_optional=True,
    )
    result = await main_matriz.probe_get_pesos_async(aclient)
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["class_"] == "ERROR-MAP"
    _assert_no_leak([result.detail, *_finding_texts(findings)], str(_T1))


@pytest.mark.usefixtures("findings")
def test_get_pesos_spaces_its_two_risk_calls(
    monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock, client: Client
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(main_matriz, "_RISK_MIN_INTERVAL_S", 1.5)
    monkeypatch.setattr(main_matriz, "_RISK_SLEEP", sleeps.append)
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT, is_reusable=True)
    result = main_matriz.probe_get_pesos(client)
    assert result.status == "PASS"
    assert len(sleeps) == 1
    assert sleeps[0] > 0


@pytest.mark.usefixtures("findings")
async def test_get_pesos_async_spaces_its_two_risk_calls(
    monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    sleeps: list[float] = []

    async def _asleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(main_matriz, "_RISK_MIN_INTERVAL_S", 1.5)
    monkeypatch.setattr(main_matriz, "_RISK_ASLEEP", _asleep)
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT, is_reusable=True)
    result = await main_matriz.probe_get_pesos_async(aclient)
    assert result.status == "PASS"
    assert len(sleeps) == 1
    assert sleeps[0] > 0


def test_get_pesos_runs_when_token_auth_failed(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    httpx_mock: HTTPXMock,
    client: Client,
) -> None:
    """Risk uses HTTP Basic: the token cascade does not apply (WR-04)."""
    monkeypatch.setattr(main_matriz, "_auth_failed", True)
    monkeypatch.setattr(main_matriz, "_auth_failure_reason", "boom")
    httpx_mock.add_response(url=_REPORT_URL, method="GET", json=_LIVE_REPORT, is_reusable=True)
    assert main_matriz.probe_get_pesos(client).status == "PASS"
    assert findings == []


# ----------------------------------------------------------------------
# Typed order reads
# ----------------------------------------------------------------------


def _mock_order_reads(httpx_mock: HTTPXMock, *, all_orders: list[dict[str, Any]]) -> None:
    httpx_mock.add_response(url=_ACTIVE_URL, method="GET", json=_orders(_order()))
    httpx_mock.add_response(url=_FILLED_URL, method="GET", json=_orders())
    httpx_mock.add_response(url=_ALL_URL, method="GET", json=_orders(*all_orders))


_CANCEL_REQUEST = _order(orderId=None, status="PENDING_CANCEL", origClOrdId="cl-0")


def test_order_reads_typed_pass(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    _mock_order_reads(httpx_mock, all_orders=[_order(), _CANCEL_REQUEST])
    result = main_matriz.probe_order_reads_typed(client)
    assert (result.name, result.status) == ("order_reads_typed", "PASS")
    assert result.detail == "3 orders, accountId str, 1 with origClOrdId, 0 divergences"
    assert findings == []


async def test_order_reads_typed_async_pass(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    _mock_order_reads(httpx_mock, all_orders=[_order(), _CANCEL_REQUEST])
    result = await main_matriz.probe_order_reads_typed_async(aclient)
    assert (result.name, result.status) == ("order_reads_typed_async", "PASS")
    assert result.detail == "3 orders, accountId str, 1 with origClOrdId, 0 divergences"
    assert findings == []


def test_order_reads_typed_divergence_is_finding_without_values(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    _mock_order_reads(httpx_mock, all_orders=[_order(bogusKey="secret-value-xyz")])
    result = main_matriz.probe_order_reads_typed(client)
    assert result.status == "FINDING"
    assert result.detail == "1 decode divergence(s): Order.bogusKey extra"
    assert findings == []
    _assert_no_leak([result.detail], "secret-value-xyz", "cl-1")


async def test_order_reads_typed_async_divergence_is_finding_without_values(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    _mock_order_reads(httpx_mock, all_orders=[_order(bogusKey="secret-value-xyz")])
    result = await main_matriz.probe_order_reads_typed_async(aclient)
    assert result.status == "FINDING"
    assert result.detail == "1 decode divergence(s): Order.bogusKey extra"
    assert findings == []


def test_order_reads_typed_non_str_account_id_is_shape_finding(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    _mock_order_reads(httpx_mock, all_orders=[_order(accountId=None)])
    result = main_matriz.probe_order_reads_typed(client)
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["class_"] == "SHAPE"
    assert "NoneType" in findings[0]["actual"]
    _assert_no_leak([result.detail, *_finding_texts(findings)])


def test_order_reads_typed_no_orders_is_skipped(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    httpx_mock.add_response(url=_ACTIVE_URL, method="GET", json=_orders())
    httpx_mock.add_response(url=_FILLED_URL, method="GET", json=_orders())
    httpx_mock.add_response(url=_ALL_URL, method="GET", json=_orders())
    result = main_matriz.probe_order_reads_typed(client)
    assert (result.status, result.detail) == ("SKIPPED", "no orders returned")
    assert findings == []


async def test_order_reads_typed_async_no_orders_is_skipped(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    httpx_mock.add_response(url=_ACTIVE_URL, method="GET", json=_orders())
    httpx_mock.add_response(url=_FILLED_URL, method="GET", json=_orders())
    httpx_mock.add_response(url=_ALL_URL, method="GET", json=_orders())
    result = await main_matriz.probe_order_reads_typed_async(aclient)
    assert (result.status, result.detail) == ("SKIPPED", "no orders returned")


def test_order_reads_typed_skipped_without_account(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    httpx_mock: HTTPXMock,
    client: Client,
) -> None:
    monkeypatch.setattr(main_matriz, "_PRIMARY_ACCOUNT", None)
    result = main_matriz.probe_order_reads_typed(client)
    assert (result.status, result.detail) == ("SKIPPED", "no PRIMARY_ACCOUNT env var")
    assert httpx_mock.get_requests() == []
    assert findings == []


async def test_order_reads_typed_async_skipped_without_account(
    monkeypatch: pytest.MonkeyPatch,
    findings: list[dict[str, Any]],
    httpx_mock: HTTPXMock,
    aclient: AsyncClient,
) -> None:
    monkeypatch.setattr(main_matriz, "_PRIMARY_ACCOUNT", None)
    result = await main_matriz.probe_order_reads_typed_async(aclient)
    assert (result.status, result.detail) == ("SKIPPED", "no PRIMARY_ACCOUNT env var")
    assert httpx_mock.get_requests() == []


@pytest.mark.usefixtures("findings")
def test_order_reads_typed_skipped_when_auth_failed(
    monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock, client: Client
) -> None:
    monkeypatch.setattr(main_matriz, "_auth_failed", True)
    monkeypatch.setattr(main_matriz, "_auth_failure_reason", "boom")
    result = main_matriz.probe_order_reads_typed(client)
    assert result.status == "SKIPPED"
    assert result.detail.startswith("auth failed: ")
    assert httpx_mock.get_requests() == []


@pytest.mark.usefixtures("findings")
async def test_order_reads_typed_async_skipped_when_auth_failed(
    monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock, aclient: AsyncClient
) -> None:
    monkeypatch.setattr(main_matriz, "_auth_failed", True)
    monkeypatch.setattr(main_matriz, "_auth_failure_reason", "boom")
    result = await main_matriz.probe_order_reads_typed_async(aclient)
    assert result.status == "SKIPPED"
    assert result.detail.startswith("auth failed: ")
    assert httpx_mock.get_requests() == []


def test_order_reads_upstream_error_is_error_map_finding_without_account(
    findings: list[dict[str, Any]], httpx_mock: HTTPXMock, client: Client
) -> None:
    httpx_mock.add_response(
        url=_ACTIVE_URL,
        method="GET",
        json={"status": "ERROR", "description": f"account {_ACCOUNT} unknown"},
    )
    result = main_matriz.probe_order_reads_typed(client)
    assert result.status == "FINDING"
    assert len(findings) == 1
    assert findings[0]["class_"] == "ERROR-MAP"
    _assert_no_leak([result.detail, *_finding_texts(findings)])


def test_divergence_counter_restores_logger_state() -> None:
    import logging

    logger = logging.getLogger("matriz_client")
    level, handlers = logger.level, list(logger.handlers)
    with main_matriz._count_decode_divergences() as counter:
        assert logger.getEffectiveLevel() <= logging.INFO
        assert counter.records == []
    assert logger.level == level
    assert logger.handlers == handlers


def test_new_probes_are_wired_into_both_runs() -> None:
    import inspect

    main_src = inspect.getsource(main_matriz.main)
    async_src = inspect.getsource(main_matriz._async_main)
    assert "probe_order_reads_typed(client)" in main_src
    assert "probe_get_pesos(client)" in main_src
    assert "probe_order_reads_typed_async(aclient)" in async_src
    assert "probe_get_pesos_async(aclient)" in async_src
    assert "_risk_pause()" in inspect.getsource(main_matriz._envelope_probe)
