"""Tests for the live shapes declared in matriz-client 0.5.3 (quick 261228-ozz).

matriz-client 0.5.2, run against the live bbsa Primary API on 2026-12-28 (an
account with 73 positions), logged ``decode divergence`` records on three
endpoints because the models did not declare fields the API sends:

1. ``/rest/instruments/details`` and ``/rest/instruments/detail``: seven
   undeclared ``InstrumentDetail`` fields (``securityId`` .. ``symbol``);
2. ``/rest/risk/position/getPositions/{account}``: ``Position.instrument`` (a
   nested ``{settlType: int, symbolReference: str}``) and four ``original*``;
3. ``/rest/risk/detailedPosition/{account}``: ``instrumentMarketValue`` and the
   ``detailedPositions`` list of each ``report[type][symbol]`` entry, plus
   ``lastCalculation`` (an epoch-ms ``int`` declared ``str`` until 0.5.2).

Only the SHAPES (types) come from the live run. Every value below is SYNTHETIC:
no real account, symbol list or amount. Every case runs under ``strict_decode``
and asserts no raise and ZERO ``decode divergence`` records, on the model, the
sync module, ``Client``, ``matriz_client.aio`` and ``AsyncClient``. No
``.env``, no live calls.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

import matriz_client
from matriz_client import _decode, aio, models
from matriz_client.exceptions import MatrizDecodeError

_MESSAGE = "decode divergence"
_BASE = "https://api.test"
_ACCOUNT = "TEST-ACC-1"

_NEW_INSTRUMENT_FIELDS = [
    "securityId",
    "securityIdSource",
    "settlType",
    "strike",
    "underlying",
    "securityType",
    "symbol",
]
_NEW_POSITION_FIELDS = [
    "instrument",
    "originalBuyPrice",
    "originalSellPrice",
    "originalBuySize",
    "originalSellSize",
]
_ITEM_FIELDS = [
    "symbolReference",
    "settlType",
    "settlementDate",
    "contractType",
    "priceConversionFactor",
    "contractSize",
    "marketPrice",
    "currency",
    "exchangeRate",
    "contractMultiplier",
    "totalInitialSize",
    "buyInitialSize",
    "sellInitialSize",
    "buyInitialPrice",
    "sellInitialPrice",
    "totalFilledSize",
    "buyFilledSize",
    "sellFilledSize",
    "buyFilledPrice",
    "sellFilledPrice",
    "totalCurrentSize",
    "buyCurrentSize",
    "sellCurrentSize",
    "marketValue",
    "tradingSymbol",
]

#: Synthetic ``InstrumentDetail`` with the 7 fields as observed live.
INSTRUMENT_DETAIL: dict[str, Any] = {
    "instrumentId": {"marketId": "ROFX", "symbol": "TEST - SYM - 24hs"},
    "cficode": "ESXXXX",
    "segment": {"marketSegmentId": "MERV", "marketId": "ROFX"},
    "lowLimitPrice": 0,
    "highLimitPrice": 1000000.5,
    "minPriceIncrement": 0.5,
    "minTradeVol": 1,
    "maxTradeVol": 100000,
    "tickSize": 1,
    "contractMultiplier": 1,
    "roundLot": 1,
    "priceConvertionFactor": 1,
    "maturityDate": "20991231",
    "currency": "ARS",
    "orderTypes": ["LIMIT", "MARKET"],
    "timesInForce": ["DAY", "IOC"],
    "instrumentPricePrecision": 2,
    "instrumentSizePrecision": 0,
    "securityDescription": "TEST - SYM - 24hs",
    "tickPriceRanges": {"0": {"lowerLimit": 0, "upperLimit": None, "tick": 0.5}},
    "securityId": "TESTSEC01",
    "securityIdSource": "8",
    "settlType": "2",
    "strike": 123.5,
    "underlying": "TESTUND",
    "securityType": None,
    "symbol": None,
}

#: Same instrument with all seven new fields null (also observed live).
INSTRUMENT_DETAIL_NULLS: dict[str, Any] = {
    **INSTRUMENT_DETAIL,
    **dict.fromkeys(_NEW_INSTRUMENT_FIELDS),
}

#: Synthetic positions: ``originalBuySize`` int in one item and float in the other.
POSITIONS: list[dict[str, Any]] = [
    {
        "buyPrice": 10.5,
        "buySize": 3.0,
        "instrument": {"settlType": 2, "symbolReference": "TEST - SYM - 24hs"},
        "originalBuyPrice": 10.25,
        "originalBuySize": 3,
        "originalSellPrice": 0.0,
        "originalSellSize": 0,
        "sellPrice": 0.0,
        "sellSize": 0.0,
        "symbol": "TEST - SYM - 24hs",
        "totalDailyDiff": 1.5,
        "totalDiff": -2.25,
        "tradingSymbol": "TEST - SYM - 24hs",
    },
    {
        "buyPrice": 99.0,
        "buySize": 1.5,
        "instrument": {"settlType": 0, "symbolReference": "TEST - BOND - CI"},
        "originalBuyPrice": 98.5,
        "originalBuySize": 1.5,
        "originalSellPrice": 0.0,
        "originalSellSize": 0,
        "sellPrice": 0.0,
        "sellSize": 0.0,
        "symbol": "TEST - BOND - CI",
        "totalDailyDiff": 0.0,
        "totalDiff": 0.75,
        "tradingSymbol": "TEST - BOND - CI",
    },
]

#: A position without ``instrument`` (nor the ``original*`` fields).
POSITION_WITHOUT_INSTRUMENT: dict[str, Any] = {
    "buyPrice": 1.0,
    "buySize": 1.0,
    "sellPrice": 0.0,
    "sellSize": 0.0,
    "symbol": "TEST - OTHER",
    "totalDailyDiff": 0.0,
    "totalDiff": 0.0,
    "tradingSymbol": "TEST - OTHER",
}

_LAST_CALCULATION = 4102444800000  # 2100-01-01T00:00:00Z in epoch ms, synthetic


def _item(symbol: str, contract_type: str) -> dict[str, Any]:
    """One synthetic ``detailedPositions`` element with the 25 live fields."""
    return {
        "symbolReference": symbol,
        "settlType": 2,
        "settlementDate": 4102444800000,
        "contractType": contract_type,
        "priceConversionFactor": 1.0,
        "contractSize": 1.0,
        "marketPrice": 10.5,
        "currency": "USD G",
        "exchangeRate": 1.0,
        "contractMultiplier": 1.0,
        "totalInitialSize": 3,
        "buyInitialSize": 3.0,
        "sellInitialSize": 0,
        "buyInitialPrice": 10,
        "sellInitialPrice": 0,
        "totalFilledSize": 0,
        "buyFilledSize": 0.0,
        "sellFilledSize": 0,
        "buyFilledPrice": 0,
        "sellFilledPrice": 0.0,
        "totalCurrentSize": 3.0,
        "buyCurrentSize": 3.0,
        "sellCurrentSize": 0.0,
        "marketValue": 31.5,
        "tradingSymbol": symbol,
    }


def _leaf(symbol: str, contract_type: str) -> dict[str, Any]:
    return {
        "detailedPositions": [_item(symbol, contract_type)],
        "instrumentCurrentSize": 3.0,
        "instrumentFilledSize": 0,
        "instrumentInitialSize": 3,
        "instrumentMarketValue": 31.5,
    }


#: Synthetic detailed position: four observed contract types, no ``totalDailyDiffPlain``.
DETAILED_POSITION: dict[str, Any] = {
    "account": _ACCOUNT,
    "totalMarketValue": 126.0,
    "report": {
        ctype: {f"TEST - {ctype} - 24hs": _leaf(f"TEST - {ctype} - 24hs", ctype)}
        for ctype in ("BOND", "CEDEAR", "NEGOTIABLE_OBLIGATION", "STOCK")
    },
    "lastCalculation": _LAST_CALCULATION,
}

_DETAILS_URL = f"{_BASE}/rest/instruments/details"
_DETAIL_URL = f"{_BASE}/rest/instruments/detail?symbol=TEST+-+SYM+-+24hs&marketId=ROFX"
_POSITIONS_URL = f"{_BASE}/rest/risk/position/getPositions/{_ACCOUNT}"
_DETAILED_URL = f"{_BASE}/rest/risk/detailedPosition/{_ACCOUNT}"


def _divergences(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == _MESSAGE]


@pytest.fixture(autouse=True)
def _restore_strict_decode() -> Iterator[None]:
    """Undo the decode mode a sync ``_request`` binds without reset (Phase 29 D-03).

    The sync surfaces bind ``STRICT_DECODE`` to the client's mode and leave it
    bound on purpose (the parser reads it afterwards), so a strict sync call
    would otherwise leak strict mode into later tests of the session.
    """
    token = _decode.STRICT_DECODE.set(_decode.STRICT_DECODE.get())
    try:
        yield
    finally:
        _decode.STRICT_DECODE.reset(token)


@pytest.fixture
def strict() -> Iterator[None]:
    """Strict decode for a standalone ``from_api`` (no request scope)."""
    token = _decode.STRICT_DECODE.set(True)
    try:
        yield
    finally:
        _decode.STRICT_DECODE.reset(token)


def _assert_instrument(detail: models.InstrumentDetail) -> None:
    assert detail.securityId == "TESTSEC01"
    assert detail.securityIdSource == "8"
    assert detail.settlType == "2"
    assert isinstance(detail.settlType, str)
    assert detail.strike == 123.5
    assert isinstance(detail.strike, float)
    assert detail.underlying == "TESTUND"
    assert detail.securityType is None
    assert detail.symbol is None


def _assert_positions(positions: list[models.Position]) -> None:
    assert len(positions) == 2
    first = positions[0]
    assert isinstance(first.instrument, models.PositionInstrument)
    assert first.instrument.settlType == 2
    assert isinstance(first.instrument.settlType, int)
    assert first.instrument.symbolReference == "TEST - SYM - 24hs"
    assert first.originalBuySize == 3.0
    assert isinstance(first.originalBuySize, float)
    assert positions[1].originalBuySize == 1.5
    assert first.originalSellSize == 0.0
    assert first.originalBuyPrice == 10.25


def _assert_detailed(obj: models.DetailedPosition) -> None:
    assert set(obj.report) == {"BOND", "CEDEAR", "NEGOTIABLE_OBLIGATION", "STOCK"}
    leaf = obj.report["STOCK"]["TEST - STOCK - 24hs"]
    assert isinstance(leaf, models.InstrumentPositionReport)
    assert leaf.instrumentMarketValue == 31.5
    assert len(leaf.detailedPositions) == 1
    item = leaf.detailedPositions[0]
    assert isinstance(item, models.DetailedPositionItem)
    assert item.settlType == 2
    assert isinstance(item.settlType, int)
    assert item.settlementDate == 4102444800000
    assert isinstance(item.settlementDate, int)
    assert item.totalInitialSize == 3.0
    assert isinstance(item.totalInitialSize, float)
    assert isinstance(item.sellInitialPrice, float)
    assert item.currency == "USD G"
    assert obj.lastCalculation == _LAST_CALCULATION
    assert isinstance(obj.lastCalculation, int)
    assert obj.totalDailyDiffPlain is None


# ----------------------------------------------------------------------
# Model level
# ----------------------------------------------------------------------


def test_new_fields_are_appended_last_in_request_order() -> None:
    names = [f.name for f in dataclasses.fields(models.InstrumentDetail)]
    assert names[-7:] == _NEW_INSTRUMENT_FIELDS
    assert names[:-7][-1] == "tickPriceRanges"
    pos_names = [f.name for f in dataclasses.fields(models.Position)]
    assert pos_names[-5:] == _NEW_POSITION_FIELDS
    assert pos_names[:-5][-1] == "tradingSymbol"
    assert [f.name for f in dataclasses.fields(models.DetailedPositionItem)] == _ITEM_FIELDS
    assert [f.name for f in dataclasses.fields(models.PositionInstrument)] == [
        "symbolReference",
        "settlType",
    ]


@pytest.mark.usefixtures("strict")
@pytest.mark.parametrize(
    "payload", [INSTRUMENT_DETAIL, INSTRUMENT_DETAIL_NULLS], ids=["values", "nulls"]
)
def test_instrument_detail_strict_without_divergence(
    caplog: pytest.LogCaptureFixture, payload: dict[str, Any]
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        detail = models.InstrumentDetail.from_api(payload)
    assert _divergences(caplog) == []
    if payload is INSTRUMENT_DETAIL:
        _assert_instrument(detail)
    else:
        assert all(getattr(detail, n) is None for n in _NEW_INSTRUMENT_FIELDS)


@pytest.mark.usefixtures("strict")
def test_positions_strict_without_divergence(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        positions = [models.Position.from_api(p) for p in POSITIONS]
    assert _divergences(caplog) == []
    _assert_positions(positions)


@pytest.mark.usefixtures("strict")
def test_position_without_instrument_is_empty_model_not_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        pos = models.Position.from_api(POSITION_WITHOUT_INSTRUMENT)
    assert _divergences(caplog) == []
    assert pos.instrument is not None
    assert isinstance(pos.instrument, models.PositionInstrument)
    assert not pos.instrument
    assert pos.instrument.settlType is None
    assert pos.originalBuySize is None


@pytest.mark.usefixtures("strict")
def test_detailed_position_strict_without_divergence(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = models.DetailedPosition.from_api(DETAILED_POSITION)
    assert _divergences(caplog) == []
    _assert_detailed(obj)


def test_string_last_calculation_is_one_type_divergence(caplog: pytest.LogCaptureFixture) -> None:
    """OZZ-3b pin: the declaration is ``int``; a string is reported, not accepted."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        models.DetailedPosition.from_api({"report": {}, "lastCalculation": "4102444800000"})
    records = _divergences(caplog)
    assert len(records) == 1
    assert getattr(records[0], "field_path", None) == ".lastCalculation"
    assert getattr(records[0], "divergence", None) == "type"


