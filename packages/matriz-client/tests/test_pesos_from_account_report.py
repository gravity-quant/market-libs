"""Tests for ``Pesos.from_account_report`` (matriz-client 0.5.2, quick 261228-nx0).

The Risk API answers 429 to two back-to-back ``accountReport`` calls, so a
caller that needs both the report and the pesos should be able to derive
:class:`Pesos` from the :class:`AccountReport` it already has, with no HTTP.

``Pesos.from_account_report`` must give the same result as ``get_pesos`` for the
same payload under rules 1-4 of ``261228-m19-REQUEST.md`` (same exception type
and message under rule 4), on the sync module and ``matriz_client.aio``, and must
make no HTTP call. Fake values only: no real account, no ``.env``, no live calls.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

import matriz_client
from matriz_client import _core, aio
from matriz_client.exceptions import PrimaryAPIError
from matriz_client.models import AccountReport, Pesos

_BASE = "https://api.test"
_ACCOUNT = "TEST-ACC-1"
_URL = f"{_BASE}/rest/risk/accountReport/{_ACCOUNT}"

_T0 = 276915.84
_T1 = 250000.5


# ----------------------------------------------------------------------
# Fixture builders (same shapes as test_get_pesos.py)
# ----------------------------------------------------------------------


def _term(ars_available: float | None, *, with_ars: bool = True, settle: int = 0) -> dict[str, Any]:
    balances: dict[str, Any] = {"USD D": {"consumed": 0.0, "available": 444.58}}
    if with_ars:
        balances["ARS"] = {"consumed": 140.0, "available": ars_available}
    return {
        "currencyBalance": {"detailedCurrencyBalance": balances},
        "settlementDate": 1798426800000 + settle,
    }


def _envelope(terms: dict[str, Any], *, account_name: str = _ACCOUNT) -> dict[str, Any]:
    return {
        "status": "OK",
        "accountData": {
            "accountName": account_name,
            "currentCash": 1016417.96,
            "detailedAccountReports": terms,
        },
    }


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
    "int_amounts": ({"0": _term(1000), "1": _term(2000, settle=1)}, (1000.0, 2000.0)),
}

_ERR_CASES: dict[str, dict[str, Any]] = {
    "rule4_no_term_0": {"1": _term(_T1, settle=1)},
    "rule4_no_terms_at_all": {},
    "rule4_term_0_without_ars": {"0": _term(None, with_ars=False)},
    "rule4_term_0_ars_available_null": {"0": _term(None)},
    "rule4_term_0_without_currency_balance": {"0": {"settlementDate": 1798426800000}},
    "rule4_term_0_text_amount": {
        "0": {"currencyBalance": {"detailedCurrencyBalance": {"ARS": {"available": "1.5"}}}}
    },
    "rule4_term_0_bool_amount": {
        "0": {"currencyBalance": {"detailedCurrencyBalance": {"ARS": {"available": True}}}}
    },
}


def _report(terms: dict[str, Any], *, account_name: str = _ACCOUNT) -> AccountReport:
    return AccountReport.from_api(_envelope(terms, account_name=account_name)["accountData"])


# ----------------------------------------------------------------------
# Rules 1-3: equal to get_pesos on the same payload (sync + aio)
# ----------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(_OK_CASES))
def test_from_account_report_equals_sync_get_pesos(httpx_mock: HTTPXMock, case: str) -> None:
    terms, (t0, t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    expected = matriz_client.get_pesos(_ACCOUNT)
    pesos = Pesos.from_account_report(_report(terms), _ACCOUNT)
    assert pesos == expected == Pesos(t0=t0, t1=t1)
    assert isinstance(pesos.t0, float)
    assert isinstance(pesos.t1, float)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("case", sorted(_OK_CASES))
async def test_from_account_report_equals_async_get_pesos(httpx_mock: HTTPXMock, case: str) -> None:
    terms, (t0, t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    expected = await aio.get_pesos(_ACCOUNT)
    pesos = Pesos.from_account_report(_report(terms), _ACCOUNT)
    assert pesos == expected == Pesos(t0=t0, t1=t1)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("case", sorted(_OK_CASES))
def test_from_account_report_from_typed_report(httpx_mock: HTTPXMock, case: str) -> None:
    """The intended use: one ``get_account_report`` call, pesos derived from it."""
    terms, (t0, t1) = _OK_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    report = matriz_client.get_account_report(_ACCOUNT)
    assert Pesos.from_account_report(report) == Pesos(t0=t0, t1=t1)
    assert len(httpx_mock.get_requests()) == 1


# ----------------------------------------------------------------------
# Rule 4: same exception type and message as get_pesos
# ----------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(_ERR_CASES))
def test_from_account_report_raises_like_sync_get_pesos(httpx_mock: HTTPXMock, case: str) -> None:
    terms = _ERR_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    with pytest.raises(PrimaryAPIError) as http_exc:
        matriz_client.get_pesos(_ACCOUNT)
    with pytest.raises(PrimaryAPIError) as pure_exc:
        Pesos.from_account_report(_report(terms), _ACCOUNT)
    assert type(pure_exc.value) is type(http_exc.value)
    assert str(pure_exc.value) == str(http_exc.value)
    assert pure_exc.value.status == "ERROR"
    assert _ACCOUNT in str(pure_exc.value)


@pytest.mark.parametrize("case", sorted(_ERR_CASES))
async def test_from_account_report_raises_like_async_get_pesos(
    httpx_mock: HTTPXMock, case: str
) -> None:
    terms = _ERR_CASES[case]
    httpx_mock.add_response(url=_URL, method="GET", json=_envelope(terms))
    with pytest.raises(PrimaryAPIError) as http_exc:
        await aio.get_pesos(_ACCOUNT)
    with pytest.raises(PrimaryAPIError) as pure_exc:
        Pesos.from_account_report(_report(terms), _ACCOUNT)
    assert type(pure_exc.value) is type(http_exc.value)
    assert str(pure_exc.value) == str(http_exc.value)


@pytest.mark.parametrize("case", sorted(_ERR_CASES))
def test_from_account_report_without_account_id_names_account_name(case: str) -> None:
    terms = _ERR_CASES[case]
    with pytest.raises(PrimaryAPIError) as with_id:
        Pesos.from_account_report(_report(terms, account_name="OTHER-ACC"), "OTHER-ACC")
    with pytest.raises(PrimaryAPIError) as without_id:
        Pesos.from_account_report(_report(terms, account_name="OTHER-ACC"))
    assert "OTHER-ACC" in str(without_id.value)
    assert str(without_id.value) == str(with_id.value)


def test_core_delegate_matches_classmethod() -> None:
    report = _report({"0": _term(_T0), "1": _term(_T1, settle=1)})
    assert _core.pesos_from_account_report(report, _ACCOUNT) == Pesos.from_account_report(
        report, _ACCOUNT
    )


# ----------------------------------------------------------------------
# Pure: no HTTP, no logging; get_pesos unchanged
# ----------------------------------------------------------------------


def test_from_account_report_makes_no_http_call_and_logs_nothing(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    report = _report({"0": _term(_T0), "1": _term(_T1, settle=1)})
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        pesos = Pesos.from_account_report(report)
        with pytest.raises(PrimaryAPIError):
            Pesos.from_account_report(_report({}))
    assert pesos == Pesos(t0=_T0, t1=_T1)
    assert httpx_mock.get_requests() == []
    assert caplog.records == []


def test_get_pesos_signature_unchanged() -> None:
    expected = "(account_id: 'str') -> 'Pesos'"
    assert str(inspect.signature(matriz_client.get_pesos)) == expected
    assert str(inspect.signature(aio.get_pesos)) == expected


def test_from_account_report_is_public_classmethod() -> None:
    assert matriz_client.Pesos.from_account_report is not None
    sig = inspect.signature(Pesos.from_account_report)
    assert list(sig.parameters) == ["report", "account_id"]
    assert sig.parameters["account_id"].default is None
