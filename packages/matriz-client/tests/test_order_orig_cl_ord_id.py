"""Tests for ``Order.origClOrdId`` (matriz-client 0.5.2, quick 261228-nx0).

matriz-client 0.5.1, run against the live bbsa Primary API, logged one
``decode divergence`` (``extra``, ``.origClOrdId``, model ``Order``) for the
cancel request of an order, on two endpoints:

1. ``GET /rest/order/id`` (``get_order_status``) with the cancel request's own
   ``clOrdId`` (cancel already processed);
2. ``GET /rest/order/all`` (``get_all_orders``), the entry of a cancel request
   still pending (``orderId: null``, no ``instrumentId`` / ``execId``).

The fixtures are the two wire examples of ``261228-nx0-REQUEST.md`` verbatim
(``proprietary`` / ``originatingUsername`` are truncated on purpose). Every
case runs under ``strict_decode`` and asserts no raise, ZERO ``decode
divergence`` records and the text value preserved, on the sync module,
``Client``, ``matriz_client.aio`` and ``AsyncClient``. No ``.env``, no live calls.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

import matriz_client
from matriz_client import _decode, aio, models
from matriz_client.exceptions import MatrizDecodeError

_MESSAGE = "decode divergence"
_BASE = "https://api.test"

#: REQUEST.md example 1: ``get_order_status`` on a processed cancel request.
EXAMPLE_1_ORDER: dict[str, Any] = {
    "orderId": "O0TzdWT6WHKG-18327204",
    "clOrdId": "537047907008797",
    "proprietary": "ISV_PBCP_...",
    "execId": "MERVE0TzdRd5Bt0Z",
    "accountId": {"id": "5208"},
    "instrumentId": {"marketId": "ROFX", "symbol": "MERV - XMEV - AAPL - 24hs"},
    "price": 27000,
    "orderQty": 1,
    "ordType": "LIMIT",
    "side": "BUY",
    "timeInForce": "DAY",
    "transactTime": "20261228-16:58:27.249-0300",
    "avgPx": 0,
    "lastPx": 0,
    "lastQty": 0,
    "cumQty": 0,
    "leavesQty": 1,
    "iceberg": "true",
    "displayQty": 0,
    "status": "CANCELLED",
    "text": "Cancelled by Owner",
    "numericOrderId": "18327204",
    "origClOrdId": "537047905008796",
    "originatingUsername": "ISV_PBCP_...",
}
EXAMPLE_1_ORIG = "537047905008796"

#: REQUEST.md example 2: ``get_all_orders`` entry of a PENDING_CANCEL request.
EXAMPLE_2_ORDER: dict[str, Any] = {
    "orderId": None,
    "clOrdId": "537042052008787",
    "proprietary": "ISV_PBCP_...",
    "accountId": {"id": "5208"},
    "price": 30060,
    "orderQty": 1,
    "ordType": "LIMIT",
    "side": "SELL",
    "timeInForce": "DAY",
    "transactTime": "20261228-15:20:52.473-0300",
    "iceberg": "true",
    "displayQty": 0,
    "status": "PENDING_CANCEL",
    "text": "Pendiente de Cancelacion",
    "origClOrdId": "537042052008778",
}
EXAMPLE_2_ORIG = "537042052008778"

#: An ordinary order (the original one): no ``origClOrdId`` key. Fake values.
ORDER_WITHOUT_ORIG: dict[str, Any] = {
    "orderId": "1128056",
    "clOrdId": "cl-1",
    "proprietary": "PBCP",
    "execId": "160127155448-fix1-1368",
    "accountId": {"id": "TEST-ACC-1"},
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

_STATUS_URL_1 = f"{_BASE}/rest/order/id?clOrdId=537047907008797&proprietary=ISV_PBCP_..."
_STATUS_URL_PLAIN = f"{_BASE}/rest/order/id?clOrdId=cl-1&proprietary=PBCP"
_ALL_URL = f"{_BASE}/rest/order/all?accountId=5208"


def _divergences(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == _MESSAGE]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.fixture
def strict() -> Iterator[None]:
    """Strict decode for a standalone ``from_api`` (no request scope)."""
    token = _decode.STRICT_DECODE.set(True)
    try:
        yield
    finally:
        _decode.STRICT_DECODE.reset(token)


# ----------------------------------------------------------------------
# Model level
# ----------------------------------------------------------------------


def test_orig_cl_ord_id_is_last_order_field_and_inherited() -> None:
    order_fields = dataclasses.fields(models.Order)
    assert order_fields[-1].name == "origClOrdId"
    assert order_fields[-2].name == "secondaryTradeID"
    assert order_fields[-1].default is None
    report_fields = [f.name for f in dataclasses.fields(models.OrderReport)]
    assert "origClOrdId" in report_fields
    assert report_fields[-1] == "wsClOrdId"
    assert report_fields[-2] == "origClOrdId"


@pytest.mark.usefixtures("strict")
@pytest.mark.parametrize(
    ("payload", "expected"),
    [(EXAMPLE_1_ORDER, EXAMPLE_1_ORIG), (EXAMPLE_2_ORDER, EXAMPLE_2_ORIG)],
    ids=["example1_order_status", "example2_all_orders"],
)
def test_examples_decode_strict_without_divergence(
    caplog: pytest.LogCaptureFixture, payload: dict[str, Any], expected: str
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api(payload)
    assert order.origClOrdId == expected
    assert isinstance(order.origClOrdId, str)
    assert order.accountId == "5208"
    assert _divergences(caplog) == []


@pytest.mark.usefixtures("strict")
def test_example_2_missing_optional_fields_stay_none(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api(EXAMPLE_2_ORDER)
    assert order.orderId is None
    assert order.execId is None
    assert not order.instrumentId
    assert order.status == "PENDING_CANCEL"
    assert _divergences(caplog) == []


@pytest.mark.usefixtures("strict")
def test_order_without_orig_cl_ord_id_is_none_and_silent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api(ORDER_WITHOUT_ORIG)
    assert order.origClOrdId is None
    assert _divergences(caplog) == []
    assert _warnings(caplog) == []


@pytest.mark.usefixtures("strict")
def test_ws_execution_report_carries_orig_cl_ord_id(caplog: pytest.LogCaptureFixture) -> None:
    payload = {
        "type": "or",
        "timestamp": 1,
        "orderReport": {**EXAMPLE_1_ORDER, "wsClOrdId": "x"},
    }
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        frame = models.ExecutionReportFrame.from_api(payload)
    assert isinstance(frame.orderReport, models.OrderReport)
    assert frame.orderReport.origClOrdId == EXAMPLE_1_ORIG
    assert frame.orderReport.wsClOrdId == "x"
    assert _divergences(caplog) == []


def test_numeric_orig_cl_ord_id_is_reported_not_coerced(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-nx0-01: a number on the wire is a reported type divergence, never coerced."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        models.Order.from_api({**ORDER_WITHOUT_ORIG, "origClOrdId": 537047905008796})
    records = [r for r in _divergences(caplog) if getattr(r, "field_path", "") == ".origClOrdId"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert getattr(records[0], "divergence", None) == "type"


@pytest.mark.usefixtures("strict")
def test_numeric_orig_cl_ord_id_is_fatal_under_strict() -> None:
    with pytest.raises(MatrizDecodeError):
        models.Order.from_api({**ORDER_WITHOUT_ORIG, "origClOrdId": 537047905008796})


# ----------------------------------------------------------------------
# HTTP surfaces: sync module, Client, aio module, AsyncClient (strict)
# ----------------------------------------------------------------------


def _sync_module_status(cl: str, prop: str) -> models.Order:
    matriz_client.configure(strict_decode=True)
    try:
        return matriz_client.get_order_status(cl, prop)
    finally:
        matriz_client.configure(strict_decode=False)


def _sync_client_status(cl: str, prop: str) -> models.Order:
    with matriz_client.Client(
        base_url=_BASE,
        username="test-user",
        password="test-pass",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    ) as client:
        return client.get_order_status(cl, prop)


def _sync_module_all(account: str) -> list[models.Order]:
    matriz_client.configure(strict_decode=True)
    try:
        return matriz_client.get_all_orders(account)
    finally:
        matriz_client.configure(strict_decode=False)


def _sync_client_all(account: str) -> list[models.Order]:
    with matriz_client.Client(
        base_url=_BASE,
        username="test-user",
        password="test-pass",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    ) as client:
        return client.get_all_orders(account)


async def _async_module_status(cl: str, prop: str) -> models.Order:
    aio.configure(strict_decode=True)
    try:
        return await aio.get_order_status(cl, prop)
    finally:
        aio.configure(strict_decode=False)


async def _async_client_status(cl: str, prop: str) -> models.Order:
    async with matriz_client.AsyncClient(
        base_url=_BASE,
        username="test-user",
        password="test-pass",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    ) as client:
        return await client.get_order_status(cl, prop)


async def _async_module_all(account: str) -> list[models.Order]:
    aio.configure(strict_decode=True)
    try:
        return await aio.get_all_orders(account)
    finally:
        aio.configure(strict_decode=False)


async def _async_client_all(account: str) -> list[models.Order]:
    async with matriz_client.AsyncClient(
        base_url=_BASE,
        username="test-user",
        password="test-pass",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    ) as client:
        return await client.get_all_orders(account)


_SYNC_STATUS: dict[str, Callable[[str, str], models.Order]] = {
    "module": _sync_module_status,
    "client": _sync_client_status,
}
_SYNC_ALL: dict[str, Callable[[str], list[models.Order]]] = {
    "module": _sync_module_all,
    "client": _sync_client_all,
}
_ASYNC_STATUS: dict[str, Callable[[str, str], Awaitable[models.Order]]] = {
    "module": _async_module_status,
    "client": _async_client_status,
}
_ASYNC_ALL: dict[str, Callable[[str], Awaitable[list[models.Order]]]] = {
    "module": _async_module_all,
    "client": _async_client_all,
}


@pytest.mark.parametrize("surface", sorted(_SYNC_STATUS))
def test_sync_get_order_status_example_1_strict(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, surface: str
) -> None:
    httpx_mock.add_response(
        url=_STATUS_URL_1, method="GET", json={"status": "OK", "order": EXAMPLE_1_ORDER}
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = _SYNC_STATUS[surface]("537047907008797", "ISV_PBCP_...")
    assert order.origClOrdId == EXAMPLE_1_ORIG
    assert isinstance(order.origClOrdId, str)
    assert _divergences(caplog) == []


@pytest.mark.parametrize("surface", sorted(_SYNC_ALL))
def test_sync_get_all_orders_example_2_strict(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, surface: str
) -> None:
    httpx_mock.add_response(
        url=_ALL_URL,
        method="GET",
        json={"status": "OK", "orders": [EXAMPLE_2_ORDER, ORDER_WITHOUT_ORIG]},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        orders = _SYNC_ALL[surface]("5208")
    assert [o.origClOrdId for o in orders] == [EXAMPLE_2_ORIG, None]
    assert isinstance(orders[0].origClOrdId, str)
    assert orders[0].orderId is None
    assert _divergences(caplog) == []


@pytest.mark.parametrize("surface", sorted(_SYNC_STATUS))
def test_sync_order_without_orig_cl_ord_id_strict(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, surface: str
) -> None:
    httpx_mock.add_response(
        url=_STATUS_URL_PLAIN, method="GET", json={"status": "OK", "order": ORDER_WITHOUT_ORIG}
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = _SYNC_STATUS[surface]("cl-1", "PBCP")
    assert order.origClOrdId is None
    assert _divergences(caplog) == []
    assert _warnings(caplog) == []


@pytest.mark.parametrize("surface", sorted(_ASYNC_STATUS))
async def test_async_get_order_status_example_1_strict(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, surface: str
) -> None:
    httpx_mock.add_response(
        url=_STATUS_URL_1, method="GET", json={"status": "OK", "order": EXAMPLE_1_ORDER}
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = await _ASYNC_STATUS[surface]("537047907008797", "ISV_PBCP_...")
    assert order.origClOrdId == EXAMPLE_1_ORIG
    assert isinstance(order.origClOrdId, str)
    assert _divergences(caplog) == []


@pytest.mark.parametrize("surface", sorted(_ASYNC_ALL))
async def test_async_get_all_orders_example_2_strict(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, surface: str
) -> None:
    httpx_mock.add_response(
        url=_ALL_URL,
        method="GET",
        json={"status": "OK", "orders": [EXAMPLE_2_ORDER, ORDER_WITHOUT_ORIG]},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        orders = await _ASYNC_ALL[surface]("5208")
    assert [o.origClOrdId for o in orders] == [EXAMPLE_2_ORIG, None]
    assert isinstance(orders[0].origClOrdId, str)
    assert orders[0].orderId is None
    assert _divergences(caplog) == []


@pytest.mark.parametrize("surface", sorted(_ASYNC_STATUS))
async def test_async_order_without_orig_cl_ord_id_strict(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, surface: str
) -> None:
    httpx_mock.add_response(
        url=_STATUS_URL_PLAIN, method="GET", json={"status": "OK", "order": ORDER_WITHOUT_ORIG}
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = await _ASYNC_STATUS[surface]("cl-1", "PBCP")
    assert order.origClOrdId is None
    assert _divergences(caplog) == []
    assert _warnings(caplog) == []
