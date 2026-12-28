"""Unit tests for ``matriz_client._core``.

Phase 7 Plan 05 — CR-03 cierre (body-consume-then-raise) + envelope shape +
risk probes + auth-flow primitives. El test crítico es
``test_parse_envelope_consumes_body_before_raise`` (D-06 / Pitfall 3): si el
parser intentara ``raise_for_response`` antes de ``resp.read()``, futuro
``httpx.Client(http2=True)`` introduciría stream leaks en el connection pool.

NO importa de ``matriz_client.client`` ni ``matriz_client.aio`` — solo
``matriz_client._core``, ``matriz_client._state``, ``matriz_client.exceptions``.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from matriz_client import _core
from matriz_client._state import _ClientState
from matriz_client.exceptions import AuthenticationError, PrimaryAPIError


def _make_response(
    *,
    status_code: int = 200,
    json_body: Any | None = None,
    headers: dict[str, str] | None = None,
    text: str | None = None,
    url: str = "https://api.test/x",
) -> httpx.Response:
    """Construye un ``httpx.Response`` reproducible para tests unitarios.

    Usa el constructor directo (sin servidor) para que podamos manipular el
    ciclo de vida del body (closed/streamed/etc.) en ``test_parse_envelope_*``.
    El ``request`` queda asociado para que ``raise_for_status`` no falle con
    ``RuntimeError`` cuando los tests ejercitan códigos 4xx/5xx.
    """
    request = httpx.Request("GET", url)
    if text is not None:
        return httpx.Response(
            status_code=status_code,
            headers=headers or {},
            text=text,
            request=request,
        )
    return httpx.Response(
        status_code=status_code,
        headers=headers or {},
        json=json_body if json_body is not None else {},
        request=request,
    )


# ----------------------------------------------------------------------
# CR-03 CRITICAL guard — body MUST be consumed before any raise
# ----------------------------------------------------------------------


def test_parse_envelope_consumes_body_before_raise() -> None:
    """CR-03 guard (Pitfall 3 / D-06): body se consume ANTES del raise.

    Si ``parse_envelope_response`` raise un ``PrimaryAPIError`` por
    ``status == "ERROR"``, el body DEBE estar buffered en memoria (i.e.
    ``resp.read()`` ya se ejecutó). Sin esto, un futuro
    ``httpx.Client(http2=True)`` deja streams abiertos hasta GC del response
    object, agotando el connection pool.

    Verificación: tras el raise, ``resp.content`` (el buffer interno) está
    accesible sin lanzar ``ResponseNotRead`` — proof de que ``resp.read()``
    corrió. Sin la fix CR-03, ``resp.content`` levantaría ``ResponseNotRead``
    cuando el response viene en streaming mode (httpx default para responses
    sin ``content=...`` pre-cargado).
    """
    # Response con status=ERROR en el envelope body (200 OK HTTP, pero
    # status="ERROR" en el JSON — caso real Primary API).
    resp = _make_response(
        status_code=200,
        json_body={"status": "ERROR", "description": "boom", "message": "bad"},
    )

    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_envelope_response(resp, "/x")

    # CRITICAL: tras el raise, el body debe estar buffered (no ResponseNotRead).
    # `resp.content` lanza httpx.ResponseNotRead si nunca se llamó resp.read().
    # Si el orden CR-03 estuviera mal (raise antes de read), este access
    # explotaría con ResponseNotRead.
    assert resp.content is not None
    assert b"boom" in resp.content  # body presente en buffer
    # Y el exception es el esperado:
    assert exc_info.value.description == "boom"
    assert exc_info.value.api_message == "bad"


def test_parse_envelope_response_returns_dict_on_success() -> None:
    """Happy path: status OK + body dict → retorna el dict."""
    resp = _make_response(json_body={"status": "OK", "segments": [{"x": 1}]})
    data = _core.parse_envelope_response(resp, "/rest/segment/all")
    assert data["status"] == "OK"
    assert data["segments"] == [{"x": 1}]


def test_parse_envelope_response_raises_on_non_dict_root() -> None:
    """Shape check: body NO es dict → PrimaryAPIError tipado."""
    resp = _make_response(json_body=[1, 2, 3])
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_envelope_response(resp, "/oops")
    assert "expected JSON object body" in (exc_info.value.description or "")
    assert "list" in (exc_info.value.description or "")


def test_parse_envelope_response_raises_on_status_error() -> None:
    """``status == "ERROR"`` → ``PrimaryAPIError`` con description + message."""
    resp = _make_response(
        json_body={"status": "ERROR", "description": "bad symbol", "message": "x"}
    )
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_envelope_response(resp, "/x")
    assert exc_info.value.description == "bad symbol"
    assert exc_info.value.api_message == "x"


def test_parse_envelope_response_raises_on_http_error_status() -> None:
    """HTTP 5xx → ``PrimaryAPIError`` via raise_for_response (WR-08 Phase 8 review).

    Previously this returned stdlib ``httpx.HTTPStatusError``; the WR-08 fix
    maps 4xx/5xx to typed ``PrimaryAPIError`` (mirror iol/higyrus) so callers
    can ``except MatrizClientError:`` to catch all matriz failures.
    """
    resp = _make_response(status_code=500, json_body={"status": "ERROR"})
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_envelope_response(resp, "/x")
    assert "HTTP 500" in (exc_info.value.description or "")


def test_raise_for_response_maps_401_to_authentication_error() -> None:
    """WR-08: 401/403 → ``AuthenticationError`` (PrimaryAPIError subclass)."""
    resp = _make_response(status_code=401, json_body={})
    with pytest.raises(AuthenticationError):
        _core.raise_for_response(resp)


def test_raise_for_response_maps_403_to_authentication_error() -> None:
    """WR-08: 403 → ``AuthenticationError`` (same as 401)."""
    resp = _make_response(status_code=403, json_body={})
    with pytest.raises(AuthenticationError):
        _core.raise_for_response(resp)


def test_raise_for_response_maps_500_to_primary_api_error() -> None:
    """WR-08: 5xx → ``PrimaryAPIError``."""
    resp = _make_response(status_code=503, json_body={})
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.raise_for_response(resp)
    assert "HTTP 503" in (exc_info.value.description or "")


def test_raise_for_response_noop_on_2xx() -> None:
    """WR-08: 2xx returns without raising — consistent with iol/higyrus."""
    resp = _make_response(status_code=200, json_body={"ok": True})
    _core.raise_for_response(resp)  # no raise


# ----------------------------------------------------------------------
# unwrap helper
# ----------------------------------------------------------------------


def test_unwrap_raises_on_missing_key() -> None:
    """Envelope key ausente → ``PrimaryAPIError`` tipado (D-MATZ-9)."""
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.unwrap({"some_other_key": []}, "segments", "/rest/segment/all")
    assert "missing envelope key 'segments'" in (exc_info.value.description or "")


def test_unwrap_failure_names_the_keys_the_body_actually_carried() -> None:
    """WR-05: el mensaje trae el key set observado, o la corrida no se auto-diagnostica.

    ``strict-unwrap`` (37-01, D-03) se apoya ENTERAMENTE en el vendor doc: los
    dos endpoints Risk no tienen ninguna captura viva en el repo y no puede
    producirse ninguna mientras ``LIVE-MATZ-33`` esté en pie. Si el nombre real
    de la key fuera otro, el key set observado es el único dato que distingue
    "el vendor usa otra key" de "el vendor cambió la forma" — y sin él la primera
    corrida en vivo sólo dice que algo falló.

    Ordenado: un mensaje reproducible es lo que permite dedupear findings.
    """
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.unwrap(
            {"status": "OK", "detailedPositionData": {}},
            "detailedPosition",
            "/rest/risk/detailedPosition/REM7374",
        )
    description = exc_info.value.description or ""
    assert "body carried: ['detailedPositionData', 'status']" in description


def test_unwrap_raises_on_a_null_envelope_value() -> None:
    """WR-05: ``null`` es una violación de forma igual que una key ausente.

    ``{"status":"OK","detailedPosition": null}`` pasaba el guard y producía un
    modelo all-defaults en silencio — reintroduciendo el modo de falla exacto que
    ``strict-unwrap`` se adoptó para eliminar ("la cuenta no tiene nada"). Para
    los envelopes de lista tampoco era benigno: reventaba con un ``TypeError``
    crudo en la comprehension del caller, fuera del contrato de excepciones
    tipadas (D-MATZ-9). Las dos disposiciones convergen en la misma respuesta.

    El mensaje es DISTINTO del de la key ausente a propósito: en un log en vivo
    "ausente" y "presente pero null" apuntan a causas distintas del vendor.
    """
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.unwrap(
            {"status": "OK", "detailedPosition": None},
            "detailedPosition",
            "/rest/risk/detailedPosition/REM7374",
        )
    description = exc_info.value.description or ""
    assert "envelope key 'detailedPosition' is null" in description
    assert "missing envelope key" not in description


def test_unwrap_returns_value_when_key_present() -> None:
    """Envelope key presente → retorna el value."""
    value = _core.unwrap({"segments": [{"x": 1}]}, "segments", "/rest/segment/all")
    assert value == [{"x": 1}]


def test_unwrap_does_not_reject_a_falsy_but_present_value() -> None:
    """Cota superior de la guarda de ``null``: vacío NO es lo mismo que ausente.

    Una lista vacía es una respuesta perfectamente bien formada ("la cuenta no
    tiene posiciones"), y un ``{}`` también. Sólo ``None`` — la ausencia de
    payload bajo una key presente — es la violación de forma.
    """
    assert _core.unwrap({"positions": []}, "positions", "/p") == []
    assert _core.unwrap({"order": {}}, "order", "/p") == {}
    assert _core.unwrap({"n": 0}, "n", "/p") == 0


# ----------------------------------------------------------------------
# Auth-flow primitives
# ----------------------------------------------------------------------


def test_build_login_request_includes_username_password_headers() -> None:
    """``build_login_request`` emite RequestSpec POST con headers de creds."""
    state = _ClientState()
    state.username = "u"
    state.password = "p"
    spec = _core.build_login_request(state)
    assert spec.method == "POST"
    assert spec.path == "/auth/getToken"
    assert spec.headers == {"X-Username": "u", "X-Password": "p"}
    assert spec.auth_basic is None
    assert spec.params is None


def test_build_login_request_raises_on_empty_credentials() -> None:
    """``build_login_request`` con creds vacías → ``AuthenticationError`` antes de I/O."""
    state = _ClientState()
    state.username = ""
    state.password = ""
    with pytest.raises(AuthenticationError):
        _core.build_login_request(state)


def test_parse_login_response_extracts_x_auth_token_header() -> None:
    """``parse_login_response`` extrae el token del response header ``X-Auth-Token``.

    D-22 Phase 6: Primary API retorna el token en el response header, NO en
    el body. ``expires_at`` es ``time.time() + _TOKEN_TTL`` (23h).
    """
    resp = _make_response(status_code=200, headers={"X-Auth-Token": "tkn-abc"})
    before = time.time()
    token, expires_at = _core.parse_login_response(resp)
    after = time.time()
    assert token == "tkn-abc"
    # _TOKEN_TTL = 23 * 60 * 60 = 82800 segundos
    assert before + 82800 - 1 <= expires_at <= after + 82800 + 1


def test_parse_login_response_raises_on_missing_header() -> None:
    """``parse_login_response`` sin ``X-Auth-Token`` header → ``AuthenticationError``."""
    resp = _make_response(status_code=200, headers={})
    with pytest.raises(AuthenticationError):
        _core.parse_login_response(resp)


def test_token_is_fresh_returns_true_when_token_set_and_unexpired() -> None:
    """``token_is_fresh`` True cuando hay token + expires_at en el futuro."""
    state = _ClientState()
    state.token = "abc"
    state.token_expires_at = time.time() + 60.0
    assert _core.token_is_fresh(state) is True


def test_token_is_fresh_returns_false_when_no_token() -> None:
    """``token_is_fresh`` False cuando no hay token cacheado."""
    state = _ClientState()
    state.token = None
    state.token_expires_at = time.time() + 60.0
    assert _core.token_is_fresh(state) is False


def test_token_is_fresh_returns_false_when_expired() -> None:
    """``token_is_fresh`` False cuando expires_at quedó en el pasado."""
    state = _ClientState()
    state.token = "abc"
    state.token_expires_at = time.time() - 1.0
    assert _core.token_is_fresh(state) is False


# ----------------------------------------------------------------------
# Risk API builders (auth_basic — D-07)
# ----------------------------------------------------------------------


def test_build_get_detailed_positions_request_uses_auth_basic() -> None:
    """Risk API: ``auth_basic=(state.username, state.password)`` (D-07)."""
    state = _ClientState()
    state.username = "risk-user"
    state.password = "risk-pass"
    spec = _core.build_get_detailed_positions_request(state, "ACC1")
    assert spec.method == "GET"
    assert spec.path == "/rest/risk/detailedPosition/ACC1"
    assert spec.auth_basic == ("risk-user", "risk-pass")


def test_build_get_account_report_request_uses_auth_basic() -> None:
    """Risk API ``accountReport``: ``auth_basic`` populated (D-07)."""
    state = _ClientState()
    state.username = "u"
    state.password = "p"
    spec = _core.build_get_account_report_request(state, "ACC1")
    assert spec.path == "/rest/risk/accountReport/ACC1"
    assert spec.auth_basic == ("u", "p")


def test_build_get_positions_request_uses_auth_basic() -> None:
    """Risk API ``getPositions``: ``auth_basic`` populated (envelope via _unwrap)."""
    state = _ClientState()
    state.username = "u"
    state.password = "p"
    spec = _core.build_get_positions_request(state, "ACC1")
    assert spec.path == "/rest/risk/position/getPositions/ACC1"
    assert spec.auth_basic == ("u", "p")


# ----------------------------------------------------------------------
# Endpoint builders sanity
# ----------------------------------------------------------------------


def test_build_get_segments_request_is_get_method() -> None:
    """Sanity: segments builder retorna GET /rest/segment/all sin params/headers."""
    spec = _core.build_get_segments_request(_ClientState())
    assert spec.method == "GET"
    assert spec.path == "/rest/segment/all"
    assert spec.params is None
    assert spec.auth_basic is None


def test_build_get_market_data_request_joins_entries() -> None:
    """Market data: ``entries`` se serializa con ``,`` join."""
    spec = _core.build_get_market_data_request(
        _ClientState(), "DLR/DIC23", entries=("BI", "OF", "LA"), depth=5
    )
    assert spec.params is not None
    assert spec.params["entries"] == "BI,OF,LA"
    assert spec.params["depth"] == 5


def test_build_new_order_request_omits_optional_params() -> None:
    """new_order: ``price``/``displayQty``/``expireDate`` omitidos cuando None."""
    spec = _core.build_new_order_request(_ClientState(), "S", "SELL", 1, "A")
    assert spec.params is not None
    assert "price" not in spec.params
    assert "displayQty" not in spec.params
    assert "expireDate" not in spec.params


# ----------------------------------------------------------------------
# Phase 37 D-03 — Risk parsers DO unwrap the vendor envelope
#
# Disposición ratificada por el operator: ``strict-unwrap``. Un body SIN la
# envelope key levanta ``PrimaryAPIError`` en vez de decodificar en silencio a
# un modelo all-defaults que se lee como "la cuenta no tiene nada". Es la misma
# forma que el endpoint hermano ``parse_get_positions_response`` (_core.py:884-889)
# ya usaba, así que la capa Risk queda uniforme.
#
# Hasta Phase 37 ambos parsers pasaban el body RAÍZ a ``from_api`` bajo el
# claim "NO envelope key, D-07" — un claim que el propio vendor doc falsifica
# (Primary-API.md:1701-1703 y :1817-1819 muestran el body envuelto).
# ----------------------------------------------------------------------


def test_parse_get_detailed_positions_response_unwraps_envelope() -> None:
    """Body ENVUELTO ``{detailedPosition: {...}}`` → escalares declarados poblados.

    Este mismo body decodificaba ``account is None`` antes de Phase 37: la raíz
    llegaba a ``from_api``, ``detailedPosition`` entraba como key ``extra`` y
    ningún campo declarado se encontraba jamás. La aserción de abajo es la
    inversión de ese bug, no sólo la confirmación del valor nuevo.
    """
    # Provenance: vendor-documented, UNMEASURED — derivado de
    # packages/matriz-client/documentation/Primary-API.md:1701-1706 y :1791.
    # No existe captura viva: matriz está bloqueado para vivo por D-MATZ-33.
    resp = _make_response(
        json_body={
            "status": "OK",
            "detailedPosition": {
                "account": "REM7374",
                "totalDailyDiffPlain": -184777,
                "totalMarketValue": 60240,
                "lastCalculation": 1669996294136,
            },
        }
    )
    result = _core.parse_get_detailed_positions_response(resp, "REM7374")
    assert result.account == "REM7374"
    assert result.totalMarketValue == 60240.0
    assert result.totalDailyDiffPlain == -184777.0
    # ``lastCalculation`` estaba anotado ``str | None`` hasta 0.5.2, pero el wire
    # trae un epoch int en milisegundos (:1791, y confirmado en vivo). Desde 0.5.3
    # (quick 261228-ozz) se declara ``int | None``: llega verbatim, sin convertir
    # y sin divergencia. Poblado — que es lo que este test defiende — no ausente.
    assert result.lastCalculation == 1669996294136
    assert isinstance(result.lastCalculation, int)
    assert bool(result) is True


def test_parse_get_account_report_response_unwraps_envelope() -> None:
    """Body ENVUELTO ``{accountData: {...}}`` → escalares declarados poblados."""
    # Provenance: vendor-documented, UNMEASURED — derivado de
    # packages/matriz-client/documentation/Primary-API.md:1817-1825 y :1895-1898.
    resp = _make_response(
        json_body={
            "status": "OK",
            "accountData": {
                "accountName": "REM7374",
                "marketMember": "PrimaryVenture",
                "margin": 2923811.299985,
                "currentCash": 103065823,
                "uncoveredMargin": 0,
            },
        }
    )
    result = _core.parse_get_account_report_response(resp, "REM7374")
    assert result.accountName == "REM7374"
    assert result.margin == 2923811.299985
    assert result.currentCash == 103065823.0
    assert bool(result) is True


def test_parse_get_detailed_positions_response_raises_on_flat_body() -> None:
    """``strict-unwrap`` en forma ejecutable: un body PLANO ya no decodifica en silencio.

    Ésta es la disposición que el operator ratificó en el checkpoint de 37-01.
    Un cambio de forma real se vuelve ruidoso vía el contrato de excepción
    tipado (D-MATZ-9) en vez de producir un ``DetailedPosition`` all-defaults.
    """
    resp = _make_response(json_body={"status": "OK", "account": "REM7374"})
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_get_detailed_positions_response(resp, "REM7374")
    assert "missing envelope key 'detailedPosition'" in (exc_info.value.description or "")


def test_risk_parsers_on_a_null_envelope_value_do_not_read_as_an_empty_account() -> None:
    """WR-05: un envelope ``null`` no puede leerse como "la cuenta no tiene nada".

    Éste es el hueco que el code review de la Phase 37 midió en ``strict-unwrap``:
    el body pasaba el guard, ``from_api(None)`` devolvía un modelo all-defaults y
    el caller no tenía forma de distinguirlo de una cuenta vacía real —
    exactamente el modo de falla que la disposición se adoptó para eliminar. Se
    pinnea la disposición consistente: levanta, igual que la key ausente.

    Ambos parsers Risk, porque son gemelos y una divergencia entre ellos sería
    invisible de otro modo.
    """
    detailed = _make_response(json_body={"status": "OK", "detailedPosition": None})
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_get_detailed_positions_response(detailed, "REM7374")
    assert "envelope key 'detailedPosition' is null" in (exc_info.value.description or "")

    account = _make_response(json_body={"status": "OK", "accountData": None})
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_get_account_report_response(account, "REM7374")
    assert "envelope key 'accountData' is null" in (exc_info.value.description or "")


def test_parse_get_account_report_response_raises_on_flat_body() -> None:
    """``strict-unwrap``: gemelo del anterior sobre la envelope key ``accountData``."""
    resp = _make_response(json_body={"status": "OK", "accountName": "REM7374"})
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_get_account_report_response(resp, "REM7374")
    assert "missing envelope key 'accountData'" in (exc_info.value.description or "")


def test_risk_parsers_raise_on_status_error_before_the_envelope_lookup() -> None:
    """Contrato preservado: ``status == "ERROR"`` gana sobre el envelope-key check.

    El error del vendor debe llegar verbatim al caller; si el orden se
    invirtiera, un body de error legítimo se reportaría como
    "missing envelope key", enmascarando la causa real.
    """
    for parser in (
        _core.parse_get_detailed_positions_response,
        _core.parse_get_account_report_response,
    ):
        resp = _make_response(
            json_body={"status": "ERROR", "description": "Invalid account", "message": "msg-1"}
        )
        with pytest.raises(PrimaryAPIError) as exc_info:
            parser(resp, "REM7374")
        assert exc_info.value.description == "Invalid account"
        # El ctor kwarg es ``message`` pero el atributo público es ``api_message``
        # (exceptions.py:23-26) — ``message`` colisionaría con ``BaseException``.
        assert exc_info.value.api_message == "msg-1"


def test_risk_parsers_raise_on_non_dict_body_naming_the_endpoint() -> None:
    """Contrato preservado: body JSON no-dict → raise que nombra el path del endpoint."""
    resp = _make_response(json_body=[1, 2, 3])
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_get_detailed_positions_response(resp, "REM7374")
    assert "/rest/risk/detailedPosition/REM7374" in (exc_info.value.description or "")

    resp = _make_response(json_body=[1, 2, 3])
    with pytest.raises(PrimaryAPIError) as exc_info:
        _core.parse_get_account_report_response(resp, "REM7374")
    assert "/rest/risk/accountReport/REM7374" in (exc_info.value.description or "")


# ----------------------------------------------------------------------
# Phase 9 BUG-01: CFI hybrid Literal + ISO 10962 regex guard (F-09)
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cfi", "expect_raise"),
    [
        # Literal-known bucket (2 valores del Literal CFICode declarado en
        # matriz_client.types.CFICode — source of truth para `_CFI_LITERAL_VALUES`).
        ("ESXXXX", False),
        ("DBXXXX", False),
        # Regex forward-compat bucket (6 mayúsculas, NO en Literal):
        # ISO 10962:2021 puede agregar nuevos códigos sin lib bump.
        ("ABXXXX", False),
        ("ZQXXXX", False),
        # Malformed bucket: bloqueados por el hybrid guard pre-HTTP.
        ("INVALID-CFI", True),  # hyphen + len 11
        ("esxxxx", True),  # lowercase
        ("E2XXXX", True),  # digit
        ("ABCDE", True),  # len 5
        ("ABCDEFG", True),  # len 7
        ("", True),  # empty
        # WR-01 fix (Phase 9 code review): trailing/leading whitespace bypassa
        # ``^[A-Z]{6}$`` (Python ``$`` matchea antes de ``\n`` final). Con
        # ``\A...\Z`` anchors estos casos deben raise.
        ("ESXXXX\n", True),  # trailing newline
        ("ESXXXX ", True),  # trailing space
        (" ESXXXX", True),  # leading space
        # WR-02 fix (Phase 9 code review): bypass de tipos via ``cast(CFICode,
        # X)`` para X non-str debe raise PrimaryAPIError, NO TypeError. El
        # ``# type: ignore[list-item]`` evita que mypy tire el Literal[str]
        # mismatch del propio parametrize.
        (None, True),
        (123, True),
        ([], True),
    ],
)
def test_get_instruments_by_cfi_validates_cfi_code(cfi: str, expect_raise: bool) -> None:
    """BUG-01 (F-09): ``build_get_instruments_by_cfi_request`` valida CFI pre-HTTP.

    Hybrid guard: si ``cfi_code`` está en el Literal ``CFICode`` (literal-known)
    o matchea ``^[A-Z]{6}$`` (ISO 10962:2021 forward-compat), pasa; cualquier
    otra cosa levanta ``PrimaryAPIError(status="ERROR")`` pre-HTTP.

    Cubre 3 buckets en 10 casos paramétricos:
    - Literal-known x2 (``ESXXXX``, ``DBXXXX``) → pass.
    - Regex forward-compat x2 (``ABXXXX``, ``ZQXXXX``) → pass (6 mayúsculas
      no declaradas en el Literal pero válidas por estructura).
    - Malformed x6 (hyphen/lowercase/digit/len5/len7/empty) → raise.

    El ``# type: ignore[arg-type]`` es necesario porque los malformed strings
    no satisfacen ``CFICode`` (Literal), pero mypy NO captura ``cast(CFICode,
    "INVALID-CFI")`` que un caller real puede hacer — el guard runtime lo
    bloquea. Deviation D-02: el guard vive en el builder porque
    ``raise_for_response`` solo ve ``httpx.Response`` y no ve el ``cfi_code``.
    """
    state = _ClientState(base_url="https://api.example.com")
    if expect_raise:
        with pytest.raises(PrimaryAPIError) as exc_info:
            _core.build_get_instruments_by_cfi_request(state, cfi)  # type: ignore[arg-type]
        assert exc_info.value.status == "ERROR"
        assert "CFI inválido" in (exc_info.value.description or "")
    else:
        spec = _core.build_get_instruments_by_cfi_request(state, cfi)  # type: ignore[arg-type]
        assert spec.params == {"CFICode": cfi}
