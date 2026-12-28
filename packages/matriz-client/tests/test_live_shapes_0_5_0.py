"""Live-shape decode tests for matriz-client 0.5.0 (quick 261228-lg1).

matriz-client 0.4.0, run against the live bbsa Primary API, logged one
``decode divergence`` per field and per call for:

- ``get_account_report(account)`` -> ``GET /rest/risk/accountReport/{account}``
  (``AccountReport`` under ``accountData``);
- ``get_order_status(clOrdId, proprietary)`` -> ``GET /rest/order/id``
  (``Order`` under ``order``).

The fixtures below reproduce those SHAPES (key sets and wire types), with fake
values only: no real account, order id or user name appears here, and no
``.env`` is read. Every test asserts ZERO ``decode divergence`` records on the
``matriz_client`` logger, on the sync client and on ``matriz_client.aio``,
plus a list endpoint and the WebSocket execution-report frame, which share the
same ``Order`` decode.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

import matriz_client
from matriz_client import aio, models

_MESSAGE = "decode divergence"
_BASE = "https://api.test"
_ACCOUNT = "TEST-ACC-1"

#: The ``Order`` shape observed live: the declared fields, ``accountId`` as an
#: OBJECT, and the five fields 0.4.0 did not declare (``iceberg`` is TEXT).
ORDER_LIVE: dict[str, Any] = {
    "orderId": "1128056",
    "clOrdId": "cl-1",
    "proprietary": "PBCP",
    "execId": "160127155448-fix1-1368",
    "accountId": {"id": "5208"},
    "instrumentId": {"marketId": "ROFX", "symbol": "TEST/ENE27"},
    "price": 189.5,
    "orderQty": 10,
    "ordType": "LIMIT",
    "side": "BUY",
    "timeInForce": "DAY",
    "transactTime": "20261228-11:22:33.444-0300",
    "avgPx": 0,
    "lastPx": 0,
    "lastQty": 0,
    "cumQty": 0,
    "leavesQty": 10,
    "status": "NEW",
    "text": "Aceptada",
    "displayQty": 0,
    "iceberg": "true",
    "numericOrderId": "1128056",
    "originatingUsername": "test-user",
    "secondaryTradeID": "0",
}

_CURRENCIES = ("ARS", "U$S", "USD C", "USD D", "USD DB", "USD G", "USD MtR", "USD R", "USD UY")

#: The ``AccountReport`` shape observed live, under ``accountData``. Both
#: currency maps are keyed by ALL nine observed currencies; values mix ``int``
#: and ``float`` on purpose (the walker widens ``int`` to ``float`` silently).
ACCOUNT_DATA_LIVE: dict[str, Any] = {
    "accountName": _ACCOUNT,
    "marketMember": "TestMember",
    "marketMemberIdentity": "TSTMBR",
    "collateral": 0,
    "margin": 1234.5,
    "availableToCollateral": 98765.25,
    "detailedAccountReports": {
        "0": {
            "settlementDate": 1766977200000,
            "availableToOperate": {
                "cash": {
                    "totalCash": 1000.5,
                    "detailedCash": {
                        cur: (i * 100 if i % 2 == 0 else i * 100 + 0.25)
                        for i, cur in enumerate(_CURRENCIES)
                    },
                },
                "movements": 0,
                "total": 1000.5,
                "pendingMovements": 0,
            },
            "currencyBalance": {
                "detailedCurrencyBalance": {
                    cur: {"consumed": 0, "available": (i * 10 if i % 2 == 0 else i * 10 + 0.5)}
                    for i, cur in enumerate(_CURRENCIES)
                }
            },
        }
    },
    "hasError": False,
    "lastCalculation": 1669996836647,
    "portfolio": 60240,
    "ordersMargin": 0,
    "currentCash": 1000,
    "dailyDiff": -15.5,
    "uncoveredMargin": 0,
    "uncoveredMarginA3": 0,
}


def _divergences(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == _MESSAGE]


def _assert_order_live(order: models.Order) -> None:
    assert isinstance(order, models.Order)
    assert order.accountId == "5208"
    assert isinstance(order.accountId, str)
    assert order.iceberg == "true"
    assert isinstance(order.iceberg, str)
    assert order.displayQty == 0
    assert isinstance(order.displayQty, int)
    assert order.numericOrderId == "1128056"
    assert order.originatingUsername == "test-user"
    assert order.secondaryTradeID == "0"
    # Existing fields keep their names and types.
    assert order.clOrdId == "cl-1"
    assert order.instrumentId.symbol == "TEST/ENE27"
    assert order.orderQty == 10.0
    assert isinstance(order.orderQty, float)


def _assert_account_live(report: models.AccountReport) -> None:
    assert isinstance(report, models.AccountReport)
    assert report.hasError is False
    assert report.lastCalculation == 1669996836647
    assert type(report.lastCalculation) is int  # raw, NOT converted
    assert report.uncoveredMarginA3 == 0.0
    assert isinstance(report.uncoveredMarginA3, float)
    assert report.portfolio == 60240.0

    entry = report.detailedAccountReports["0"]
    assert isinstance(entry, models.DetailedAccountReport)
    assert entry.settlementDate == 1766977200000

    ato = entry.availableToOperate
    assert isinstance(ato, models.AvailableToOperate)
    assert isinstance(ato.cash, models.AvailableToOperateCash)
    assert ato.cash.totalCash == 1000.5
    assert ato.movements == 0.0
    assert ato.total == 1000.5
    assert ato.pendingMovements == 0.0
    assert set(ato.cash.detailedCash) == set(_CURRENCIES)
    assert all(type(v) is float for v in ato.cash.detailedCash.values())
    assert isinstance(ato.cash.detailedCash["USD MtR"], float)

    balance = entry.currencyBalance
    assert isinstance(balance, models.CurrencyBalance)
    assert set(balance.detailedCurrencyBalance) == set(_CURRENCIES)
    detail = balance.detailedCurrencyBalance["U$S"]
    assert isinstance(detail, models.CurrencyBalanceDetail)
    assert isinstance(detail.consumed, float)
    assert isinstance(detail.available, float)
    assert all(
        isinstance(v, models.CurrencyBalanceDetail)
        for v in balance.detailedCurrencyBalance.values()
    )


# ---------------------------------------------------------------------------
# Model level
# ---------------------------------------------------------------------------


def test_order_live_shape_decodes_silently(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api(ORDER_LIVE)

    _assert_order_live(order)
    assert _divergences(caplog) == []
    assert ORDER_LIVE["accountId"] == {"id": "5208"}, "fixture must not be mutated"


def test_account_report_live_shape_decodes_silently(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        report = models.AccountReport.from_api(ACCOUNT_DATA_LIVE)

    _assert_account_live(report)
    assert _divergences(caplog) == []


def test_ws_execution_report_frame_unwraps_accountId_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = {"type": "or", "timestamp": 1, "orderReport": {**ORDER_LIVE, "wsClOrdId": "x"}}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        frame = models.ExecutionReportFrame.from_api(payload)

    assert isinstance(frame.orderReport, models.OrderReport)
    _assert_order_live(frame.orderReport)
    assert frame.orderReport.wsClOrdId == "x"
    assert _divergences(caplog) == []


def test_detailed_account_report_empty_is_falsy_and_chain_safe() -> None:
    empty = models.DetailedAccountReport.empty()
    assert not empty
    assert not empty.availableToOperate
    assert not empty.currencyBalance
    assert empty.availableToOperate.cash.detailedCash == {}
    assert empty.currencyBalance.detailedCurrencyBalance == {}


# ---------------------------------------------------------------------------
# Sync client
# ---------------------------------------------------------------------------


def test_sync_get_order_status_live_shape(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(
        url=f"{_BASE}/rest/order/id?clOrdId=cl-1&proprietary=PBCP",
        method="GET",
        json={"status": "OK", "order": ORDER_LIVE},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = matriz_client.get_order_status("cl-1", "PBCP")

    _assert_order_live(order)
    assert _divergences(caplog) == []


def test_sync_get_account_report_live_shape(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(
        url=f"{_BASE}/rest/risk/accountReport/{_ACCOUNT}",
        method="GET",
        json={"status": "OK", "accountData": ACCOUNT_DATA_LIVE},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        report = matriz_client.get_account_report(_ACCOUNT)

    _assert_account_live(report)
    assert _divergences(caplog) == []


def test_sync_get_active_orders_live_shape(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(
        url=f"{_BASE}/rest/order/actives?accountId=5208",
        method="GET",
        json={"status": "OK", "orders": [ORDER_LIVE]},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        orders = matriz_client.get_active_orders("5208")

    assert len(orders) == 1
    _assert_order_live(orders[0])
    assert _divergences(caplog) == []


# ---------------------------------------------------------------------------
# Async client (matriz_client.aio)
# ---------------------------------------------------------------------------


async def test_async_get_order_status_live_shape(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(
        url=f"{_BASE}/rest/order/id?clOrdId=cl-1&proprietary=PBCP",
        method="GET",
        json={"status": "OK", "order": ORDER_LIVE},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = await aio.get_order_status("cl-1", "PBCP")

    _assert_order_live(order)
    assert _divergences(caplog) == []


async def test_async_get_account_report_live_shape(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(
        url=f"{_BASE}/rest/risk/accountReport/{_ACCOUNT}",
        method="GET",
        json={"status": "OK", "accountData": ACCOUNT_DATA_LIVE},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        report = await aio.get_account_report(_ACCOUNT)

    _assert_account_live(report)
    assert _divergences(caplog) == []