@pytest.mark.usefixtures("strict")
def test_string_last_calculation_is_fatal_under_strict() -> None:
    with pytest.raises(MatrizDecodeError):
        models.DetailedPosition.from_api({"report": {}, "lastCalculation": "4102444800000"})


# ----------------------------------------------------------------------
# HTTP surfaces: sync module, Client, aio module, AsyncClient (strict)
# ----------------------------------------------------------------------


def _mock_all(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=_DETAILS_URL,
        method="GET",
        json={"status": "OK", "instruments": [INSTRUMENT_DETAIL, INSTRUMENT_DETAIL_NULLS]},
    )
    httpx_mock.add_response(
        url=_DETAIL_URL, method="GET", json={"status": "OK", "instrument": INSTRUMENT_DETAIL}
    )
    httpx_mock.add_response(
        url=_POSITIONS_URL,
        method="GET",
        json={"status": "OK", "positions": [*POSITIONS, POSITION_WITHOUT_INSTRUMENT]},
    )
    httpx_mock.add_response(
        url=_DETAILED_URL,
        method="GET",
        json={"status": "OK", "detailedPosition": DETAILED_POSITION},
    )


def _check_all(
    details: list[models.InstrumentDetail],
    detail: models.InstrumentDetail,
    positions: list[models.Position],
    detailed: models.DetailedPosition,
) -> None:
    assert len(details) == 2
    _assert_instrument(details[0])
    assert details[1].settlType is None
    _assert_instrument(detail)
    _assert_positions(positions[:2])
    assert not positions[2].instrument
    assert isinstance(positions[2].instrument, models.PositionInstrument)
    _assert_detailed(detailed)


