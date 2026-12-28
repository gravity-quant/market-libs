"""REST client for the MATBA ROFEX Primary API v1.21.

Phase 7 Plan 05 (REFAC-03 + CR-03 + CR-05) — transport shell delgado. Las
pure builders/parsers viven en ``matriz_client._core``; este módulo sólo
dispatcha HTTP y delega parsing.

Auth modes: ``X-Auth-Token`` (default) y HTTP Basic (Risk API §9).

D-04 alias preservation (B8 invariant, forward-compat con Phase 10 REFAC-04
matriz async REST): ``_raise_for_response = _core.raise_for_response`` y
``_unwrap = _core.unwrap`` referencian al mismo objeto que el (future)
``aio._raise_for_response`` → identidad preservada para tests B8.

Env vars: ``PRIMARY_USER``, ``PRIMARY_PASSWORD``, ``PRIMARY_BASE_URL``.

See :mod:`matriz_client.ws_client` for the WebSocket streaming counterpart.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from typing import Any, Self

import httpx
from dotenv import load_dotenv

from matriz_client import _core, _decode, _transport
from matriz_client._core import RequestSpec
from matriz_client._state import _REQUEST_TIMEOUT, _ClientState
from matriz_client._token_store import build_token_store
from matriz_client.exceptions import AuthenticationError
from matriz_client.models import (
    AccountReport,
    DetailedPosition,
    Instrument,
    InstrumentDetail,
    MarketDataSnapshot,
    NewOrderResponse,
    Order,
    Pesos,
    Position,
    Segment,
    Trade,
)
from matriz_client.types import (
    DEFAULT_MARKET_DATA_ENTRIES,
    CFICode,
    MarketDataEntry,
    MarketId,
    OrderType,
    SegmentId,
    Side,
    TimeInForce,
)

load_dotenv()

__all__ = [
    "Client",
    "cancel_order",
    "configure",
    "get_account_report",
    "get_active_orders",
    "get_all_instruments",
    "get_all_orders",
    "get_detailed_positions",
    "get_filled_orders",
    "get_instrument_detail",
    "get_instruments_by_cfi",
    "get_instruments_by_segment",
    "get_instruments_details",
    "get_market_data",
    "get_order_by_exec_id",
    "get_order_history",
    "get_order_status",
    "get_pesos",
    "get_positions",
    "get_segments",
    "get_trades",
    "login",
    "new_order",
    "replace_order",
]

# D-04 aliases — preserve B8 identity (forward-compat con Phase 10 REFAC-04
# que destapará el async REST surface: ``aio._raise_for_response`` también
# referenciará ``_core.raise_for_response`` directamente).
_raise_for_response = _core.raise_for_response
_unwrap = _core.unwrap


# WR-06 Phase 8 review fix: validate max_retries kwarg early. Duplicated 4x
# across packages per the "no shared internals" project constraint.
def _validate_max_retries(value: int) -> None:
    """Validate the ``max_retries`` kwarg.

    Phase 8 D-19: ``max_retries`` must be a non-negative ``int``. Negative
    values and non-int types (incl. ``float``, ``bool``) are rejected early
    with ``ValueError`` instead of crashing later inside tenacity.
    """
    if isinstance(value, bool):
        raise ValueError(
            f"max_retries must be a non-negative int, got {value!r} (bool not accepted)"
        )
    if not isinstance(value, int):
        raise ValueError(
            f"max_retries must be a non-negative int, got {value!r} (type={type(value).__name__})"
        )
    if value < 0:
        raise ValueError(f"max_retries must be a non-negative int, got {value!r}")


class Client:
    """Synchronous REST client for the MATBA ROFEX Primary API.

    Lazy auth: ``login()`` is called automatically on the first authenticated
    request and refreshed before the 24h server-side expiry.

    Example::

        with Client() as c:
            segments = c.get_segments()
    """

    __slots__ = ("_is_view", "_max_retries", "_state")

    def __init__(
        self,
        *,
        base_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        token_expires_at: float | None = None,
        max_retries: int = 2,
        http_client: httpx.Client | None = None,
        strict_decode: bool | None = None,
    ) -> None:
        # WR-06: validate max_retries early.
        _validate_max_retries(max_retries)
        self._state = _ClientState()
        if base_url is not None:
            self._state.base_url = base_url.rstrip("/")
        if username is not None:
            self._state.username = username
        if password is not None:
            self._state.password = password
        if token is not None:
            self._state.token = token
        if token_expires_at is not None:
            self._state.token_expires_at = token_expires_at
        # Phase 29 D-03: ``None`` sentinel = "leave the state default"; the
        # flag lands on the SHARED ``_state``, never on ``__slots__``, so a
        # ``with_options`` view inherits it (T-29-17).
        if strict_decode is not None:
            self._state.strict_decode = strict_decode
        # Phase 8 D-15 / D-19: max_retries=N → max_attempts=N+1 (1 initial + N retries).
        # max_retries=0 disables retries entirely per D-19 (max_attempts <= 1 bypass).
        self._max_retries = max_retries
        # Phase 13 D-T3: TokenStore retry cap (separate from HTTP-level override via
        # with_options). View's _max_retries does NOT propagate here; the TokenStore
        # keeps the parent's constructor cap.
        self._state.client_max_retries = max_retries
        # Phase 13 D-V1: False for normally-constructed Clients; True for views
        # returned by with_options(). Views' close()/__exit__ are no-op so the
        # parent's shared http_client TCP pool is not accidentally torn down
        # (anti-Pitfall 13). Also preserves the parent's cached token + refresh
        # state + the shared TokenStore 3-way primitive (D-T2; Phase 10).
        self._is_view = False
        # Phase 8 D-16: caller-supplied http_client used AS-IS (no auto-wrap).
        if http_client is not None:
            self._state.http_client = http_client

    # -- Lifecycle ---------------------------------------------------

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Cierra ``httpx.Client`` si fue inicializado. Idempotente.

        Phase 13 D-V1: views (constructed via ``with_options``) short-circuit
        here so ``view.close()`` / ``view.__exit__`` never tear down the
        parent's shared TCP pool, cached token, or 3-way TokenStore primitive
        (anti-Pitfall 13 + D-T2). ``getattr`` defensive for pre-Phase-13
        pickled or partially-initialized instances.
        """
        if getattr(self, "_is_view", False):
            return
        http_client = self._state.http_client
        if http_client is not None and isinstance(http_client, httpx.Client):
            http_client.close()
        self._state.http_client = None

    def __repr__(self) -> str:
        # Phase 6 D-18: redact password and token (always '***').
        # Phase 13: views surface a "view of " prefix for debug ergonomics
        # (Claude's Discretion per 13-CONTEXT.md <decisions>). The token/
        # password redaction stays intact.
        prefix = "view of " if getattr(self, "_is_view", False) else ""
        return (
            f"{prefix}Client(base_url={self._state.base_url!r}, "
            f"username={self._state.username!r}, "
            f"password='***', token='***')"
        )

    def __reduce__(self) -> Any:
        raise NotImplementedError(
            "matriz_client.Client is not picklable: it holds live HTTP/socket state"
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        raise NotImplementedError(
            "matriz_client.Client cannot be deep-copied: it holds live HTTP/socket state"
        )

    # -- HTTP / auth -------------------------------------------------

    def _ensure_http_client(self) -> httpx.Client:
        """Crea ``httpx.Client`` lazy wrapping ``RetryTransport`` (Phase 8 D-15 / D-19).

        ``max_attempts = max_retries + 1`` per the anthropic/openai SDK semantics
        (D-19). The transport's mutation gate (D-01) honors
        ``request.extensions["idempotent"]`` so mutating builders pass through
        without retry (Pitfall 4 / D-24 — CRITICAL for matriz new_order).
        """
        existing = self._state.http_client
        if isinstance(existing, httpx.Client):
            return existing
        new = httpx.Client(
            timeout=_REQUEST_TIMEOUT,
            transport=_transport.RetryTransport(max_attempts=self._max_retries + 1),
        )
        self._state.http_client = new
        return new

    def with_options(self, *, max_retries: int) -> Self:
        """Return a new Client view with overridden ``max_retries``.

        The view shares this Client's ``_state`` (incl. cached ``token``,
        ``token_expires_at``, the shared 3-way ``token_store`` primitive, and
        the underlying ``httpx.Client``). No re-auth, no second TCP connection
        pool, no second TokenStore — anti-Pitfall 13 (Phase 13 D-V1 + D-T2).
        Only the per-call ``max_retries`` differs; the parent's ``_max_retries``
        stays at its constructor value (D-V2 chaining truth).

        Use for one-off requests that need different retry behavior::

            # Bump retries for a flaky idempotent GET (e.g., segments):
            segments = client.with_options(max_retries=5).get_segments()

            # Disable retries entirely for debug iteration:
            md = client.with_options(max_retries=0).get_market_data("GGAL")

        **CRITICAL — matriz mutation gate (Anti-Pitfall 14 / SC#2 ROADMAP):**
        On matriz, calling ``view.new_order(...)`` (or any non-idempotent
        order-mutation endpoint) does NOT bypass the mutation gate —
        non-idempotent requests still execute exactly 1 outgoing request
        regardless of view's ``max_retries``. The mutation gate (Phase 8 D-01:
        ``request.extensions["idempotent"] = False`` for ``new_order`` per
        D-03) is the absolute authority on retry permission. Use view's
        ``max_retries`` for idempotent GET endpoints (e.g., ``get_segments``,
        ``get_account_report``, ``get_market_data``) that benefit from
        per-call retry tightening or loosening.

        **D-T1 / D-T3 — TokenStore retry-cap isolation:** View's
        ``max_retries`` is HTTP-only; the TokenStore (auth-server) retry cap
        stays gobernado por the Client constructor via
        ``self._state.client_max_retries``. Calling ``view._ensure_token()``
        does NOT rebind the TokenStore — the existing instance from
        ``self._state.token_store`` is reused, preserving the Phase 10 3-way
        concurrent primitive (threading.Lock + asyncio.Lock per loop).

        Per Phase 8 D-19 the mapping is ``max_retries=N → max_attempts=N+1``
        (1 initial + N retries). The view's ``_max_retries`` is threaded into
        the shell's ``login()`` + ``_request()`` (Risk API and Token paths)
        via ``request.extensions["max_attempts"]`` so the ``RetryTransport``
        honors it per-call. Auth-flow requests (login) carry
        ``idempotent=True`` (Phase 8 D-03) so the view's cap is honored for
        login too (per CONTEXT.md D-T6).

        Lifecycle no-op: ``view.close()`` / ``view.__exit__`` do NOT touch
        the shared ``http_client``, ``token``, or ``token_store``. The parent
        (or letting the parent fall out of scope) owns the pool.

        Chaining returns a fresh view each call; the inner call wins (D-V2)::

            client.with_options(5).with_options(10)._max_retries  # 10
            client._max_retries                                    # 2 (intact)

        D-V4 configure-invariance: ``configure()`` called AFTER
        ``with_options()`` replaces the module ``_default_client`` with a NEW
        ``Client`` that has its own ``_state``. Existing views still point at
        the original ``_state`` instance — they are snapshots of the parent
        at view-construction time.

        Endpoint: N/A — this is a method on the ``Client`` instance, not an
        HTTP endpoint. The next endpoint call on the returned view executes
        the actual HTTP exchange with the per-call retry cap.
        """
        # WR-06 Phase 8 carry-forward: validate early so the surfacing error
        # is a clean ValueError before view construction (D-V3 parity).
        _validate_max_retries(max_retries)
        view = type(self).__new__(type(self))
        view._state = self._state  # SHARE — anti-Pitfall 13 + D-T2 token_store
        view._max_retries = max_retries  # OVERRIDE — HTTP-only (D-T1)
        view._is_view = True  # FLAG for close()/__exit__ no-op (D-V1)
        return view

    def login(self) -> str:
        """Authenticate via ``POST /auth/getToken`` (D-22: token en header).

        Phase 8 D-29: login goes through the RetryTransport with
        ``idempotent=True`` per D-03 (replay-safe — a fresh X-Auth-Token
        replaces the prior). Transient 5xx during auth retry via the transport;
        401 NEVER retries (handled by shell re-auth flow in ``_request()``).
        """
        spec = _core.build_login_request(self._state)
        http = self._ensure_http_client()
        request_id = uuid.uuid4().hex
        req = http.build_request(
            spec.method,
            f"{self._state.base_url}{spec.path}",
            headers=spec.headers,
        )
        req.extensions["idempotent"] = spec.idempotent
        req.extensions["request_id"] = request_id
        req.extensions["endpoint_name"] = spec.endpoint_name
        # Phase 13 ERG-01 (D-T6): auth-flow login carries idempotent=True
        # (Phase 8 D-03), so view's per-call cap MUST apply here too.
        # Uniform — parent or view both set this.
        req.extensions["max_attempts"] = self._max_retries + 1
        resp = http.send(req)
        token, expires_at = _core.parse_login_response(resp)
        self._state.token = token
        self._state.token_expires_at = expires_at
        return token

    def _ensure_token(self) -> None:
        """Phase 10 Plan 10-03 REFAC-04 — delegate to ``TokenStore.get_sync()``.

        Replaces the Phase 6 inline ``token_is_fresh`` check + ``self.login()``
        call with a single TokenStore call. The store handles refresh policy
        (retry/backoff/fail-cache) and atomicity vs. the ws_client daemon thread
        + async REST surface.

        Fast path: if the legacy cached token in ``self._state`` is still fresh
        (per ``_core.token_is_fresh``), skip even the TokenStore lookup. This
        preserves the ``configure(token=..., token_expires_at=...)`` pre-seed
        contract that callers (incl. tests) rely on — without the fast path the
        TokenStore would attempt a real refresh via ``MatrizRefresh`` on every
        request.
        """
        if _core.token_is_fresh(self._state):
            return
        self._ensure_http_client()  # adapter wires state.http_client
        if self._state.token_store is None:
            # Phase 13 D-T1/D-T3: read from state.client_max_retries (the parent's
            # constructor value) instead of self._max_retries so a view's HTTP-only
            # override does NOT rebind the TokenStore retry cap.
            self._state.token_store = build_token_store(self._state, max_retries=self._state.client_max_retries)  # fmt: skip
        snap = self._state.token_store.get_sync()
        # Mirror for back-compat reads (PEP 562 shim, ws_client legacy reads).
        self._state.token = snap.value
        # TokenStore.refreshed_at is from time.monotonic(); state.token_expires_at
        # is compared against time.time() in _core.token_is_fresh. Use time.time()
        # here for the matriz 23h TTL — so subsequent calls take the fast path.
        self._state.token_expires_at = time.time() + (23 * 3600)

    def _risk_auth(self) -> tuple[str, str]:
        return (self._state.username, self._state.password)

    # -- Transport shell (D-03) --------------------------------------

    def _request(self, spec: RequestSpec) -> httpx.Response:
        """Dispatch HTTP, return raw ``httpx.Response``. Parsing en ``_core``.

        Phase 8 D-02 + D-11 + D-22 + D-23 + D-30 + RELY-04:

        - **Risk API path** (``spec.auth_basic is not None``): construct
          request with ``httpx.BasicAuth(*spec.auth_basic)``, propagate
          extensions for the transport (idempotent, request_id, endpoint_name,
          account_id, auth_basic for D-22 redaction) and SEND. **NO 401 re-auth
          per D-23** — auth_basic credentials are static; a re-auth would just
          re-send the same wrong basic header and infinite-loop.
        - **Token path** (X-Auth-Token): ensure token; build request; on 401
          (``AuthenticationError`` raised by ``_core.parse_envelope_response``
          via the per-method parsers), clear cached token, invalidate the
          TokenStore, call ``_ensure_token()`` to re-login, retry request ONCE with refreshed
          ``X-Auth-Token`` header. ``AuthenticationError`` NEVER in
          ``retry_on=`` (D-07) — the transport sees only HTTP/transport
          signals.

        ``PrimaryAPIError`` (raised by ``parse_envelope_response`` on a 200-OK
        with ``status=="ERROR"``) is NOT caught here per D-24 — it propagates
        out and is NEVER retried by the transport (200-OK is not in the
        retryable status set; the application-level error is raised AFTER the
        transport returns).

        Phase 29 D-03 + aggregation-contract lock 6: the first two statements
        bind the decode mode and a fresh decode scope for this response.
        """
        # Phase 29 D-03: bind the decode mode + a fresh decode scope. There is
        # deliberately NO reset and no try/finally — this method returns the
        # ``httpx.Response`` and the decode happens AFTERWARDS, in ``_core``'s
        # parsers, which hold no reference to this Client. A reset in a
        # ``finally`` would unbind the mode before the decoder ever reads it.
        _decode.STRICT_DECODE.set(self._state.strict_decode)
        _decode.open_request_scope()

        http = self._ensure_http_client()
        url = f"{self._state.base_url}{spec.path}"
        request_id = uuid.uuid4().hex

        if spec.auth_basic is not None:
            # Risk API path — D-23: RetryTransport YES (idempotent=True for
            # Risk reads → 5xx retry-eable); 401 re-auth NO (static creds).
            req = http.build_request(spec.method, url, params=spec.params)
            req.extensions["idempotent"] = spec.idempotent
            req.extensions["request_id"] = request_id
            req.extensions["endpoint_name"] = spec.endpoint_name
            # Phase 13 ERG-01: per-call override; parent or view's _max_retries
            # (Phase 8 D-19 N→N+1). Set uniformly for the Risk API auth_basic
            # path — view override flows through here too.
            req.extensions["max_attempts"] = self._max_retries + 1
            if spec.account_id is not None:
                req.extensions["account_id"] = spec.account_id
            # D-22 auth_basic propagation for log redaction (filter scans
            # extensions via the structured log record's __dict__).
            req.extensions["auth_basic"] = spec.auth_basic
            resp = http.send(req, auth=httpx.BasicAuth(*spec.auth_basic))
            if resp.status_code == 401:
                # WR-02 fix: consume the body BEFORE raising so the HTTP/2 stream
                # is closed (Phase 7 D-06 body-consume-then-raise hardening
                # applied to non-retryable carve-out paths). Without this read,
                # the unread stream leaks against the connection pool when
                # http2=True is enabled in the future.
                resp.read()
                # D-23: auth_basic 401 = invalid credentials. No re-auth (would
                # just re-send the same wrong basic header). Surface as typed
                # AuthError immediately.
                raise AuthenticationError(
                    "ERROR",
                    f"401 Unauthorized (Risk API, endpoint={spec.endpoint_name or spec.path})",
                )
            return resp

        # Token path — D-02 401 re-auth-once.
        self._ensure_token()
        if self._state.token is None:
            raise RuntimeError("matriz_client.client: _ensure_token() did not populate _token")
        headers = {"X-Auth-Token": self._state.token, **(spec.headers or {})}
        req = http.build_request(spec.method, url, params=spec.params, headers=headers)
        req.extensions["idempotent"] = spec.idempotent
        req.extensions["request_id"] = request_id
        req.extensions["endpoint_name"] = spec.endpoint_name
        # Phase 13 ERG-01: per-call override; parent or view's _max_retries
        # (Phase 8 D-19 N→N+1). Set uniformly — the mutation gate (Phase 8
        # D-01 / idempotent extension) is still the absolute authority on
        # whether a retry actually fires (Anti-Pitfall 14 / SC#2 ROADMAP —
        # money-on-the-line for non-idempotent new_order/cancel_order).
        req.extensions["max_attempts"] = self._max_retries + 1
        if spec.account_id is not None:
            req.extensions["account_id"] = spec.account_id

        resp = http.send(req)
        if resp.status_code != 401:
            return resp

        # D-02 exactly-one re-auth: invalidate TokenStore, re-ensure, retry once.
        # D-23: this branch is gated on `spec.auth_basic is None` (Token path
        # only). Risk API auth_basic 401s are returned above without re-auth.
        resp.read()  # body-consume before re-auth path (WR-02 mirror)
        self._state.token = None
        # Reset token_expires_at so the fast path in _ensure_token does NOT
        # short-circuit the re-auth with the stale token timestamp.
        self._state.token_expires_at = 0.0
        if self._state.token_store is not None:
            self._state.token_store.invalidate()
        self._ensure_token()
        new_token = self._state.token
        if new_token is None:
            raise AuthenticationError(
                "ERROR", "_ensure_token() did not populate token after 401 re-auth"
            )
        req.headers["X-Auth-Token"] = new_token
        resp = http.send(req)
        if resp.status_code == 401:
            # WR-02 fix: body-consume-then-raise on the second 401 raise-site too.
            resp.read()
            # Second 401 — re-auth did not help; surface as typed AuthError.
            # No further retry (Pitfall 1 prevention — re-auth happens exactly once).
            raise AuthenticationError(
                "ERROR",
                f"401 Unauthorized after re-auth (endpoint={spec.endpoint_name or spec.path})",
            )
        return resp

    def _matriz_legacy_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        auth_basic: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        """DEPRECATED back-compat wrapper for ``main_matriz.py`` probes (Pitfall 7)."""
        spec = RequestSpec(method=method, path=path, params=params, auth_basic=auth_basic)
        resp = self._request(spec)
        return _core.parse_envelope_response(resp, path)

    # -- Segments (§4) ----------------------------------------------

    def get_segments(self) -> list[Segment]:
        return _core.parse_get_segments_response(
            self._request(_core.build_get_segments_request(self._state))
        )

    # -- Instruments (§5) -------------------------------------------

    def get_all_instruments(self) -> list[Instrument]:
        return _core.parse_get_all_instruments_response(
            self._request(_core.build_get_all_instruments_request(self._state))
        )

    def get_instruments_details(self) -> list[InstrumentDetail]:
        return _core.parse_get_instruments_details_response(
            self._request(_core.build_get_instruments_details_request(self._state))
        )

    def get_instrument_detail(self, symbol: str, market_id: MarketId = "ROFX") -> InstrumentDetail:
        return _core.parse_get_instrument_detail_response(
            self._request(_core.build_get_instrument_detail_request(self._state, symbol, market_id))
        )

    def get_instruments_by_cfi(self, cfi_code: CFICode) -> list[Instrument]:
        return _core.parse_get_instruments_by_cfi_response(
            self._request(_core.build_get_instruments_by_cfi_request(self._state, cfi_code))
        )

    def get_instruments_by_segment(
        self, segment_id: SegmentId, market_id: MarketId = "ROFX"
    ) -> list[Instrument]:
        return _core.parse_get_instruments_by_segment_response(
            self._request(
                _core.build_get_instruments_by_segment_request(self._state, segment_id, market_id)
            )
        )

    # -- Orders (§6) ------------------------------------------------

    def new_order(
        self,
        symbol: str,
        side: Side,
        qty: int,
        account: str,
        price: float | None = None,
        *,
        order_type: OrderType = "LIMIT",
        time_in_force: TimeInForce = "DAY",
        market_id: MarketId = "ROFX",
        cancel_previous: bool = False,
        iceberg: bool = False,
        display_qty: int | None = None,
        expire_date: str | None = None,
    ) -> NewOrderResponse:
        spec = _core.build_new_order_request(
            self._state,
            symbol,
            side,
            qty,
            account,
            price,
            order_type=order_type,
            time_in_force=time_in_force,
            market_id=market_id,
            cancel_previous=cancel_previous,
            iceberg=iceberg,
            display_qty=display_qty,
            expire_date=expire_date,
        )
        return _core.parse_new_order_response(self._request(spec))

    def replace_order(
        self, cl_ord_id: str, proprietary: str, qty: int, price: float
    ) -> NewOrderResponse:
        return _core.parse_replace_order_response(
            self._request(
                _core.build_replace_order_request(self._state, cl_ord_id, proprietary, qty, price)
            )
        )

    def cancel_order(self, cl_ord_id: str, proprietary: str) -> NewOrderResponse:
        return _core.parse_cancel_order_response(
            self._request(_core.build_cancel_order_request(self._state, cl_ord_id, proprietary))
        )

    def get_order_status(self, cl_ord_id: str, proprietary: str) -> Order:
        return _core.parse_get_order_status_response(
            self._request(_core.build_get_order_status_request(self._state, cl_ord_id, proprietary))
        )

    def get_order_history(self, cl_ord_id: str, proprietary: str) -> list[Order]:
        return _core.parse_get_order_history_response(
            self._request(
                _core.build_get_order_history_request(self._state, cl_ord_id, proprietary)
            )
        )

    def get_active_orders(self, account_id: str) -> list[Order]:
        return _core.parse_get_active_orders_response(
            self._request(_core.build_get_active_orders_request(self._state, account_id))
        )

    def get_filled_orders(self, account_id: str) -> list[Order]:
        return _core.parse_get_filled_orders_response(
            self._request(_core.build_get_filled_orders_request(self._state, account_id))
        )

    def get_all_orders(self, account_id: str) -> list[Order]:
        return _core.parse_get_all_orders_response(
            self._request(_core.build_get_all_orders_request(self._state, account_id))
        )

    def get_order_by_exec_id(self, exec_id: str) -> Order:
        return _core.parse_get_order_by_exec_id_response(
            self._request(_core.build_get_order_by_exec_id_request(self._state, exec_id))
        )

    # -- Market Data (§8) -------------------------------------------

    def get_market_data(
        self,
        symbol: str,
        entries: Sequence[MarketDataEntry] = DEFAULT_MARKET_DATA_ENTRIES,
        *,
        market_id: MarketId = "ROFX",
        depth: int | None = None,
    ) -> MarketDataSnapshot:
        return _core.parse_get_market_data_response(
            self._request(
                _core.build_get_market_data_request(
                    self._state, symbol, entries, market_id=market_id, depth=depth
                )
            )
        )

    def get_trades(
        self,
        symbol: str,
        *,
        date: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        market_id: MarketId = "ROFX",
        environment: str | None = None,
    ) -> list[Trade]:
        return _core.parse_get_trades_response(
            self._request(
                _core.build_get_trades_request(
                    self._state,
                    symbol,
                    date=date,
                    date_from=date_from,
                    date_to=date_to,
                    market_id=market_id,
                    environment=environment,
                )
            )
        )

    # -- Risk API (§9) ----------------------------------------------

    def get_positions(self, account_name: str) -> list[Position]:
        return _core.parse_get_positions_response(
            self._request(_core.build_get_positions_request(self._state, account_name)),
            account_name,
        )

    def get_detailed_positions(self, account_name: str) -> DetailedPosition:
        return _core.parse_get_detailed_positions_response(
            self._request(_core.build_get_detailed_positions_request(self._state, account_name)),
            account_name,
        )

    def get_account_report(self, account_name: str) -> AccountReport:
        return _core.parse_get_account_report_response(
            self._request(_core.build_get_account_report_request(self._state, account_name)),
            account_name,
        )

    def get_pesos(self, account_id: str) -> Pesos:
        """ARS available balance at settlement terms 0 and 1 (one HTTP call).

        Endpoint: ``GET /rest/risk/accountReport/{account_id}``.

        ``t0``/``t1`` are ``detailedCurrencyBalance["ARS"].available`` of terms
        ``"0"``/``"1"``. If term ``"1"`` is absent (closed market) or carries no
        ARS amount, ``t1 == t0`` silently. A missing term ``"0"`` / ARS amount
        raises ``PrimaryAPIError`` naming the account.
        """
        return _core.parse_get_pesos_response(
            self._request(_core.build_get_pesos_request(self._state, account_id)),
            account_id,
        )


# ------------------------------------------------------------------
# Default-singleton shims (D-04 / D-13 / D-20)
# ------------------------------------------------------------------

_default_client: Client | None = None


def _get_default() -> Client:
    global _default_client
    if _default_client is None:
        _default_client = Client()
    return _default_client


def configure(
    *,
    base_url: str | None = None,
    username: str | None = None,
    password: str | None = None,
    token: str | None = None,
    token_expires_at: float | None = None,
    max_retries: int | None = None,
    http_client: httpx.Client | None = None,
    strict_decode: bool | None = None,
) -> None:
    """Sobrescribe credenciales/URL/token en runtime y resetea cache (D-04).

    Phase 8 D-15 / D-16 / D-19: ``max_retries`` (default 2; ``0`` disables
    retries entirely per D-19) and ``http_client`` (used AS-IS without
    auto-wrapping with ``RetryTransport`` per D-16) are runtime overrides on
    the default singleton. Changing ``max_retries`` triggers a transport
    rebuild on the next ``_ensure_http_client()`` call.

    Phase 29 D-03: ``strict_decode`` uses the same ``None`` sentinel — "no
    cambiar" — so a later ``configure(base_url=...)`` does NOT silently reset a
    previous strict opt-in (Pitfall 5 on a security-relevant flag).
    """
    # WR-06: validate max_retries (only when explicitly passed).
    if max_retries is not None:
        _validate_max_retries(max_retries)
    default = _get_default()
    if base_url is not None:
        default._state.base_url = base_url.rstrip("/")
    if username is not None:
        default._state.username = username
    if password is not None:
        default._state.password = password
        # Phase 10 Plan 10-03 — credential rotation requires TokenStore reset
        # (T-10-03-04 mitigation). Without this the existing TokenStore would
        # keep returning the cached OLD token until its TTL elapsed.
        default._state.token_store = None
    if token is not None or token_expires_at is not None:
        if token is not None:
            default._state.token = token
        if token_expires_at is not None:
            default._state.token_expires_at = token_expires_at
    elif base_url is not None or username is not None or password is not None:
        default._state.token = None
        default._state.token_expires_at = 0.0
    if max_retries is not None:
        # Close the cached httpx.Client so the next _ensure_http_client() call
        # rebuilds the RetryTransport with the new max_attempts (D-15).
        existing = default._state.http_client
        if isinstance(existing, httpx.Client):
            existing.close()
            default._state.http_client = None
        default._max_retries = max_retries
        # Phase 13 D-T3: mirror max_retries into state.client_max_retries so the
        # rebuilt TokenStore (below) uses the new constructor cap.
        default._state.client_max_retries = max_retries
        # Phase 10 Plan 10-03 — RefreshPolicy is wired with the old max_retries
        # value at TokenStore construction time; force a rebuild to apply the
        # new retry budget.
        default._state.token_store = None
    if http_client is not None:
        # D-16: caller-supplied http_client used AS-IS — close the prior cached
        # client if any.
        existing = default._state.http_client
        if isinstance(existing, httpx.Client) and existing is not http_client:
            existing.close()
        default._state.http_client = http_client
    if strict_decode is not None:
        default._state.strict_decode = strict_decode


def login() -> str:
    return _get_default().login()


def get_segments() -> list[Segment]:
    return _get_default().get_segments()


def get_all_instruments() -> list[Instrument]:
    return _get_default().get_all_instruments()


def get_instruments_details() -> list[InstrumentDetail]:
    return _get_default().get_instruments_details()


def get_instrument_detail(symbol: str, market_id: MarketId = "ROFX") -> InstrumentDetail:
    return _get_default().get_instrument_detail(symbol, market_id)


def get_instruments_by_cfi(cfi_code: CFICode) -> list[Instrument]:
    return _get_default().get_instruments_by_cfi(cfi_code)


def get_instruments_by_segment(
    segment_id: SegmentId, market_id: MarketId = "ROFX"
) -> list[Instrument]:
    return _get_default().get_instruments_by_segment(segment_id, market_id)


def new_order(
    symbol: str,
    side: Side,
    qty: int,
    account: str,
    price: float | None = None,
    *,
    order_type: OrderType = "LIMIT",
    time_in_force: TimeInForce = "DAY",
    market_id: MarketId = "ROFX",
    cancel_previous: bool = False,
    iceberg: bool = False,
    display_qty: int | None = None,
    expire_date: str | None = None,
) -> NewOrderResponse:
    return _get_default().new_order(
        symbol,
        side,
        qty,
        account,
        price,
        order_type=order_type,
        time_in_force=time_in_force,
        market_id=market_id,
        cancel_previous=cancel_previous,
        iceberg=iceberg,
        display_qty=display_qty,
        expire_date=expire_date,
    )


def replace_order(cl_ord_id: str, proprietary: str, qty: int, price: float) -> NewOrderResponse:
    return _get_default().replace_order(cl_ord_id, proprietary, qty, price)


def cancel_order(cl_ord_id: str, proprietary: str) -> NewOrderResponse:
    return _get_default().cancel_order(cl_ord_id, proprietary)


def get_order_status(cl_ord_id: str, proprietary: str) -> Order:
    return _get_default().get_order_status(cl_ord_id, proprietary)


def get_order_history(cl_ord_id: str, proprietary: str) -> list[Order]:
    return _get_default().get_order_history(cl_ord_id, proprietary)


def get_active_orders(account_id: str) -> list[Order]:
    return _get_default().get_active_orders(account_id)


def get_filled_orders(account_id: str) -> list[Order]:
    return _get_default().get_filled_orders(account_id)


def get_all_orders(account_id: str) -> list[Order]:
    return _get_default().get_all_orders(account_id)


def get_order_by_exec_id(exec_id: str) -> Order:
    return _get_default().get_order_by_exec_id(exec_id)


def get_market_data(
    symbol: str,
    entries: Sequence[MarketDataEntry] = DEFAULT_MARKET_DATA_ENTRIES,
    *,
    market_id: MarketId = "ROFX",
    depth: int | None = None,
) -> MarketDataSnapshot:
    return _get_default().get_market_data(symbol, entries, market_id=market_id, depth=depth)


def get_trades(
    symbol: str,
    *,
    date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    market_id: MarketId = "ROFX",
    environment: str | None = None,
) -> list[Trade]:
    return _get_default().get_trades(
        symbol,
        date=date,
        date_from=date_from,
        date_to=date_to,
        market_id=market_id,
        environment=environment,
    )


def get_positions(account_name: str) -> list[Position]:
    return _get_default().get_positions(account_name)


def get_detailed_positions(account_name: str) -> DetailedPosition:
    return _get_default().get_detailed_positions(account_name)


def get_account_report(account_name: str) -> AccountReport:
    return _get_default().get_account_report(account_name)


def get_pesos(account_id: str) -> Pesos:
    """Module-level shim for :meth:`Client.get_pesos` on the default client."""
    return _get_default().get_pesos(account_id)


# Module-level back-compat for ``main_matriz.py`` driver (Pitfall 7).


def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    auth_basic: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """DEPRECATED: back-compat para `main_matriz.py`. Delega a ``_matriz_legacy_request``."""
    return _get_default()._matriz_legacy_request(method, path, params=params, auth_basic=auth_basic)


def _risk_auth() -> tuple[str, str]:
    return _get_default()._risk_auth()


# ------------------------------------------------------------------
# PEP 562 read-only shim (D-01, D-02, Open Q #4)
# ------------------------------------------------------------------

_FORWARDED_TO_STATE: dict[str, str] = {
    "_token": "token",
    "_token_ts": "token_expires_at",
    "_base_url": "base_url",
}
_FORWARDED_HTTP_CLIENT_NAMES: frozenset[str] = frozenset({"_session", "_client"})


def __getattr__(name: str) -> Any:
    """PEP 562 read-only forwarding. Writes via ``configure(...)`` only."""
    if name in _FORWARDED_TO_STATE:
        return getattr(_get_default()._state, _FORWARDED_TO_STATE[name])
    if name in _FORWARDED_HTTP_CLIENT_NAMES:
        return _get_default()._state.http_client
    raise AttributeError(f"module 'matriz_client.client' has no attribute {name!r}")
