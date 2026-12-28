"""Tests for ``get_pesos(account_id) -> Pesos`` (matriz-client 0.5.1, quick 261228-m19).

Covers rules 1-6 and the test list of ``261228-m19-REQUEST.md``:

1. Terms "0" and "1" present -> ``t0``/``t1`` from each.
2. Term "1" absent (closed market) -> ``t1 == t0``, no error, no warning.
3. Term "1" present without ``currencyBalance`` / without ``"ARS"`` -> ``t1 == t0``.
4. Term "0" absent, or term "0" without an ARS amount -> ``PrimaryAPIError``
   naming the account and what was missing (never 0 / None).
5. Network / auth / HTTP / ``status: ERROR`` errors propagate like
   ``get_account_report``.
6. ``currentCash`` / ``availableToOperate`` are never used.

Every HTTP case runs on the sync module function, ``matriz_client.aio``, and the
``Client`` / ``AsyncClient`` instances, and asserts exactly ONE request. Fake
values only: no real account, no ``.env``, no live calls.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

import matriz_client
from matriz_client import _core, aio
from matriz_client.exceptions import AuthenticationError, PrimaryAPIError
from matriz_client.models import AccountReport, Pesos

_BASE = "https://api.test"
_ACCOUNT = "TEST-ACC-1"
_URL = f"{_BASE}/rest/risk/accountReport/{_ACCOUNT}"
_MESSAGE = "decode divergence"

_T0 = 276915.84
_T1 = 250000.5


# ----------------------------------------------------------------------
# Fixture builders
# ----------------------------------------------------------------------


def _term(ars_available: float | None, *, with_ars: bool = True, settle: int = 0) -> dict[str, Any]:
    """One ``detailedAccountReports`` entry with ARS (optional) and ``USD D``."""
    balances: dict[str, Any] = {"USD D": {"consumed": 0.0, "available": 444.58}}
    if with_ars:
        balances["ARS"] = {"consumed": 140.0, "available": ars_available}
    return {
        "currencyBalance": {"detailedCurrencyBalance": balances},
        "settlementDate": 1798426800000 + settle,
    }


def _envelope(terms: dict[str, Any], **extra: Any) -> dict[str, Any]:
    account_data: dict[str, Any] = {
        "accountName": _ACCOUNT,
        "currentCash": 1016417.96,
        "detailedAccountReports": terms,
    }
    account_data.update(extra)
    return {"status": "OK", "accountData": account_data}


#: name -> (terms, expected (t0, t1)) for every NON-raising shape.
_OK_CASES: dict[str, tuple[dict[str, Any], tuple[float, float]]] = {
    "rule1_both_terms": ({"0": _term(_T0), "1": _term(_T1, settle=1)}, (_T0, _T1)),
    "rule2_only_term_0": ({"0": _term(_T0)}, (_T0, _T0)),
    "rule3_term_1_without_ars": (
        {"0": _term(_T0), "1": _term(None, with_ars=False, settle=1)},
        (_T0, _T0),
    ),
    "rule3_term_1_without_currency_balance": (
        {"0": _term(_T0), "1": {"settlementDate": 1798513200000}},
        (_T0, _T0),
    ),
    "rule3_term_1_currency_balance_null": (
        {"0": _term(_T0), "1": {"currencyBalance": None, "settlementDate": 1798513200000}},
        (_T0, _T0),
    ),
    "rule3_term_1_ars_available_null": (
        {"0": _term(_T0), "1": _term(None, settle=1)},
        (_T0, _T0),
    ),
}

#: name -> (terms, regex the error message must match).
_ERR_CASES: dict[str, tuple[dict[str, Any], str]] = {
    "rule4_no_term_0": ({"1": _term(_T1, settle=1)}, rf"{_ACCOUNT}.*'0'"),
    "rule4_no_terms_at_all": ({}, rf"{_ACCOUNT}.*'0'"),
    "rule4_term_0_without_ars": ({"0": _term(None, with_ars=False)}, rf"{_ACCOUNT}.*ARS"),
    "rule4_term_0_ars_available_null": ({"0": _term(None)}, rf"{_ACCOUNT}.*ARS"),
    "rule4_term_0_without_currency_balance": (
        {"0": {"settlementDate": 1798426800000}},
        rf"{_ACCOUNT}.*ARS",
    ),
}


# ----------------------------------------------------------------------
# Surfaces: module function, aio module function, Client, AsyncClient
# ----------------------------------------------------------------------


def _sync_module(account: str) -> Pesos:
    return matriz_client.get_pesos(account)


def _sync_client(account: str) -> Pesos:
    with matriz_client.Client(base_url=_BASE, username="test-user", password="test-pass") as client:
        return client.get_pesos(account)


async def _async_module(account: str) -> Pesos:
    return await aio.get_pesos(account)


async def _async_client(account: str) -> Pesos:
    async with matriz_client.AsyncClient(
        base_url=_BASE, username="test-user", password="test-pass"
    ) as client:
        return await client.get_pesos(account)


_SYNC_SURFACES: dict[str, Callable[[str], Pesos]] = {
    "module": _sync_module,
    "client": _sync_client,
}
_ASYNC_SURFACES: dict[str, Callable[[str], Awaitable[Pesos]]] = {
    "module": _async_module,
    "client": _async_client,
}


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def _divergences(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == _MESSAGE]


def _assert_one_request(httpx_mock: HTTPXMock) -> None:
    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    assert str(requests[0].url) == _URL
    assert requests[0].method == "GET"


# ----------------------------------------------------------------------
# Pure extractor (no HTTP)
# ----------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(_OK_CASES))
def test_pesos_from_account_report_ok(case: str) -> None:
    terms, (t0, t1) = _OK_CASES[case]
    report = AccountReport.from_api(_envelope(terms)["accountData"])
    pesos = _core.pesos_from_account_report(report, _ACCOUNT)
    assert pesos == Pesos(t0=t0, t1=t1)


@pytest.mark.parametrize("case", sorted(_ERR_CASES))
def test_pesos_from_account_report_raises(case: str) -> None:
    terms, pattern = _ERR_CASES[case]
    report = AccountReport.from_api(_envelope(terms)["accountData"])
    with pytest.raises(PrimaryAPIError, match=pattern):
        _core.pesos_from_account_report(report, _ACCOUNT)


@pytest.mark.parametrize("bad", ["276915.84", True, [1.0], {"x": 1}])
def test_pesos_from_account_report_rejects_non_numeric_t0(bad: Any) -> None:
    """T-m19-01: only int/float (non-bool) amounts are accepted, never coerced."""
    terms = {"0": {"currencyBalance": {"detailedCurrencyBalance": {"ARS": {"available": bad}}}}}
    report = AccountReport.from_api(_envelope(terms)["accountData"])
    with pytest.raises(PrimaryAPIError, match=_ACCOUNT):
        _core.pesos_from_account_report(report, _ACCOUNT)


def test_pesos_from_account_report_int_amount_is_float() -> None:
    report = AccountReport.from_api(
        _envelope({"0": _term(1000), "1": _term(2000, settle=1)})["accountData"]
    )
    pesos = _core.pesos_from_account_report(report, _ACCOUNT)
    assert pesos == Pesos(t0=1000.0, t1=2000.0)
    assert isinstance(pesos.t0, float)
    assert isinstance(pesos.t1, float)


def test_pesos_is_frozen_float_model() -> None:
    pesos = Pesos(t0=1.5, t1=2.5)
    with pytest.raises(dataclasses.FrozenInstanceError):
        pesos.t0 = 3.0  # type: ignore[misc]
    assert [f.name for f in dataclasses.fields(Pesos)] == ["t0", "t1"]


# ----------------------------------------------------------------------
# Rules 1-3: sync + async, one HTTP call, no WARNING+ records
# ----------------------------------------------------------------------


@pytest.mark.parametrize("surface", sorted(_SYNC_SURFACES))
@pytest.mark.parametrize("case", sorted(_OK_CASES))
def test_get_pesos_sync_ok(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, case: str, surface: str
) -> None:
    terms, (t0, t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        pesos = _SYNC_SURFACES[surface](_ACCOUNT)
    assert isinstance(pesos, Pesos)
    assert pesos == Pesos(t0=t0, t1=t1)
    assert isinstance(pesos.t0, float)
    assert isinstance(pesos.t1, float)
    assert _warnings(caplog) == []
    assert _divergences(caplog) == []
    _assert_one_request(httpx_mock)


@pytest.mark.parametrize("surface", sorted(_ASYNC_SURFACES))
@pytest.mark.parametrize("case", sorted(_OK_CASES))
async def test_get_pesos_async_ok(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, case: str, surface: str
) -> None:
    terms, (t0, t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        pesos = await _ASYNC_SURFACES[surface](_ACCOUNT)
    assert isinstance(pesos, Pesos)
    assert pesos == Pesos(t0=t0, t1=t1)
    assert isinstance(pesos.t0, float)
    assert isinstance(pesos.t1, float)
    assert _warnings(caplog) == []
    assert _divergences(caplog) == []
    _assert_one_request(httpx_mock)


def test_get_pesos_sync_result_is_frozen(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope({"0": _term(_T0)}))
    pesos = matriz_client.get_pesos(_ACCOUNT)
    with pytest.raises(dataclasses.FrozenInstanceError):
        pesos.t1 = 0.0  # type: ignore[misc]


async def test_get_pesos_async_result_is_frozen(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope({"0": _term(_T0)}))
    pesos = await aio.get_pesos(_ACCOUNT)
    with pytest.raises(dataclasses.FrozenInstanceError):
        pesos.t1 = 0.0  # type: ignore[misc]


_SILENT_FALLBACK_CASES = sorted(c for c in _OK_CASES if not c.startswith("rule1"))


@pytest.mark.parametrize("case", _SILENT_FALLBACK_CASES)
def test_get_pesos_sync_fallback_silent_under_strict_decode(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    terms, (t0, _t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    matriz_client.configure(strict_decode=True)
    try:
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            pesos = matriz_client.get_pesos(_ACCOUNT)
    finally:
        matriz_client.configure(strict_decode=False)
    assert pesos == Pesos(t0=t0, t1=t0)
    assert _warnings(caplog) == []
    _assert_one_request(httpx_mock)


@pytest.mark.parametrize("case", _SILENT_FALLBACK_CASES)
async def test_get_pesos_async_fallback_silent_under_strict_decode(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    terms, (t0, _t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    aio.configure(strict_decode=True)
    try:
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            pesos = await aio.get_pesos(_ACCOUNT)
    finally:
        aio.configure(strict_decode=False)
    assert pesos == Pesos(t0=t0, t1=t0)
    assert _warnings(caplog) == []
    _assert_one_request(httpx_mock)


# ----------------------------------------------------------------------
# Rule 4: missing term "0" / ARS -> PrimaryAPIError naming the account
# ----------------------------------------------------------------------


@pytest.mark.parametrize("surface", sorted(_SYNC_SURFACES))
@pytest.mark.parametrize("case", sorted(_ERR_CASES))
def test_get_pesos_sync_raises(httpx_mock: HTTPXMock, case: str, surface: str) -> None:
    terms, pattern = _ERR_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    with pytest.raises(PrimaryAPIError, match=pattern) as excinfo:
        _SYNC_SURFACES[surface](_ACCOUNT)
    assert not isinstance(excinfo.value, AuthenticationError)
    assert excinfo.value.status == "ERROR"
    _assert_one_request(httpx_mock)


@pytest.mark.parametrize("surface", sorted(_ASYNC_SURFACES))
@pytest.mark.parametrize("case", sorted(_ERR_CASES))
async def test_get_pesos_async_raises(httpx_mock: HTTPXMock, case: str, surface: str) -> None:
    terms, pattern = _ERR_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    with pytest.raises(PrimaryAPIError, match=pattern) as excinfo:
        await _ASYNC_SURFACES[surface](_ACCOUNT)
    assert not isinstance(excinfo.value, AuthenticationError)
    assert excinfo.value.status == "ERROR"
    _assert_one_request(httpx_mock)


# ----------------------------------------------------------------------
# Rule 5: HTTP / auth / application errors propagate like get_account_report
# ----------------------------------------------------------------------

_HTTP_ERRORS: dict[str, tuple[dict[str, Any], type[PrimaryAPIError], str | None]] = {
    "http_400": ({"status_code": 400, "json": {"status": "ERROR"}}, PrimaryAPIError, None),
    "http_401": ({"status_code": 401, "json": {}}, AuthenticationError, None),
    "status_error": (
        {"json": {"status": "ERROR", "description": "boom"}},
        PrimaryAPIError,
        "boom",
    ),
    "no_account_data": ({"json": {"status": "OK"}}, PrimaryAPIError, None),
}


def _same_error(pesos_exc: BaseException, report_exc: BaseException) -> None:
    """Same type and message; only the logged ``endpoint=`` name may differ."""
    assert type(pesos_exc) is type(report_exc)
    assert str(pesos_exc).replace("endpoint=get_pesos", "endpoint=get_account_report") == str(
        report_exc
    )


@pytest.mark.parametrize("case", sorted(_HTTP_ERRORS))
def test_get_pesos_sync_propagates_errors_like_account_report(
    httpx_mock: HTTPXMock, case: str
) -> None:
    kwargs, exc_type, description = _HTTP_ERRORS[case]
    httpx_mock.add_response(url=_URL, method="GET", **kwargs)
    httpx_mock.add_response(url=_URL, method="GET", **kwargs)
    with pytest.raises(exc_type) as pesos_exc:
        matriz_client.get_pesos(_ACCOUNT)
    with pytest.raises(exc_type) as report_exc:
        matriz_client.get_account_report(_ACCOUNT)
    _same_error(pesos_exc.value, report_exc.value)
    if description is not None:
        assert pesos_exc.value.description == description
    assert len(httpx_mock.get_requests()) == 2


@pytest.mark.parametrize("case", sorted(_HTTP_ERRORS))
async def test_get_pesos_async_propagates_errors_like_account_report(
    httpx_mock: HTTPXMock, case: str
) -> None:
    kwargs, exc_type, description = _HTTP_ERRORS[case]
    httpx_mock.add_response(url=_URL, method="GET", **kwargs)
    httpx_mock.add_response(url=_URL, method="GET", **kwargs)
    with pytest.raises(exc_type) as pesos_exc:
        await aio.get_pesos(_ACCOUNT)
    with pytest.raises(exc_type) as report_exc:
        await aio.get_account_report(_ACCOUNT)
    _same_error(pesos_exc.value, report_exc.value)
    if description is not None:
        assert pesos_exc.value.description == description
    assert len(httpx_mock.get_requests()) == 2


# ----------------------------------------------------------------------
# Rule 6 + no decode divergence on the live shape
# ----------------------------------------------------------------------

#: The live shape of the requirement (both terms, ARS + USD D, settlementDate,
#: currentCash), plus an ``availableToOperate`` whose cash differs from ARS.
_LIVE_SHAPE: dict[str, Any] = _envelope(
    {
        "0": {
            **_term(_T0),
            "availableToOperate": {"cash": {"totalCash": 999.0, "detailedCash": {"ARS": 1.0}}},
        },
        "1": _term(_T1, settle=86400000),
    }
)


def _assert_live_result(pesos: Pesos, caplog: pytest.LogCaptureFixture) -> None:
    assert pesos == Pesos(t0=_T0, t1=_T1)
    assert 1016417.96 not in (pesos.t0, pesos.t1)
    assert 999.0 not in (pesos.t0, pesos.t1)
    assert _divergences(caplog) == []
    assert not [r for r in caplog.records if "currencyBalance" in r.getMessage()]
    assert _warnings(caplog) == []


def test_get_pesos_sync_live_shape_ignores_cash_and_has_no_divergence(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(url=_URL, method="GET", json=_LIVE_SHAPE)
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        pesos = matriz_client.get_pesos(_ACCOUNT)
    _assert_live_result(pesos, caplog)
    _assert_one_request(httpx_mock)


async def test_get_pesos_async_live_shape_ignores_cash_and_has_no_divergence(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(url=_URL, method="GET", json=_LIVE_SHAPE)
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        pesos = await aio.get_pesos(_ACCOUNT)
    _assert_live_result(pesos, caplog)
    _assert_one_request(httpx_mock)


def test_get_pesos_exported() -> None:
    assert "get_pesos" in matriz_client.__all__
    assert "Pesos" in matriz_client.__all__
    assert matriz_client.Pesos is Pesos
    assert callable(matriz_client.Client.get_pesos)
    assert callable(matriz_client.AsyncClient.get_pesos)