def test_sync_module_strict(httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture) -> None:
    _mock_all(httpx_mock)
    matriz_client.configure(strict_decode=True)
    try:
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            result = (
                matriz_client.get_instruments_details(),
                matriz_client.get_instrument_detail("TEST - SYM - 24hs"),
                matriz_client.get_positions(_ACCOUNT),
                matriz_client.get_detailed_positions(_ACCOUNT),
            )
    finally:
        matriz_client.configure(strict_decode=False)
    _check_all(*result)
    assert _divergences(caplog) == []


def test_sync_client_strict(httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture) -> None:
    _mock_all(httpx_mock)
    with (
        matriz_client.Client(
            base_url=_BASE,
            username="test-user",
            password="test-pass",
            token="test-token",
            token_expires_at=9_999_999_999.0,
            strict_decode=True,
        ) as client,
        caplog.at_level(logging.DEBUG, logger="matriz_client"),
    ):
        result = (
            client.get_instruments_details(),
            client.get_instrument_detail("TEST - SYM - 24hs"),
            client.get_positions(_ACCOUNT),
            client.get_detailed_positions(_ACCOUNT),
        )
    _check_all(*result)
    assert _divergences(caplog) == []


async def test_async_module_strict(httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture) -> None:
    _mock_all(httpx_mock)
    aio.configure(strict_decode=True)
    try:
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            result = (
                await aio.get_instruments_details(),
                await aio.get_instrument_detail("TEST - SYM - 24hs"),
                await aio.get_positions(_ACCOUNT),
                await aio.get_detailed_positions(_ACCOUNT),
            )
    finally:
        aio.configure(strict_decode=False)
    _check_all(*result)
    assert _divergences(caplog) == []


async def test_async_client_strict(httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture) -> None:
    _mock_all(httpx_mock)
    async with matriz_client.AsyncClient(
        base_url=_BASE,
        username="test-user",
        password="test-pass",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    ) as client:
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            result = (
                await client.get_instruments_details(),
                await client.get_instrument_detail("TEST - SYM - 24hs"),
                await client.get_positions(_ACCOUNT),
                await client.get_detailed_positions(_ACCOUNT),
            )
    _check_all(*result)
    assert _divergences(caplog) == []
