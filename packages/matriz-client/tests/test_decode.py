"""Behaviour contract for ``matriz_client._decode`` — matriz's divergent policy.

Phase 29 Plan 06 (DEC-01). matriz is the package whose decode semantics
genuinely differ from higyrus / market-data, and this suite is where the
"never harmonized in silence" requirement is actually tested. A mechanical
rewrite that made matriz behave like higyrus would pass a naive suite and
silently change published behaviour for every matriz consumer.

The seven documented differences of ``29-SEMANTICS-MATRIX.md`` row 5, each
with a dedicated test below:

1. a missing scalar stays ``None`` (never a typed zero);
2. a non-dict payload yields ``cls.empty()`` (never ``{}``-substitution);
3. a missing nested model yields that model's ``empty()``;
4. scalars pass through unvalidated (``scalar_passthrough=True``);
5. models carry no ``slots``;
6. ``empty()`` exists at all, and is silent;
7. ``UnknownFrame`` is not a ``_SafeModel`` and is exempt from extra-key
   reporting.

Plus the matriz-only **mapping axis**: a ``dict``-declared field falls back to
``{}``, and since Phase 37 its VALUES are decoded against the declared element
type (with recursion for a nested mapping hint). The canonical walker has no
``dict`` branch (higyrus and market-data declare no mapping fields), so both
halves live in ``models.py`` at the call site — see ``_apply_mapping_policy``
and the tests under "Mapping axis".

Model fixtures are declared module-locally so the suite never depends on a
shipped model's field list — a shipped model gaining or losing a field must not
be able to turn a walker regression green. The exceptions are the tests that
are *about* a shipped class's contract (``UnknownFrame``, the nine
``types.py`` aliases, the nesting precondition), which drive the real classes.
"""

from __future__ import annotations

import ast
import collections
import dataclasses
import inspect
import logging
import pathlib
from collections.abc import Iterator, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any, get_args

import pytest
from pytest_httpx import HTTPXMock

import matriz_client
from matriz_client import _decode, aio, models
from matriz_client._decode import POLICY, DecodeScope, walk_field, walk_model
from matriz_client.aio import AsyncClient
from matriz_client.client import Client
from matriz_client.exceptions import MatrizClientError, MatrizDecodeError
from matriz_client.models import UnknownFrame, _SafeModel
from matriz_client.types import (
    CFICode,
    Currency,
    MarketDataEntry,
    MarketId,
    OrderStatus,
    OrderType,
    SegmentId,
    Side,
    TimeInForce,
)

_MESSAGE = "decode divergence"

_CONTRACT_KEYS = (
    "package",
    "divergence",
    "field_path",
    "declared_type",
    "observed_type",
    "model",
)


@pytest.fixture(autouse=True)
def _pristine_decode_context() -> Iterator[None]:
    """Start every test in this module with an unbound decode mode and scope.

    Consequence of the D-03 ``.set()``-without-reset discipline: once ANY test
    in the session drives a real ``_request`` (``test_client.py`` does, dozens
    of times), the sync test context keeps that request's ``DECODE_SCOPE``
    bound. A later bare ``Model.from_api()`` would then join the stale scope
    and its already-seen ``(model, field_path, kind)`` triple would be deduped
    away — turning an assertion about a divergence record green-to-empty purely
    on test ORDER. In production the same discipline is correct and intended:
    every request rebinds a fresh scope before any decode from it happens.
    """
    mode = _decode.STRICT_DECODE.get()
    scope = _decode.DECODE_SCOPE.get()
    _decode.STRICT_DECODE.set(False)
    _decode.DECODE_SCOPE.set(None)
    try:
        yield
    finally:
        _decode.STRICT_DECODE.set(mode)
        _decode.DECODE_SCOPE.set(scope)


# ---------------------------------------------------------------------------
# Module-local model fixtures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Leaf(_SafeModel):
    """Nested leaf with bare (non-Optional) scalar declarations."""

    name: str
    count: int


@dataclass(frozen=True)
class _Bare(_SafeModel):
    """One bare declaration per scalar policy axis."""

    s: str
    i: int
    f: float
    b: bool


@dataclass(frozen=True)
class _Mapping(_SafeModel):
    """The matriz-only mapping axis the canonical walker cannot express."""

    meta: dict[str, Any] = field(default_factory=dict)
    label: str | None = None


@dataclass(frozen=True)
class _TickLike(_SafeModel):
    """Element model for the typed-mapping fixtures (Phase 37).

    Mirrors the shape of the live ``tickPriceRanges`` entry without depending on
    the shipped ``TickPriceRange`` class, so a shipped-model field change cannot
    turn an axis regression green.
    """

    lowerLimit: float | None = None
    upperLimit: float | None = None
    tick: float | None = None


@dataclass(frozen=True)
class _TypedMapping(_SafeModel):
    """One level of open keys: ``dict[str, Model]`` — the ``tickPriceRanges`` shape."""

    ranges: dict[str, _TickLike] = field(default_factory=dict)
    label: str | None = None


@dataclass(frozen=True)
class _NestedMapping(_SafeModel):
    """Two levels of open keys — the shape Plan 37-03's ``report`` field needs."""

    report: dict[str, dict[str, _TickLike]] = field(default_factory=dict)


@dataclass(frozen=True)
class _AbcMapping(_SafeModel):
    """``Mapping[str, Model]`` — the alias the SURFACE GATE steers authors toward.

    Phase 37 code review, WR-01. ``tools/check_surface_types.py`` blesses
    ``Mapping`` and ``MutableMapping`` as mapping bases so the ratchet cannot be
    bypassed by respelling ``dict[str, Any]``; the runtime axis recognised only
    ``dict``. The combination was a trap, not a gap: reddening
    ``Mapping[str, Any]`` at the gate invites the "fix" to ``Mapping[str, Model]``,
    which turned the gate green while the runtime handed back raw payload dicts.
    """

    m: Mapping[str, _TickLike] = field(default_factory=dict)


@dataclass(frozen=True)
class _MutableAbcMapping(_SafeModel):
    """``MutableMapping[str, Model]`` — the second blessed alias (WR-01)."""

    m: MutableMapping[str, _TickLike] = field(default_factory=dict)


@dataclass(frozen=True)
class _BareMapping(_SafeModel):
    """An UNPARAMETERISED ``dict`` annotation (WR-02).

    ``get_origin(dict)`` is ``None``, so this field was invisible to the axis
    while stating strictly LESS than the ``dict[str, Any]`` the axis did handle.
    The ``type: ignore`` is the point of the fixture rather than an accident:
    mypy discourages the annotation, which is exactly why nobody noticed the
    runtime hole behind it, and the gate now reddens the spelling too (CR-02).
    """

    meta: dict = field(default_factory=dict)  # type: ignore[type-arg]


@dataclass(frozen=True)
class _OptionalMapping(_SafeModel):
    """``dict[str, Model] | None`` — the nullable opt-in (WR-03).

    ``_is_mapping`` strips the optional wrapper, so this field enters the axis
    like any other mapping; what it must NOT lose on the way is the declaration
    that ``None`` is a legal value.
    """

    m: dict[str, _TickLike] | None = None


@dataclass(frozen=True)
class _Nested(_SafeModel):
    """Nested model + list-of-model, matriz's ``empty()``-flavoured defaults."""

    leaf: _Leaf = field(default_factory=_Leaf.empty)
    rows: list[_Leaf] = field(default_factory=list)
    tag: str | None = None


@dataclass(frozen=True)
class _Literals(_SafeModel):
    """Five of the nine published ``types.py`` aliases (D-09)."""

    side: Side | None = None
    ordType: OrderType | None = None
    marketId: MarketId | None = None
    status: OrderStatus | None = None
    currency: Currency | None = None


def _divergences(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == _MESSAGE]


def _pairs(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [(r.field_path, r.divergence) for r in _divergences(caplog)]  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Module surface + the policy constant (D-02 / D-07)
# ---------------------------------------------------------------------------


def test_all_exports_the_eleven_public_names() -> None:
    """The copy carries the canonical export list, unmodified."""
    assert sorted(_decode.__all__) == [
        "DECODE_SCOPE",
        "DecodePolicy",
        "DecodeScope",
        "POLICY",
        "SILENT_SINK",
        "STRICT_DECODE",
        "current_sink",
        "hints_for",
        "open_request_scope",
        "walk_field",
        "walk_model",
    ]


def test_policy_constant_is_matriz_row_of_the_semantics_matrix() -> None:
    """D-07: five of the seven axes differ from higyrus's constant, by design."""
    assert POLICY.missing_str is None
    assert POLICY.missing_int is None
    assert POLICY.missing_float is None
    assert POLICY.missing_bool is None
    assert POLICY.non_dict_model == "empty_classmethod"
    assert POLICY.scalar_passthrough is True
    assert POLICY.literal_enforced is False


def test_policy_is_not_the_higyrus_constant() -> None:
    """The 'never harmonize' guard, stated as an assertion rather than a comment."""
    higyrus_row = (
        "",
        0,
        0.0,
        False,
        "from_api_none",
        False,
        False,
    )
    matriz_row = dataclasses.astuple(POLICY)
    assert matriz_row != higyrus_row


def test_logger_name_is_this_package() -> None:
    assert _decode._LOGGER_NAME == "matriz_client"
    assert _decode._LOGGER.name == "matriz_client"


def test_context_var_names_are_package_prefixed() -> None:
    assert _decode.STRICT_DECODE.name == "matriz_client_strict_decode"
    assert _decode.DECODE_SCOPE.name == "matriz_client_decode_scope"


def test_decode_module_never_imports_models() -> None:
    """The import-cycle prohibition, checked on the AST rather than at runtime."""
    src = pathlib.Path(_decode.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    package_imports = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith("matriz_client")
    }
    assert package_imports == {"matriz_client.exceptions"}


def test_matriz_decode_error_is_a_client_error_not_an_api_error() -> None:
    err = MatrizDecodeError(".precio", "float", "str", "Trade")
    assert isinstance(err, MatrizClientError)
    assert not isinstance(err, matriz_client.PrimaryAPIError)
    assert (err.field_path, err.declared_type, err.observed_type, err.model) == (
        ".precio",
        "float",
        "str",
        "Trade",
    )


# ---------------------------------------------------------------------------
# The five divergence classes in observable mode
# ---------------------------------------------------------------------------


def test_missing_scalar_is_none(caplog: pytest.LogCaptureFixture) -> None:
    """Difference 1: a missing declared ``str`` returns ``None``, NOT ``""``.

    This is the single most tempting cell to "fix" toward higyrus. Every
    published matriz consumer that checks ``if model.field is None`` depends
    on it.
    """
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Bare.from_api({})

    assert obj.s is None
    assert obj.i is None
    assert obj.f is None
    assert obj.b is None
    # And explicitly NOT the higyrus typed zeros.
    assert obj.s != ""
    assert obj.i != 0
    assert obj.f != 0.0
    assert obj.b is not False

    assert _pairs(caplog) == [
        (".s", "missing"),
        (".i", "missing"),
        (".f", "missing"),
        (".b", "missing"),
    ]


def test_wrong_typed_scalar_passes_through_and_reports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Difference 4: ``scalar_passthrough`` — the wire value is returned as-is."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Bare.from_api({"s": 7, "i": "nope", "f": "nope", "b": "nope"})

    # ``scalar_passthrough`` means the returned value deliberately violates its
    # own declaration, so each read is widened to ``object`` before comparing.
    # mypy is right that a ``str``-declared field can never equal ``7`` — that
    # divergence between declaration and runtime value IS the property tested.
    passed_through: dict[str, object] = {"s": obj.s, "i": obj.i, "f": obj.f, "b": obj.b}
    assert passed_through == {"s": 7, "i": "nope", "f": "nope", "b": "nope"}
    assert _pairs(caplog) == [
        (".s", "type"),
        (".i", "type"),
        (".f", "type"),
        (".b", "type"),
    ]


def test_bool_payload_never_collapses_into_an_int_field(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``bool`` is an ``int`` subclass; the guard reports it and still passes through."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Bare.from_api({"s": "ok", "i": True, "f": 1.5, "b": True})

    assert obj.i is True
    assert (".i", "type") in _pairs(caplog)
    observed = {r.field_path: r.observed_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert observed[".i"] == "bool"


def test_int_into_a_float_field_widens_and_is_not_reported() -> None:
    """The ONE behavioural delta the seven policy axes do not cover.

    ``walk_field``'s ``float`` branch returns ``float(value)`` for any
    ``int | float``, *before* it consults ``scalar_passthrough``. matriz's old
    ``_convert`` had no scalar branch at all, so a wire ``10`` for a
    ``float``-declared field used to come back as the ``int`` ``10``; it now
    comes back as ``10.0``. Numerically identical (``10 == 10.0``), and it
    agrees with the field's own annotation — but it IS a type change on
    published surface, so it is pinned here rather than left to be discovered.

    Plan 02 signed this branch off deliberately: widening is a coercion, not a
    substituted default, which is why no divergence is reported for it.
    """
    order = models.Order.from_api({"orderQty": 10, "lastQty": 3})
    assert order.orderQty == 10
    assert isinstance(order.orderQty, float)
    assert order.lastQty == 3.0
    # An ``int`` into an ``int``-declared field is untouched, as before.
    assert models.MarketDataLevel.from_api({"size": 1000}).size == 1000
    assert isinstance(models.MarketDataLevel.from_api({"size": 1000}).size, int)


def test_missing_list_field_returns_empty_list_without_reporting(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A ``list[X]`` field absent from the payload stays ``[]`` and reports NOTHING.

    Phase 35, NOBJ-02 / D-13: this assertion was inverted deliberately, not
    weakened. A null or absent value on a non-optional list link is the
    legitimate shape the milestone declares, so it collapses to ``[]`` with no
    record. The wrong-TYPE half is untouched and stays pinned by the wrong-type
    tests further down this module.
    """
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Nested.from_api({"leaf": {"name": "n", "count": 1}})

    assert obj.rows == []
    assert (".rows", "missing") not in _pairs(caplog)


def test_extra_wire_key_reports_at_info_and_leaves_the_model_untouched(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Lock 3: vendor growth is INFO-level information, never a defect."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Mapping.from_api({"meta": {}, "label": "x", "brandNewField": 1})

    assert not hasattr(obj, "brandNewField")
    extras = [r for r in _divergences(caplog) if r.divergence == "extra"]  # type: ignore[attr-defined]
    assert [r.field_path for r in extras] == [".brandNewField"]  # type: ignore[attr-defined]
    assert extras[0].levelno == logging.INFO
    assert extras[0].declared_type == "-"  # type: ignore[attr-defined]


def test_non_dict_returns_empty(caplog: pytest.LogCaptureFixture) -> None:
    """Difference 2 + lock 8: ``cls.empty()``, and exactly ONE record."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Nested.from_api("garbage")

    assert obj == _Nested.empty()
    records = _divergences(caplog)
    assert len(records) == 1
    assert (records[0].field_path, records[0].divergence) == ("", "non_dict")  # type: ignore[attr-defined]
    assert records[0].observed_type == "str"  # type: ignore[attr-defined]
    # No per-field ``missing`` records leaked out from under the non-dict path.
    assert [r.divergence for r in records] == ["non_dict"]  # type: ignore[attr-defined]


def test_none_payload_behaves_as_non_dict(caplog: pytest.LogCaptureFixture) -> None:
    """A 204 / ``null`` body emits one record, not one per declared field."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Bare.from_api(None)

    assert obj == _Bare.empty()
    records = _divergences(caplog)
    assert len(records) == 1
    assert records[0].divergence == "non_dict"  # type: ignore[attr-defined]
    assert records[0].observed_type == "NoneType"  # type: ignore[attr-defined]


def test_empty_dict_is_a_dict_and_reports_per_field_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``{}`` is still a dict: per-field ``missing`` records, no ``non_dict``."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Bare.from_api({})

    kinds = {r.divergence for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert kinds == {"missing"}


def test_nested_missing_model_is_empty(caplog: pytest.LogCaptureFixture) -> None:
    """Difference 3: a missing nested model yields that model's ``empty()``."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Nested.from_api({"rows": [], "tag": "t"})

    assert obj.leaf == _Leaf.empty()
    assert obj.leaf.name is None
    assert obj.leaf.count is None


def test_nested_field_paths_are_dotted_and_index_free(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Nested.from_api({"leaf": {"name": "n"}, "rows": [{"name": "a"}, {"name": "b"}]})

    paths = [p for p, _ in _pairs(caplog)]
    assert ".leaf.count" in paths
    assert ".rows[].count" in paths
    assert not any("[0]" in p or "[1]" in p for p in paths)


# ---------------------------------------------------------------------------
# Mapping axis — matriz-only, lives at the call site (see models.py)
# ---------------------------------------------------------------------------


def test_dict_hint_branch(caplog: pytest.LogCaptureFixture) -> None:
    """A mapping-declared field with a non-mapping wire value returns ``{}``."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Mapping.from_api({"meta": "not-a-mapping", "label": "x"})

    assert obj.meta == {}
    assert (".meta", "type") in _pairs(caplog)
    declared = {r.field_path: r.declared_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    observed = {r.field_path: r.observed_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert declared[".meta"] == "dict"
    assert observed[".meta"] == "str"


def test_dict_hint_missing_key_returns_empty_mapping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Mapping.from_api({"label": "x"})

    assert obj.meta == {}
    assert (".meta", "missing") in _pairs(caplog)


def test_dict_hint_present_mapping_is_returned_verbatim(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload_meta = {"a": 1, "b": {"c": 2}}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Mapping.from_api({"meta": payload_meta, "label": "x"})

    assert obj.meta == payload_meta
    assert [p for p, _ in _pairs(caplog)] == []


def test_abc_mapping_aliases_decode_their_values_like_dict(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-01: ``Mapping``/``MutableMapping`` are handled IDENTICALLY to ``dict``.

    Measured before the fix::

        AbcMap.from_api({"m": {"0": {"tick": 1}}})  ->  AbcMap(m={'0': {'tick': 1}})

    — raw payload dicts under a ``Mapping[str, _TickLike]`` annotation, the exact
    type lie ``_mapping_value`` exists to remove.
    """
    for cls in (_AbcMapping, _MutableAbcMapping):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            obj = cls.from_api({"m": {"0": {"tick": 0.1, "lowerLimit": 2.0}}})

        assert obj.m["0"] == _TickLike(lowerLimit=2.0, upperLimit=None, tick=0.1)
        assert isinstance(obj.m["0"], _TickLike), f"{cls.__name__} handed back a raw dict"


def test_abc_mapping_absent_key_falls_back_to_empty_dict_not_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-01: the module docstring's "missing dicts become ``{}``" holds for aliases.

    Measured before the fix: ``AbcMap.from_api({}) -> AbcMap(m=None)``, which
    breaks every ``.items()`` / ``.values()`` chain the safe-access contract
    promises will never raise.
    """
    for cls in (_AbcMapping, _MutableAbcMapping):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            obj = cls.from_api({})

        assert obj.m == {}
        assert (".m", "missing") in _pairs(caplog)


def test_a_bare_dict_annotation_gets_the_full_mapping_axis(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-02: an unparameterised ``dict`` no longer bypasses the axis.

    Measured before the fix::

        models._is_mapping(dict)            -> False
        Bare.from_api({"meta": "garbage"})  -> Bare(meta='garbage')
        Bare.from_api({})                   -> Bare(meta=None)

    Three of the four guarantees the module docstring makes for a mapping field
    were void for this spelling: no ``{}`` fallback, no divergence report, and
    garbage passed through verbatim.
    """
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        garbage = _BareMapping.from_api({"meta": "garbage"})
    assert garbage.meta == {}
    assert (".meta", "type") in _pairs(caplog)

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        absent = _BareMapping.from_api({})
    assert absent.meta == {}
    assert (".meta", "missing") in _pairs(caplog)

    # The element hint of an unparameterised base is ``Any``, so a present
    # mapping still passes through verbatim — the documented behaviour for an
    # untyped mapping, now actually reachable.
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        present = _BareMapping.from_api({"meta": {"a": 1}})
    assert present.meta == {"a": 1}


def test_the_runtime_mapping_vocabulary_covers_the_gates() -> None:
    """WR-01: gate and runtime agree on what a mapping IS, not merely by accident.

    ``tools/check_surface_types.py`` and ``models._is_mapping`` are two
    independent answers to the same question; the review found them disagreeing.
    Every base the gate recognises must be a base the axis recognises, or the
    gate is steering authors into a runtime hole.
    """
    from tools.check_surface_types import _MAPPING_BASES

    unhandled = []
    for base in sorted(_MAPPING_BASES):
        resolved = {
            "dict": dict,
            "Dict": dict,
            "Mapping": Mapping,
            "MutableMapping": MutableMapping,
            "defaultdict": collections.defaultdict,
            "DefaultDict": collections.defaultdict,
            "OrderedDict": collections.OrderedDict,
        }[base]
        if not models._is_mapping(resolved[str, _TickLike]):
            unhandled.append(base)
    assert unhandled == [], (
        f"the surface gate blesses {unhandled} as mapping bases but "
        "`models._is_mapping` does not recognise them — a green gate would be "
        "steering authors into a runtime type lie (WR-01)."
    )


def test_optional_mapping_absent_stays_none_and_emits_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-03: a declared-nullable mapping can actually hold ``None``.

    Measured before the fix::

        OptMap.from_api({}) -> OptMap(m={}) + WARNING "decode divergence" (missing)

    ``walk_field`` had already returned the right answer — *"Optional[T] /
    T | None: explicit opt-in to nullable — a missing value stays None ... and is
    NOT a divergence"* — and the mapping pass was overwriting it.
    """
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _OptionalMapping.from_api({})

    assert obj.m is None
    assert _pairs(caplog) == []


def test_optional_mapping_explicit_null_stays_none_and_is_not_a_divergence(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-03: an explicit ``null`` on a nullable field is well-formed, not a defect."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _OptionalMapping.from_api({"m": None})

    assert obj.m is None
    assert _pairs(caplog) == []


def test_optional_mapping_null_is_not_fatal_under_strict_mode() -> None:
    """WR-03's teeth: the spurious ``missing`` record was FATAL under strict mode.

    ``DecodeScope.__call__`` raises on a non-exempt divergence when
    ``strict_decode`` is set, so before the fix a strict driver run crashed on a
    perfectly well-formed payload — the failure mode strict mode exists to
    surface, fabricated by the decoder itself.
    """
    _decode.STRICT_DECODE.set(True)
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())

    assert _OptionalMapping.from_api({"m": None}).m is None


def test_optional_mapping_still_reports_a_non_null_garbage_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-03's upper bound: nullable means "may be absent", never "may be anything".

    A non-``None``, non-mapping value on an optional field is NOT skipped by the
    guard: it falls through to ``_mapping_value``, substitutes ``{}`` and reports
    a ``type`` divergence exactly as the non-optional spelling does.
    """
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _OptionalMapping.from_api({"m": "garbage"})

    assert obj.m == {}
    assert (".m", "type") in _pairs(caplog)


def test_optional_mapping_present_value_decodes_its_elements(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The guard must not cost the optional spelling its element decoding."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _OptionalMapping.from_api({"m": {"0": {"tick": 0.5}}})

    assert obj.m is not None
    assert obj.m["0"] == _TickLike(lowerLimit=None, upperLimit=None, tick=0.5)


def test_convert_shim_inherits_the_nullable_guard() -> None:
    """WR-03: the shim answers the same thing ``from_api`` does for one annotation.

    The non-optional pin from F-17 is asserted alongside it, because the whole
    risk of touching the shim is moving that one.
    """
    assert models._convert(dict[str, Any] | None, None) is None
    assert models._convert(dict[str, Any], None) == {}


def test_tickPriceRanges_undeclared_inner_key_is_one_non_fatal_extra(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-37-08 (accept): the closed roster DISCARDS extras but never hides them.

    ``TickPriceRange``'s three keys are exactly what the committed capture shows.
    A fourth key the vendor adds later is dropped from the model, reported as an
    ``extra`` divergence attributed to ``TickPriceRange``, and — lock 4 — is NOT
    fatal even under strict mode, because vendor field growth is not our outage.
    """
    _decode.STRICT_DECODE.set(True)
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        detail = models.InstrumentDetail.from_api(
            {"tickPriceRanges": {"0": {"tick": 0.1, "vendorNew": 1}}}
        )

    assert detail.tickPriceRanges["0"].tick == 0.1
    assert not hasattr(detail.tickPriceRanges["0"], "vendorNew")
    extras = [r for r in _divergences(caplog) if r.divergence == "extra"]  # type: ignore[attr-defined]
    assert len(extras) == 1
    # WR-04: the open key is a DATA segment and no longer enters the path; the
    # index-free ``{}`` marker is what makes N identically-diverging entries
    # collapse into one record (lock 5), exactly as ``[]`` does for lists.
    assert extras[0].field_path == ".tickPriceRanges{}.vendorNew"  # type: ignore[attr-defined]
    assert extras[0].model == "TickPriceRange"  # type: ignore[attr-defined]


def test_shipped_mapping_fields_still_default_to_empty_dict() -> None:
    """The THREE shipped mapping fields — the ones ``test_models.py`` pins.

    Was four until Phase 37 D-02 demoted ``AccountReport.portfolio`` to a
    ``float | None`` scalar; its assertion is kept here, inverted, because this
    is where the old ``{}`` claim lived and an inverted assertion records the
    change better than a deleted one.
    """
    assert models.InstrumentDetail.from_api({}).tickPriceRanges == {}
    assert models.DetailedPosition.from_api({"account": "x"}).report == {}
    report = models.AccountReport.from_api({"accountName": "x"})
    # D-02: NOT ``{}`` any more — an absent scalar leaf answers ``None``.
    assert report.portfolio is None
    assert report.detailedAccountReports == {}


def test_every_nested_mapping_carrying_model_decodes_its_maps() -> None:
    """Every mapping-carrying model reachable as a nested field type decodes its maps.

    **Supersedes ``test_no_mapping_carrying_model_is_ever_a_nested_field_type``
    (quick 261228-lg1, matriz-client 0.5.0).** That guard pinned a PRECONDITION:
    ``walk_field`` recurses into a nested model through ``walk_model`` directly,
    so ``models.py``'s post-walk mapping pass was bypassed for a model reached
    as another model's field, and the guard failed the day a plan nested one.
    The live bbsa account report observed with 0.4.0 is that day:
    ``DetailedAccountReport.availableToOperate.cash.detailedCash`` and
    ``.currencyBalance.detailedCurrencyBalance`` are open-keyed currency maps
    at depth 3 and 4. "Move the pass into the walker" is not available because
    ``_decode.py`` is byte-identical across five paquetes and CI hashes it, so
    the mapping axis in ``models.py`` was made depth-agnostic instead
    (``_apply_mapping_policy`` descends into nested carriers, rebuilding them
    with ``dataclasses.replace``). The old precondition is therefore no longer
    needed, and its inverse is what this test asserts.

    History kept from the superseded guard: its walk became DEPTH-AGNOSTIC in
    the Phase 37 code review (WR-08) after F-11 measured that a one-level walk
    of ``__args__`` missed ``dict[str, dict[str, InstrumentPositionReport]]``'s
    leaf. ``_model_types_in`` below is that same depth-agnostic walk, kept
    verbatim, so the capability is asserted for every nested carrier at any
    depth without naming classes.
    """

    def _model_types_in(hint: Any) -> Iterator[type]:
        """Every ``_SafeModel`` subclass reachable anywhere inside ``hint``.

        Recurses through ``get_args`` at any depth, so ``dict[str, dict[str,
        Model]]``, ``list[dict[str, Model]]`` and any future container yield the
        leaf without the walk needing to know the container's shape.
        """
        inner = models._strip_optional(hint)
        if (
            isinstance(inner, type)
            and dataclasses.is_dataclass(inner)
            and issubclass(inner, _SafeModel)
        ):
            yield inner
            return
        for arg in get_args(inner):
            yield from _model_types_in(arg)

    shipped = [
        obj
        for obj in vars(models).values()
        if isinstance(obj, type) and dataclasses.is_dataclass(obj) and issubclass(obj, _SafeModel)
    ]
    # Fase 32 WR-10: `# type: ignore[arg-type]` acotado, no `cast(Any, cls)` (ver
    # el historial de la guarda reemplazada: el error es la firma de `__hash__`
    # de `type[_SafeModel]` contra `Hashable` en el wrapper `lru_cache`).
    carriers = {
        cls
        for cls in shipped
        if any(models._is_mapping(h) for h in _decode.hints_for(cls).values())  # type: ignore[arg-type]
    }
    assert carriers, "expected at least InstrumentDetail / DetailedPosition / AccountReport"

    nested_types = {
        nested
        for cls in shipped
        for hint in _decode.hints_for(cls).values()  # type: ignore[arg-type]
        for nested in _model_types_in(hint)
    }
    # Non-vacuity: the depth-2 leaves stay in the walked set, and the new
    # currency-map carriers are both nested AND carriers.
    names = {t.__name__ for t in nested_types}
    assert {"InstrumentPositionReport", "DetailedAccountReport"} <= names
    nested_carriers = carriers & nested_types
    assert {c.__name__ for c in nested_carriers} >= {"AvailableToOperateCash", "CurrencyBalance"}

    for carrier in nested_carriers:
        # Reached through an outer model that declares it as a nested field:
        # the walker builds it without ``from_api``, so this is the path the
        # depth-agnostic pass has to cover.
        for outer in shipped:
            hints = _decode.hints_for(outer)  # type: ignore[arg-type]
            for fname, hint in hints.items():
                if models._strip_optional(hint) is not carrier:
                    continue
                built = outer.from_api({fname: {}})
                inner = getattr(built, fname)
                assert isinstance(inner, carrier)
                for f in dataclasses.fields(carrier):
                    if models._is_mapping(_decode.hints_for(carrier)[f.name]):
                        assert getattr(inner, f.name) == {}, (outer.__name__, fname, f.name)


# ---------------------------------------------------------------------------
# Quick 261228-lg1 (0.5.0) — Order.accountId wire unwrap (option b)
# ---------------------------------------------------------------------------


def test_order_accountId_object_is_unwrapped_silently(caplog: pytest.LogCaptureFixture) -> None:
    """``{"id": "5208"}`` decodes to the declared ``str``, with no divergence."""
    payload: dict[str, Any] = {"accountId": {"id": "5208"}}
    snapshot = {"accountId": {"id": "5208"}}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api(payload)

    assert order.accountId == "5208"
    assert isinstance(order.accountId, str)
    assert _divergences(caplog) == []
    assert payload == snapshot, "the caller's payload must never be mutated"


def test_order_accountId_plain_string_still_decodes(caplog: pytest.LogCaptureFixture) -> None:
    """The plain-string form stays accepted, silently (backwards compatible)."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api({"accountId": "5208"})

    assert order.accountId == "5208"
    assert _divergences(caplog) == []


def test_order_report_accountId_is_unwrapped_through_the_walker(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The WS path: ``orderReport`` is built by the walker without ``from_api``."""
    payload: dict[str, Any] = {"type": "or", "orderReport": {"accountId": {"id": "30"}}}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        frame = models.ExecutionReportFrame.from_api(payload)

    assert frame.orderReport.accountId == "30"
    assert _divergences(caplog) == []
    assert payload == {"type": "or", "orderReport": {"accountId": {"id": "30"}}}


@pytest.mark.parametrize("wrapper", [{"id": "1", "x": 2}, {"foo": 1}, {}])
def test_order_accountId_unknown_object_shape_is_still_reported(
    caplog: pytest.LogCaptureFixture, wrapper: dict[str, Any]
) -> None:
    """Only an object whose key set is exactly ``{"id"}`` is unwrapped (T-lg1-01)."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api({"accountId": wrapper})

    assert (".accountId", "type") in _pairs(caplog)
    assert order.accountId == wrapper  # type: ignore[comparison-overlap]  # scalar_passthrough


def test_order_accountId_non_str_id_is_unwrapped_then_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``{"id": 5208}`` unwraps to ``5208`` and the walker's str check reports it."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        order = models.Order.from_api({"accountId": {"id": 5208}})

    assert order.accountId == 5208  # type: ignore[comparison-overlap]  # scalar_passthrough
    assert _pairs(caplog) == [(".accountId", "type")]


def test_order_list_accountId_is_unwrapped_in_every_element() -> None:
    """A ``list[Model]`` hint is normalized element by element."""

    @dataclass(frozen=True)
    class _Orders(_SafeModel):
        orders: list[models.Order] = field(default_factory=list)

    payload: dict[str, Any] = {"orders": [{"accountId": {"id": "1"}}, {"accountId": "2"}]}
    obj = _Orders.from_api(payload)

    assert [o.accountId for o in obj.orders] == ["1", "2"]
    assert payload["orders"][0] == {"accountId": {"id": "1"}}


# ---------------------------------------------------------------------------
# Quick 261228-lg1 (0.5.0) — depth-agnostic mapping pass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _DeepInner(_SafeModel):
    m: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class _DeepMid(_SafeModel):
    inner: _DeepInner = field(default_factory=_DeepInner.empty)
    label: str | None = None


@dataclass(frozen=True)
class _DeepOuter(_SafeModel):
    entries: dict[str, _DeepMid] = field(default_factory=dict)


@dataclass(frozen=True)
class _DeepTyped(_SafeModel):
    leaves: dict[str, _TickLike] = field(default_factory=dict)


@dataclass(frozen=True)
class _DeepTypedHolder(_SafeModel):
    holder: _DeepTyped = field(default_factory=_DeepTyped.empty)


def test_nested_leaf_map_is_decoded(caplog: pytest.LogCaptureFixture) -> None:
    """A ``dict[str, float]`` at depth 3 is decoded (``int`` widened to ``float``)."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _DeepOuter.from_api({"entries": {"0": {"inner": {"m": {"a": 1, "b": 2.5}}}}})

    m = obj.entries["0"].inner.m
    assert m == {"a": 1.0, "b": 2.5}
    assert isinstance(m["a"], float)
    assert _divergences(caplog) == []


def test_nested_absent_map_answers_empty_dict(caplog: pytest.LogCaptureFixture) -> None:
    """An absent nested map is ``{}``, never ``None`` (the 0.4.0 passthrough bug)."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _DeepOuter.from_api({"entries": {"0": {"inner": {}}}})

    assert obj.entries["0"].inner.m == {}


def test_nested_non_dict_map_reports_one_type_record_rooted_at_outer_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A non-dict nested map answers ``{}`` plus ONE ``type`` record, outer-rooted."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _DeepOuter.from_api({"entries": {"0": {"inner": {"m": "nope"}}}})

    assert obj.entries["0"].inner.m == {}
    assert _pairs(caplog) == [(".entries{}.inner.m", "type")]
    (record,) = _divergences(caplog)
    assert record.model == "_DeepInner"  # type: ignore[attr-defined]


@pytest.mark.parametrize("inner", [None, "absent"])
def test_nested_null_or_absent_model_emits_nothing(
    caplog: pytest.LogCaptureFixture, inner: str | None
) -> None:
    """Lock 8 / NOBJ-02: a null or absent nested object reports NOTHING."""
    mid: dict[str, Any] = {"label": "x"} if inner == "absent" else {"inner": None, "label": "x"}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _DeepOuter.from_api({"entries": {"0": mid}})

    assert obj.entries["0"].inner.m == {}
    assert _divergences(caplog) == []


def test_nested_mapping_of_models_yields_instances(caplog: pytest.LogCaptureFixture) -> None:
    """``dict[str, Model]`` at depth >= 2 yields model instances, not raw dicts."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _DeepTypedHolder.from_api({"holder": {"leaves": {"0": {"tick": 1}}}})

    leaf = obj.holder.leaves["0"]
    assert isinstance(leaf, _TickLike)
    assert leaf.tick == 1.0
    assert _divergences(caplog) == []


def test_nested_carrier_empty_is_chain_safe() -> None:
    """``empty()`` of a carrier-of-carriers answers ``{}`` for every nested map."""
    assert _DeepTypedHolder.empty().holder.leaves == {}
    assert not _DeepTypedHolder.empty()


# ---------------------------------------------------------------------------
# Mapping axis, Phase 37 — element typing + recursion (D-05 / D-06)
# ---------------------------------------------------------------------------


def test_typed_mapping_values_decode_into_models(caplog: pytest.LogCaptureFixture) -> None:
    """A ``dict[str, Model]`` field yields model instances, not raw dicts.

    The inversion of the bug: before Phase 37 the axis returned the incoming dict
    verbatim, so every value arrived as the raw payload dict — the walker has no
    ``dict`` branch to decode them for it (D-06).
    """
    payload = {"ranges": {"0": {"lowerLimit": 0, "tick": 0.1, "upperLimit": None}}, "label": "x"}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _TypedMapping.from_api(payload)

    assert isinstance(obj.ranges["0"], _TickLike)
    # Silently widened ``int`` -> ``float`` by the walker's float arm, which
    # widens BEFORE consulting ``scalar_passthrough`` — no divergence.
    assert obj.ranges["0"].lowerLimit == 0.0
    assert isinstance(obj.ranges["0"].lowerLimit, float)
    assert obj.ranges["0"].tick == 0.1
    assert obj.ranges["0"].upperLimit is None
    assert obj.label == "x"
    assert _divergences(caplog) == []


def test_typed_mapping_recurses_on_a_nested_mapping_hint(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``dict[str, dict[str, Model]]`` decodes to models at depth 2 (Plan 37-03's shape)."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _NestedMapping.from_api({"report": {"OUTER": {"0": {"tick": 0.05}}}})

    inner = obj.report["OUTER"]
    assert isinstance(inner, dict)
    assert isinstance(inner["0"], _TickLike)
    assert inner["0"].tick == 0.05
    assert _divergences(caplog) == []


def test_nested_mapping_divergence_path_marks_both_open_key_levels(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A divergence two levels down names its field and both open-key levels.

    Phase 37 code review, WR-04, changed the segment from the KEY to an
    index-free ``{}`` marker — the counterpart of the walker's ``[]`` for list
    elements. This assertion is no weaker than the one it replaces (still an
    exact full-path match); what it pins is the corrected path. An open-keyed
    mapping is an unbounded axis exactly like a list, and interpolating the key
    opted the axis out of lock 5's dedupe collapse.
    """
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _NestedMapping.from_api({"report": {"OUTER": {"0": {"tick": "nope"}}}})

    paths = [p for p, _ in _pairs(caplog)]
    assert ".report{}{}.tick" in paths


def test_the_axis_emits_through_the_sink_it_was_handed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-37-10: the axis never reaches for ``current_sink()``.

    A bound, EMITTING scope is in place; the axis is handed ``SILENT_SINK``
    instead. If it resolved its own sink the divergence below would be reported.
    """
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        out = models._mapping_value(
            {"0": {"tick": "nope"}},
            _TickLike,
            path=".ranges",
            model="_TypedMapping",
            sink=_decode.SILENT_SINK,
        )

    assert isinstance(out["0"], _TickLike)
    assert out["0"].tick == "nope"  # type: ignore[comparison-overlap]  # scalar_passthrough=True keeps the wire value
    assert _divergences(caplog) == []


def test_the_axis_helpers_never_reference_current_sink() -> None:
    """T-37-10, stated structurally: ``current_sink`` belongs to ``from_api`` alone."""
    tree = ast.parse(pathlib.Path(models.__file__).read_text(encoding="utf-8"))
    total = sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "current_sink"
    )
    owners = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(sub, ast.Attribute) and sub.attr == "current_sink" for sub in ast.walk(node)
        )
    }
    assert owners == {"from_api"}
    assert total == 1


def test_typed_mapping_dedupes_within_one_scope(caplog: pytest.LogCaptureFixture) -> None:
    """Lock 5 still fires through the axis: one scope, one record for one triple."""
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())
    payload = {"ranges": {"0": {"tick": "nope"}}}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _TypedMapping.from_api(payload)
        first = len(_divergences(caplog))
        _TypedMapping.from_api(payload)
        second = len(_divergences(caplog))

    assert first == 1
    assert second == first, "the second decode joined the same scope and deduped"


def test_non_dict_payload_on_a_mapping_carrier_emits_one_terminal_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Lock 8 survives the retype: no per-field record on top of ``non_dict``."""
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _TypedMapping.from_api(None)

    assert [kind for _, kind in _pairs(caplog)] == ["non_dict"]
    assert obj == _TypedMapping.empty()
    assert obj.ranges == {}


def test_typed_mapping_non_dict_value_still_substitutes_and_reports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The preserved container contract, now on an element-TYPED field."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _TypedMapping.from_api({"ranges": "not-a-mapping"})

    assert obj.ranges == {}
    declared = {r.field_path: r.declared_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    observed = {r.field_path: r.observed_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert (".ranges", "type") in _pairs(caplog)
    assert declared[".ranges"] == "dict"
    assert observed[".ranges"] == "str"


def test_typed_mapping_non_dict_value_is_fatal_under_strict_mode() -> None:
    """Strict mode is still fatal on the container record, as on every other axis."""
    _decode.STRICT_DECODE.set(True)
    with pytest.raises(MatrizDecodeError):
        _TypedMapping.from_api({"ranges": "not-a-mapping"})


def test_convert_shim_inherits_the_element_routing(caplog: pytest.LogCaptureFixture) -> None:
    """F-17: the shim gets the new routing rather than bypassing it."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        out = models._convert(dict[str, _TickLike], {"0": {"tick": 0.1}})

    assert isinstance(out["0"], _TickLike)
    assert out["0"].tick == 0.1
    # And the legacy bare hint still answers ``{}`` for ``None`` (test_convert_shim_still_coerces).
    assert models._convert(dict[str, Any], None) == {}


# ---------------------------------------------------------------------------
# Risk mapping — ``DetailedPosition.report`` at TWO levels (Phase 37, D-07)
# ---------------------------------------------------------------------------

# PROVENANCE: the VALUES below are transcribed from the vendor sample
# ``packages/matriz-client/documentation/Primary-API.md:1701-1791`` (the
# ``GET /rest/risk/detailedPosition/REM7374`` sample), trimmed to the first of
# its two symbols. The ROSTER they exercise was measured live on bbsa in 0.5.3
# (quick 261228-ozz): ``detailedPositions`` is now modelled as
# ``DetailedPositionItem``; only the vendor-only ``detailedDailyDiff`` (never
# observed live) remains unmodelled. Live-shape tests: ``test_live_shapes_0_5_3.py``.
#
# The body is ENVELOPED under ``detailedPosition`` in the doc; these fixtures
# drive ``DetailedPosition.from_api`` directly, i.e. the already-unwrapped
# inner object, because Plan 37-01 ratified ``strict-unwrap`` — the parser is
# what removes the envelope, and a flat body raises ``PrimaryAPIError`` there
# rather than reaching the model at all.
_VENDOR_REPORT_SYMBOL = "SOJ.ROS/MAY23 380 C"

#: The ``detailedPositions`` subtree (``Primary-API.md:1710-1744``). Since
#: 0.5.3 the array element decodes to ``DetailedPositionItem`` (live-measured);
#: the vendor-only ``detailedDailyDiff`` inside it was never observed live and
#: must arrive as the single non-fatal ``extra`` divergence, not an invented model.
_VENDOR_REPORT_LEAF: dict[str, Any] = {
    "detailedPositions": [
        {
            "symbolReference": "SOJ.ROS/MAY23 380 C",
            "contractType": "FUTURE_OPTION_CALL",
            "totalCurrentSize": -2,
            "detailedDailyDiff": {"totalDailyDiff": -100},
        }
    ],
    # The declared roster — ``Primary-API.md:1745-1747``.
    "instrumentInitialSize": -2,
    "instrumentFilledSize": 0,
    "instrumentCurrentSize": -2,
}

_VENDOR_DETAILED_POSITION: dict[str, Any] = {
    "account": "REM7374",
    "totalDailyDiffPlain": -184777,
    "totalMarketValue": 60240,
    "report": {"FUTURE_OPTION_CALL": {_VENDOR_REPORT_SYMBOL: _VENDOR_REPORT_LEAF}},
    # ``lastCalculation`` (``:1791``) is an epoch-ms ``int``. It used to be
    # omitted here because 0.5.2 declared it ``str``; since 0.5.3 it is declared
    # ``int | None`` and decodes silently, so it is included.
    "lastCalculation": 1669996836647,
}

# How the two open-key levels of ``report`` appear in a ``field_path``.
#
# Phase 37 code review, WR-04: they appear as index-free ``{}`` markers, NOT as
# the keys themselves. An open-keyed mapping is an unbounded axis exactly like a
# list, so it gets the same treatment the walker gives a list index — which is
# what makes lock 5's dedupe collapse fire on it. Interpolating the symbol used
# to produce one record PER SYMBOL for a fact that is true of the field.
#
# The ``_decode._safe_key`` sanitisation this constant used to encode (lock 11:
# a key carrying ``.``, ``/`` or a newline could forge a path segment or a log
# line) is no longer reachable from this axis, because no payload key reaches a
# path from it at all. The walker still applies it where a wire key genuinely
# does enter a path — on ``extra`` keys.
_REPORT_OPEN_KEYS = "{}{}"


def test_detailed_position_report_decodes_the_vendor_sample_at_depth_two() -> None:
    """``report[contractType][symbol]`` yields a model, not a raw dict, at BOTH levels."""
    obj = models.DetailedPosition.from_api(_VENDOR_DETAILED_POSITION)

    assert set(obj.report) == {"FUTURE_OPTION_CALL"}
    inner = obj.report["FUTURE_OPTION_CALL"]
    assert isinstance(inner, dict)
    assert set(inner) == {_VENDOR_REPORT_SYMBOL}

    leaf = inner[_VENDOR_REPORT_SYMBOL]
    assert isinstance(leaf, models.InstrumentPositionReport)
    # Silently widened ``int`` -> ``float`` by the walker's float arm.
    assert leaf.instrumentInitialSize == -2.0
    assert isinstance(leaf.instrumentInitialSize, float)
    assert leaf.instrumentFilledSize == 0.0
    assert leaf.instrumentCurrentSize == -2.0


def test_report_detailedPositions_decodes_and_detailedDailyDiff_is_one_non_fatal_extra(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """0.5.3: ``detailedPositions`` decodes to models; the vendor-only subtree is REPORTED.

    Inverted from Phase 37's D-07 lock: ``detailedPositions`` was measured live
    (quick 261228-ozz) and is modelled as ``DetailedPositionItem``. The
    ``detailedDailyDiff`` object inside each element was never observed live, so
    it is the single non-fatal ``extra`` (T-37-12), even under strict mode.
    """
    _decode.STRICT_DECODE.set(True)
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = models.DetailedPosition.from_api(_VENDOR_DETAILED_POSITION)

    leaf = obj.report["FUTURE_OPTION_CALL"][_VENDOR_REPORT_SYMBOL]
    assert len(leaf.detailedPositions) == 1
    item = leaf.detailedPositions[0]
    assert isinstance(item, models.DetailedPositionItem)
    assert item.symbolReference == _VENDOR_REPORT_SYMBOL
    assert item.totalCurrentSize == -2.0
    assert obj.lastCalculation == 1669996836647
    divergences = _divergences(caplog)
    assert len(divergences) == 1
    extra = divergences[0]
    assert extra.divergence == "extra"  # type: ignore[attr-defined]
    assert extra.model == "DetailedPositionItem"  # type: ignore[attr-defined]
    assert (
        extra.field_path  # type: ignore[attr-defined]
        == f".report{_REPORT_OPEN_KEYS}.detailedPositions[].detailedDailyDiff"
    )


def test_report_divergence_path_marks_both_open_key_levels(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The path names the field and both open-key levels, not the keys (WR-04)."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        models.DetailedPosition.from_api(
            {
                "report": {
                    "FUTURE_OPTION_CALL": {_VENDOR_REPORT_SYMBOL: {"instrumentFilledSize": "x"}}
                }
            }
        )

    paths = [p for p, _ in _pairs(caplog)]
    assert f".report{_REPORT_OPEN_KEYS}.instrumentFilledSize" in paths


def test_an_n_key_mapping_emits_o1_records_not_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-04's measurement, turned into a lock: record count is O(1) in key count.

    The review measured 1000 records for a 500-symbol ``report`` carrying two
    identically-diverging facts per leaf, where the equivalent ``list[Model]``
    shape produces 2. Back then the (then unmodelled) ``detailedPositions``
    extra fired for EVERY leaf, so this was live: every real
    ``get_detailed_positions`` call flooded the package logger in proportion to
    the account's position count. Since 0.5.3 ``detailedPositions`` is declared,
    so the fixture uses an undeclared synthetic key (``vendorNew``) instead.

    Two sizes are decoded rather than one absolute bound asserted, so the test
    fails on a REGRESSION TO O(N) rather than on a change in how many distinct
    facts a leaf happens to carry.
    """
    counts = []
    for n in (5, 200):
        _decode.DECODE_SCOPE.set(_decode.DecodeScope())
        caplog.clear()
        payload = {
            "report": {
                "FUTURE_OPTION_CALL": {
                    f"SYM{i}": {"vendorNew": 1, "instrumentFilledSize": "x"} for i in range(n)
                }
            }
        }
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            models.DetailedPosition.from_api(payload)
        counts.append(len(_divergences(caplog)))

    assert counts[0] == counts[1], (
        f"record count grew with key count ({counts[0]} -> {counts[1]}): an "
        "open-keyed mapping is an unbounded axis and must collapse under lock 5 "
        "exactly as a list does."
    )
    # Two facts about the leaf: the undeclared `vendorNew` extra and the
    # non-numeric `instrumentFilledSize`. Both are true of the FIELD, so both
    # are reported once regardless of how many symbols carry them.
    assert counts[0] == 2


def test_report_non_dict_still_substitutes_and_reports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The container contract survives the retype: ``{}`` plus exactly one record."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = models.DetailedPosition.from_api({"account": "x", "report": "not-a-mapping"})

    assert obj.report == {}
    assert (".report", "type") in _pairs(caplog)


def test_report_non_dict_is_fatal_under_strict_mode() -> None:
    _decode.STRICT_DECODE.set(True)
    with pytest.raises(MatrizDecodeError):
        models.DetailedPosition.from_api({"account": "x", "report": "not-a-mapping"})


def test_report_chain_over_two_open_key_levels_never_raises() -> None:
    """T-37-13: no payload shape makes an attribute chain through ``report`` raise."""
    for payload in (
        {"account": "x"},
        {"report": None},
        {"report": "not-a-mapping"},
        {"report": {"FUTURE_OPTION_CALL": "not-a-mapping"}},
        {"report": {"FUTURE_OPTION_CALL": {_VENDOR_REPORT_SYMBOL: None}}},
        _VENDOR_DETAILED_POSITION,
    ):
        obj = models.DetailedPosition.from_api(payload)
        for outer in obj.report.values():
            for leaf in outer.values():
                assert leaf.instrumentCurrentSize is None or isinstance(
                    leaf.instrumentCurrentSize, float
                )


# ---------------------------------------------------------------------------
# Risk mapping — ``AccountReport`` at ONE level + ``portfolio`` as a scalar
# (Phase 37, D-02 / D-07)
# ---------------------------------------------------------------------------

# PROVENANCE: **vendor-documented, UNMEASURED**, exactly as for ``report``
# above. Transcribed from ``documentation/Primary-API.md:1817-1895`` (the
# ``GET /rest/risk/accountReport/REM7374`` sample). No live capture of this
# endpoint exists and none can be produced while ``LIVE-MATZ-33`` stands.
# Destination for real verification: Phase 39 / ``LIVE-NOBJ-01``.
#
# ``detailedAccountReports`` is ONE level of open keys (``:1826-1890``), NOT
# two — the asymmetry with ``report`` is measured (37-RESEARCH F-7/F-8) and must
# not be collapsed in either direction.
_VENDOR_ACCOUNT_ENTRY: dict[str, Any] = {
    # Deferred per D-07 until 0.5.0; modelled since quick 261228-lg1
    # (``:1828-1859`` and ``:1860-1887``). Only ``credit`` stays unmodelled and
    # must arrive as a non-fatal ``extra`` divergence.
    "currencyBalance": {"detailedCurrencyBalance": {"ARS": {"consumed": 0, "available": 1}}},
    # ``detailedCash`` (``:1863-1873``) is carried since 0.5.0: it is a declared
    # map now, and an ABSENT map inside a present object is a ``missing``
    # divergence (fatal under strict), exactly as for a top-level map.
    "availableToOperate": {
        "cash": {"totalCash": 103250600, "detailedCash": {"ARS": 100000000, "USD D": 10000}},
        "movements": 0,
        "credit": None,
    },
    # The declared roster — ``Primary-API.md:1888``.
    "settlementDate": 1669950000000,
}

_VENDOR_ACCOUNT_DATA: dict[str, Any] = {
    "accountName": "REM7374",
    "marketMember": "PrimaryVenture",
    "marketMemberIdentity": "PMYVTR",
    "collateral": 0,
    "margin": 2923811.299985,
    "availableToCollateral": 100202251.700015,
    "detailedAccountReports": {"0": _VENDOR_ACCOUNT_ENTRY},
    # D-02 evidence: a NUMBER at ``:1894``, not an object — and the same value
    # appears as ``totalMarketValue`` for the same account in the
    # detailed-position sample (``:1706``), which is what makes "account market
    # value" the reading rather than "an object we failed to model".
    "portfolio": 60240,
    "ordersMargin": 0,
    "currentCash": 103065823,
    "dailyDiff": -184777,
    "uncoveredMargin": 0,
    # ``hasError`` / ``errorDetail`` / ``lastCalculation`` (``:1891-1893``) are
    # DELIBERATELY omitted. Before 0.5.0 none was a declared ``AccountReport``
    # field; ``hasError`` and ``lastCalculation`` are declared now, but
    # ``errorDetail`` is not and would add an OUTER ``extra`` record that blurs
    # the inner-extra count the strict-mode test below asserts. The live-shape
    # tests (``test_live_shapes_0_5_0.py``) cover the declared two. Their
    # absence here is not a claim that the vendor omits them.
}


def test_account_report_detailedAccountReports_decodes_the_vendor_sample_at_one_level() -> None:
    """ONE level of open keys: the entry is a model, not a mapping of models (F-7)."""
    obj = models.AccountReport.from_api(_VENDOR_ACCOUNT_DATA)

    assert set(obj.detailedAccountReports) == {"0"}
    entry = obj.detailedAccountReports["0"]
    assert isinstance(entry, models.DetailedAccountReport)
    assert not isinstance(entry, dict)
    assert entry.settlementDate == 1669950000000


def test_detailedAccountReports_remaining_unmodelled_key_is_a_non_fatal_extra(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-37-12 after 0.5.0: only the still-unmodelled ``credit`` is an extra.

    Was ``test_detailedAccountReports_deferred_objects_are_non_fatal_extras``,
    which pinned the two D-07-deferred subtrees (``currencyBalance`` and
    ``availableToOperate``) as ``extra`` records of ``DetailedAccountReport``.
    Quick 261228-lg1 models both from the live bbsa shape, so the expected
    extras are recomputed from the fixture: the only key it carries that no
    model declares is ``availableToOperate.credit`` (``null`` in the vendor
    sample, type unknown, deliberately not modelled). Strict mode stays
    non-fatal for it.
    """
    _decode.STRICT_DECODE.set(True)
    _decode.DECODE_SCOPE.set(_decode.DecodeScope())
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = models.AccountReport.from_api(_VENDOR_ACCOUNT_DATA)

    entry = obj.detailedAccountReports["0"]
    assert isinstance(entry.currencyBalance, models.CurrencyBalance)
    assert isinstance(
        entry.currencyBalance.detailedCurrencyBalance["ARS"], models.CurrencyBalanceDetail
    )
    assert entry.availableToOperate.cash.totalCash == 103250600.0
    assert not hasattr(entry.availableToOperate, "credit")
    extras = [r for r in _divergences(caplog) if r.divergence == "extra"]  # type: ignore[attr-defined]
    # WR-04: ONE level of open keys here (vs. two on ``report``), rendered as the
    # index-free ``{}`` marker rather than the key itself.
    assert {r.field_path for r in extras} == {  # type: ignore[attr-defined]
        ".detailedAccountReports{}.availableToOperate.credit",
    }
    assert {r.model for r in extras} == {"AvailableToOperate"}  # type: ignore[attr-defined]
    assert [r for r in _divergences(caplog) if r.divergence != "extra"] == []  # type: ignore[attr-defined]


def test_account_report_portfolio_decodes_as_a_float_scalar(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """D-02: ``60240`` is an account market value, silently widened to ``60240.0``."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = models.AccountReport.from_api(_VENDOR_ACCOUNT_DATA)

    assert obj.portfolio == 60240.0
    assert isinstance(obj.portfolio, float)
    assert ".portfolio" not in [p for p, _ in _pairs(caplog)]


def test_account_report_portfolio_absent_is_none_not_an_empty_mapping() -> None:
    """The inversion D-02 causes: an absent scalar leaf is ``None``, never ``{}``."""
    assert models.AccountReport.from_api({"accountName": "x"}).portfolio is None


def test_portfolio_non_numeric_reports_a_type_divergence_and_is_fatal_under_strict(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-37-14: a malformed amount is now REPORTED instead of silently becoming ``{}``."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        models.AccountReport.from_api({"accountName": "x", "portfolio": "not-a-number"})

    declared = {r.field_path: r.declared_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert (".portfolio", "type") in _pairs(caplog)
    assert declared[".portfolio"] == "float"

    _decode.STRICT_DECODE.set(True)
    with pytest.raises(MatrizDecodeError):
        models.AccountReport.from_api({"accountName": "x", "portfolio": "not-a-number"})


def test_the_mapping_axis_touches_exactly_one_field_on_account_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-02, stated executably: ``portfolio`` LEFT the mapping axis.

    This is what stops a future reader from re-adding it. If ``portfolio`` were
    still ``dict``-declared, the axis would visit two fields here.
    """
    seen: list[str] = []
    real = models._mapping_value

    def spy(value: Any, element: Any, *, path: str, model: str, sink: Any) -> Any:
        seen.append(path)
        return real(value, element, path=path, model=model, sink=sink)

    monkeypatch.setattr(models, "_mapping_value", spy)
    models.AccountReport.from_api(_VENDOR_ACCOUNT_DATA)

    # Quick 261228-lg1: the axis is depth-agnostic now, so it also visits the
    # nested currency maps of each entry. The TOP-LEVEL claim is unchanged:
    # exactly one ``AccountReport`` field, and never ``portfolio``.
    assert [p for p in seen if "{}" not in p] == [".detailedAccountReports"]
    assert sorted(p for p in seen if "{}" in p) == [
        ".detailedAccountReports{}.availableToOperate.cash.detailedCash",
        ".detailedAccountReports{}.currencyBalance.detailedCurrencyBalance",
    ]
    assert not any("portfolio" in p for p in seen)


def test_account_report_chain_never_raises_for_any_payload_shape() -> None:
    """T-37-13 for the one-level container."""
    for payload in (
        {"accountName": "x"},
        {"detailedAccountReports": None},
        {"detailedAccountReports": "not-a-mapping"},
        {"detailedAccountReports": {"0": None}},
        _VENDOR_ACCOUNT_DATA,
    ):
        obj = models.AccountReport.from_api(payload)
        for entry in obj.detailedAccountReports.values():
            assert entry.settlementDate is None or isinstance(entry.settlementDate, int)


# ---------------------------------------------------------------------------
# ``empty()`` is silent (T-29-33)
# ---------------------------------------------------------------------------


def test_empty_emits_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """Difference 6: ``empty()`` builds defaults, it does not decode wire data."""
    _decode.STRICT_DECODE.set(True)
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Nested.empty()
        bare = _Bare.empty()
        mapping = _Mapping.empty()

    assert _divergences(caplog) == []
    assert obj.leaf == _Leaf.empty()
    assert obj.rows == []
    assert bare.s is None
    assert mapping.meta == {}


def test_empty_is_silent_even_as_a_default_factory(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``empty()`` is used as a ``default_factory`` on shipped models."""
    _decode.STRICT_DECODE.set(True)
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        snapshot = models.MarketDataSnapshot.empty()
        detail = models.InstrumentDetail.empty()

    assert _divergences(caplog) == []
    assert models.MarketDataEntryValue.empty() == snapshot.SE
    assert detail.tickPriceRanges == {}


def test_non_dict_path_reuses_the_empty_shape() -> None:
    """The early-return ``empty()`` behaviour survives the delegation."""
    assert models.NewOrderResponse.from_api("garbage") == models.NewOrderResponse.empty()
    assert models.NewOrderResponse.from_api(123) == models.NewOrderResponse.empty()
    assert models.MarketDataSnapshot.from_api(None) == models.MarketDataSnapshot.empty()
    assert models.Order.from_api(None) == models.Order.empty()


# ---------------------------------------------------------------------------
# D-09 — the nine RESPONSE ``Literal`` aliases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field_name", "wire_value"),
    [
        ("side", "SIDEWAYS"),
        ("ordType", "ICEBERG"),
        ("marketId", "BYMA"),
        ("status", "SUSPENDED"),
        ("currency", "BRL"),
    ],
)
def test_literal_out_of_set_passes_through(
    field_name: str, wire_value: str, caplog: pytest.LogCaptureFixture
) -> None:
    """D-09: membership is NEVER enforced; the value comes back byte-identical."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Literals.from_api({field_name: wire_value})

    returned = getattr(obj, field_name)
    assert returned == wire_value
    assert returned is wire_value
    # No ``type`` divergence for a merely out-of-set value.
    assert (f".{field_name}", "type") not in _pairs(caplog)


@pytest.mark.parametrize(
    ("field_name", "wire_value"),
    [
        ("side", "SIDEWAYS"),
        ("marketId", "BYMA"),
        ("status", "SUSPENDED"),
    ],
)
def test_literal_out_of_set_does_not_raise_under_strict_mode(
    field_name: str, wire_value: str
) -> None:
    """The sharpest form of D-09: an out-of-set value is not fatal, ever."""
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    obj = _Literals.from_api({field_name: wire_value})
    assert getattr(obj, field_name) == wire_value


def test_literal_wrong_runtime_type_reports(caplog: pytest.LogCaptureFixture) -> None:
    """The asymmetry: an ``int`` where every member is a ``str`` IS a divergence."""
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Literals.from_api({"side": 7})

    # ``literal_enforced=False`` + ``scalar_passthrough=True``: the ``int``
    # survives into a ``Literal[str, ...]``-declared field, so the read is
    # widened to ``object`` before comparing (see the ``_Bare`` case above).
    side: object = obj.side
    assert side == 7
    assert (".side", "type") in _pairs(caplog)
    declared = {r.field_path: r.declared_type for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert declared[".side"] == "Literal"


def test_literal_enforcement_is_off_for_all_nine_published_aliases() -> None:
    """All nine ``types.py`` aliases are ``str``-valued and left open (D-09)."""
    aliases = (
        Side,
        OrderType,
        TimeInForce,
        MarketId,
        SegmentId,
        CFICode,
        MarketDataEntry,
        OrderStatus,
        Currency,
    )
    assert len(aliases) == 9
    for alias in aliases:
        # Fase 32 WR-09: el bind intermedio + el assert de no-vacuidad son
        # necesarios. La línea previa era `alias.__args__`, que levantaba
        # `AttributeError` si el alias dejaba de ser un genérico parametrizado.
        # `get_args()` devuelve `()` para un no-genérico y `all(...)` sobre un
        # iterable vacío es `True`, así que la afirmación "cada miembro de los
        # nueve aliases publicados es un `str`" pasaba vacuamente para cualquier
        # alias que degenerara. El `len(aliases) == 9` de arriba acota la CANTIDAD
        # de aliases, no la membresía de cada uno.
        members = get_args(alias)
        assert members, f"{alias!r} carries no Literal members"
        assert all(isinstance(member, str) for member in members)
        out_of_set = "definitely-not-a-member"
        assert (
            walk_field(
                out_of_set,
                alias,
                path=".x",
                model="M",
                policy=POLICY,
                sink=_decode.SILENT_SINK,
            )
            is out_of_set
        )


# ---------------------------------------------------------------------------
# ``UnknownFrame`` — exempt by matrix Section 3(c)
# ---------------------------------------------------------------------------


def test_unknown_frame_untouched(caplog: pytest.LogCaptureFixture) -> None:
    """T-29-34: the WS catch-all retains the whole payload and emits nothing."""
    payload = {"type": "zz", "alpha": 1, "beta": {"nested": True}, "gamma": [1, 2]}
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        frame = UnknownFrame.from_api(payload)

    assert frame.type == "zz"
    assert frame.raw == payload
    assert frame.raw is not payload
    assert _divergences(caplog) == []


def test_unknown_frame_is_not_a_safe_model() -> None:
    assert not issubclass(UnknownFrame, _SafeModel)
    assert UnknownFrame.empty() == UnknownFrame()
    assert UnknownFrame.from_api("garbage") == UnknownFrame()


def test_unknown_frame_still_does_not_report_under_strict_mode() -> None:
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    frame = UnknownFrame.from_api({"type": "zz", "anything": "at-all"})
    assert frame.raw == {"type": "zz", "anything": "at-all"}


# ---------------------------------------------------------------------------
# Record shape, reserved keys, emitter safety (locks 1-2, 9)
# ---------------------------------------------------------------------------


def test_record_is_flat_all_str_and_carries_no_wire_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T-29-29: no emitted value is ever a value from the payload."""
    sentinels = {
        "s": "wire-sentinel-alpha",
        "i": "wire-sentinel-beta",
        "vendorSecret": "wire-sentinel-gamma",
    }
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Bare.from_api(dict(sentinels))

    records = _divergences(caplog)
    assert records
    # ``message`` and ``asctime`` are added by ``Logger.makeRecord`` /
    # ``caplog``'s formatter, not by the emitter (aggregation-contract lock 1).
    baseline = set(vars(logging.LogRecord("n", 0, "p", 0, "m", None, None))) | {
        "message",
        "asctime",
    }
    for record in records:
        emitted = set(record.__dict__) - baseline
        assert emitted == set(_CONTRACT_KEYS)
        for key in _CONTRACT_KEYS:
            value = getattr(record, key)
            assert isinstance(value, str)
            assert value not in sentinels.values()
        assert record.package == "matriz_client"  # type: ignore[attr-defined]


def test_contract_keys_avoid_every_reserved_logrecord_attribute() -> None:
    reserved = set(vars(logging.LogRecord("n", 0, "p", 0, "m", None, None)))
    assert reserved.isdisjoint(_CONTRACT_KEYS)
    assert "module" in reserved
    assert "name" in reserved


def test_reserved_keys_emission_through_a_real_logger_call_does_not_raise(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _decode._emit("M", ".f", "type", "str", "int")
    assert len(_divergences(caplog)) == 1


def test_emitter_never_raises_into_the_decode_return_path() -> None:
    """Lock 9: a third-party handler blowing up cannot invert observable mode."""

    class _Exploding(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            raise RuntimeError("consumer handler exploded")

    logger = logging.getLogger("matriz_client")
    handler = _Exploding()
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        obj = _Bare.from_api({})
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)

    assert obj == _Bare.empty()


# ---------------------------------------------------------------------------
# Aggregation + ordering (locks 5-7)
# ---------------------------------------------------------------------------


def test_list_elements_collapse_under_an_index_free_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rows = [{"name": f"row-{n}"} for n in range(50)]
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Nested.from_api({"leaf": {"name": "n", "count": 1}, "rows": rows, "tag": "t"})

    collapsed = [p for p, kind in _pairs(caplog) if p == ".rows[].count"]
    assert len(collapsed) == 1


def test_distinct_kinds_at_the_same_path_stay_distinct(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scope = DecodeScope()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        scope("M", ".f", "missing", "str", "NoneType")
        scope("M", ".f", "type", "str", "int")
        scope("M", ".f", "missing", "str", "NoneType")
    assert _pairs(caplog) == [(".f", "missing"), (".f", "type")]


def test_one_scope_shared_across_two_walks_emits_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scope = _decode.open_request_scope()
    assert _decode.current_sink() is scope
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Bare.from_api({})
        _Bare.from_api({})
    assert len(_divergences(caplog)) == 4


def test_emission_order_is_extras_sorted_then_declaration_order(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Bare.from_api({"zeta": 1, "alpha": 2})

    assert _pairs(caplog) == [
        (".alpha", "extra"),
        (".zeta", "extra"),
        (".s", "missing"),
        (".i", "missing"),
        (".f", "missing"),
        (".b", "missing"),
    ]


def test_current_sink_returns_a_fresh_scope_when_none_is_bound() -> None:
    """Lock 6: a process-lifetime scope is explicitly rejected."""
    _decode.DECODE_SCOPE.set(None)
    first = _decode.current_sink()
    second = _decode.current_sink()
    assert isinstance(first, DecodeScope)
    assert first is not second


def test_open_request_scope_binds_a_fresh_scope_each_time() -> None:
    first = _decode.open_request_scope()
    second = _decode.open_request_scope()
    assert first is not second
    assert _decode.current_sink() is second


# ---------------------------------------------------------------------------
# Strict mode (lock 4)
# ---------------------------------------------------------------------------


def test_strict_mode_raises_on_missing_with_the_exact_field_path() -> None:
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    with pytest.raises(MatrizDecodeError) as exc_info:
        _Bare.from_api({})
    err = exc_info.value
    assert err.field_path == ".s"
    assert err.declared_type == "str"
    assert err.observed_type == "NoneType"
    assert err.model == "_Bare"


def test_strict_mode_raises_on_type() -> None:
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    with pytest.raises(MatrizDecodeError) as exc_info:
        _Bare.from_api({"s": 7, "i": 1, "f": 1.0, "b": True})
    assert exc_info.value.field_path == ".s"
    assert exc_info.value.observed_type == "int"


def test_strict_mode_raises_on_non_dict() -> None:
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    with pytest.raises(MatrizDecodeError) as exc_info:
        _Bare.from_api("garbage")
    assert exc_info.value.field_path == ""
    assert exc_info.value.model == "_Bare"
    assert exc_info.value.observed_type == "str"


def test_strict_mode_never_raises_on_an_extra_wire_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Mapping.from_api({"meta": {}, "label": "x", "brandNew": 1})
    assert obj.label == "x"
    assert [p for p, kind in _pairs(caplog) if kind == "extra"] == [".brandNew"]


def test_strict_mode_raises_on_a_missing_mapping_field() -> None:
    """The call-site mapping pass honours strict mode like any other axis."""
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    with pytest.raises(MatrizDecodeError) as exc_info:
        _Mapping.from_api({"label": "x"})
    assert exc_info.value.field_path == ".meta"
    assert exc_info.value.declared_type == "dict"


def test_strict_mode_does_not_make_empty_fatal() -> None:
    """T-29-33: ``empty()`` walks the silent sink, so strict mode cannot reach it."""
    _decode.STRICT_DECODE.set(True)
    _decode.open_request_scope()
    assert _Nested.empty().rows == []
    assert _Mapping.empty().meta == {}


# ---------------------------------------------------------------------------
# Delegation contract — the shape ``models.py`` must keep
# ---------------------------------------------------------------------------


def test_models_delegate_to_the_walker() -> None:
    src = pathlib.Path(models.__file__).read_text(encoding="utf-8")
    assert "_decode.walk_model" in src
    assert "_decode.walk_field" in src
    assert "_decode.SILENT_SINK" in src


def test_from_api_signature_is_a_single_positional_parameter() -> None:
    params = list(inspect.signature(_SafeModel.from_api).parameters)
    assert len(params) == 1
    assert params == ["data"]


def test_convert_argument_order_is_unchanged() -> None:
    """``_convert(tp, value)`` is REVERSED relative to the other two packages."""
    params = list(inspect.signature(models._convert).parameters)
    assert params == ["tp", "value"]


def test_convert_shim_still_coerces(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        assert models._convert(list[_Leaf], None) == []
        assert models._convert(dict[str, Any], None) == {}
        assert models._convert(_Leaf, None) == _Leaf.empty()
        assert models._convert(str | None, None) is None
        assert models._convert(Side | None, "SIDEWAYS") == "SIDEWAYS"


def test_models_carry_no_slots() -> None:
    """Difference 5: matriz models are frozen with NO ``slots``."""
    for cls in (models.Order, models.InstrumentId, models.MarketDataSnapshot, UnknownFrame):
        assert "__slots__" not in vars(cls)
        assert "__dict__" in dir(cls())  # instances keep a __dict__


def test_walk_model_returns_kwargs_not_an_instance() -> None:
    kwargs = walk_model(_Leaf, {"name": "n", "count": 1}, policy=POLICY, sink=_decode.SILENT_SINK)
    assert kwargs == {"name": "n", "count": 1}
    assert _Leaf(**kwargs) == _Leaf.from_api({"name": "n", "count": 1})


def test_hints_for_is_cache_backed() -> None:
    _decode.hints_for(_Leaf)
    before = _decode.hints_for.cache_info().hits
    _decode.hints_for(_Leaf)
    assert _decode.hints_for.cache_info().hits > before


# ---------------------------------------------------------------------------
# The mode carrier (D-03)
# ---------------------------------------------------------------------------


@pytest.fixture
def _reset_strict_decode_opt_in() -> Iterator[None]:
    """``configure(strict_decode=True)`` carries forward — undo it after the test."""
    try:
        yield
    finally:
        matriz_client.configure(strict_decode=False)
        aio.configure(strict_decode=False)


def test_strict_mode_from_sync_constructor() -> None:
    assert Client()._state.strict_decode is False
    assert Client(strict_decode=True)._state.strict_decode is True
    assert Client(strict_decode=False)._state.strict_decode is False


def test_strict_mode_from_async_constructor() -> None:
    assert AsyncClient()._state.strict_decode is False
    assert AsyncClient(strict_decode=True)._state.strict_decode is True


@pytest.mark.usefixtures("_reset_strict_decode_opt_in")
def test_strict_mode_from_sync_configure() -> None:
    matriz_client.configure(strict_decode=True)
    assert matriz_client._get_default()._state.strict_decode is True
    # Pitfall 5: an unrelated configure() must NOT reset a security opt-in.
    matriz_client.configure(base_url="https://api.test")
    assert matriz_client._get_default()._state.strict_decode is True


@pytest.mark.usefixtures("_reset_strict_decode_opt_in")
def test_strict_mode_from_async_configure() -> None:
    aio.configure(strict_decode=True)
    assert aio._get_default()._state.strict_decode is True
    aio.configure(base_url="https://api.test")
    assert aio._get_default()._state.strict_decode is True


def test_strict_mode_is_not_env_backed() -> None:
    """T-29-16: a plain ``bool = False``, no ``default_factory``."""
    from matriz_client._state import _ClientState

    (declared,) = [f for f in dataclasses.fields(_ClientState) if f.name == "strict_decode"]
    assert declared.default is False
    assert declared.default_factory is dataclasses.MISSING


def test_strict_mode_view_inherits() -> None:
    """T-29-17: a ``with_options`` view can never run a different mode."""
    parent = Client(strict_decode=True)
    view = parent.with_options(max_retries=0)
    assert view._state is parent._state
    assert view._state.strict_decode is True
    parent._state.strict_decode = False
    assert view._state.strict_decode is False
    assert "strict_decode" not in Client.__slots__
    assert "strict_decode" not in AsyncClient.__slots__


def test_sync_request_binds_the_mode_and_a_fresh_scope(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.test/rest/segment/all",
        json={"status": "OK", "segments": [{"marketSegmentId": "DDF", "marketId": "ROFX"}]},
    )
    client = Client(
        base_url="https://api.test",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    )
    assert _decode.STRICT_DECODE.get() is False
    client.get_segments()
    # No reset: the decode happens after ``_request`` returns, in the parser.
    assert _decode.STRICT_DECODE.get() is True
    assert isinstance(_decode.DECODE_SCOPE.get(), DecodeScope)


async def test_async_request_binds_the_mode_and_a_fresh_scope(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.test/rest/segment/all",
        json={"status": "OK", "segments": [{"marketSegmentId": "DDF", "marketId": "ROFX"}]},
    )
    client = AsyncClient(
        base_url="https://api.test",
        token="test-token",
        token_expires_at=9_999_999_999.0,
        strict_decode=True,
    )
    try:
        assert _decode.STRICT_DECODE.get() is False
        await client.get_segments()
        assert _decode.STRICT_DECODE.get() is True
        first = _decode.DECODE_SCOPE.get()
        httpx_mock.add_response(
            url="https://api.test/rest/segment/all",
            json={"status": "OK", "segments": []},
        )
        await client.get_segments()
        assert _decode.DECODE_SCOPE.get() is not first
    finally:
        await client.aclose()


def test_divergence_on_a_real_response_reaches_the_package_logger(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    """End to end: a wrong-typed wire field on a live parse emits a record."""
    httpx_mock.add_response(
        url="https://api.test/rest/segment/all",
        json={"status": "OK", "segments": [{"marketSegmentId": 7, "vendorNew": "x"}]},
    )
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        segments = matriz_client.get_segments()

    # Passthrough again: the wire ``7`` survives into a ``Literal[str, ...]``
    # field, so the read is widened to ``object`` before comparing.
    segment_id: object = segments[0].marketSegmentId
    assert segment_id == 7
    kinds = {(r.field_path, r.divergence) for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert (".marketSegmentId", "type") in kinds
    assert (".vendorNew", "extra") in kinds


# ---------------------------------------------------------------------------
# Phase 29 code review, CR-02 — strict mode must survive a re-decode
# ---------------------------------------------------------------------------


def test_strict_mode_raises_on_every_visit_of_one_divergence_in_one_scope(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CR-02: a caught-and-retried decode inside one scope is still fatal.

    The dedupe triple is recorded only once the divergence has actually been
    reported. Before the fix it was marked seen ahead of the strict raise, so a
    second decode of the same divergence inside the same scope took the "already
    reported" branch: no raise, no record, and the policy default substituted
    silently.
    """
    scope = DecodeScope()
    payload = {"s": 7, "i": 1, "f": 1.0, "b": True}
    token = _decode.STRICT_DECODE.set(True)
    caplog.clear()
    try:
        with caplog.at_level(logging.DEBUG, logger="matriz_client"):
            for _ in range(2):
                with pytest.raises(MatrizDecodeError) as excinfo:
                    walk_model(_Bare, payload, policy=POLICY, sink=scope)
                assert excinfo.value.field_path == ".s"
    finally:
        _decode.STRICT_DECODE.reset(token)

    # The record survives the raise, on BOTH attempts: a strict run still leaves
    # the divergence on the paquete logger (lock 9 — ``_emit`` never raises).
    paths = [r.field_path for r in _divergences(caplog)]  # type: ignore[attr-defined]
    assert paths == [".s", ".s"]


# ---------------------------------------------------------------------------
# Phase 29 code review, CR-04 — a wire key is payload content (lock 11)
# ---------------------------------------------------------------------------


def test_extra_key_with_a_newline_cannot_forge_a_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CR-04: a control character in a wire key never reaches ``field_path``."""
    payload = {"s": "a", "i": 1, "f": 1.0, "b": True, "a\nWARNING:root: forged": "x"}
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        walk_model(_Bare, payload, policy=POLICY, sink=DecodeScope())

    paths = [r.field_path for r in _divergences(caplog)]  # type: ignore[attr-defined]
    assert paths == [".a?WARNING?root??forged"]
    assert all("\n" not in p for p in paths)


def test_extra_key_length_is_bounded(caplog: pytest.LogCaptureFixture) -> None:
    """CR-04: key length is payload-controlled, so it is truncated (lock 11)."""
    payload = {"s": "a", "i": 1, "f": 1.0, "b": True, "X" * 200: "x"}
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        walk_model(_Bare, payload, policy=POLICY, sink=DecodeScope())

    (record,) = _divergences(caplog)
    assert record.field_path == "." + "X" * 64 + "..."  # type: ignore[attr-defined]


def test_extra_key_that_is_not_a_string_is_stringified_and_sanitized(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CR-04: a hand-built dict can carry a non-``str`` key; the sort stays total."""
    payload: dict[Any, Any] = {"s": "a", "i": 1, "f": 1.0, "b": True, 7: "x", ("t",): "y"}
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        walk_model(_Bare, payload, policy=POLICY, sink=DecodeScope())

    paths = {r.field_path for r in _divergences(caplog)}  # type: ignore[attr-defined]
    assert paths == {".7", ".??t???"}


# ---------------------------------------------------------------------------
# Phase 29 code review, CR-01 — a response's scope dies with its response
# ---------------------------------------------------------------------------


def test_a_retired_response_scope_never_serves_a_later_standalone_decode() -> None:
    """CR-01, lock 6: the scope ``_request`` binds is retired by its response's parse.

    ``_request`` binds without a reset (D-03), so before the fix the scope stayed
    bound for the rest of the thread's life and ``current_sink``'s per-call
    fallback was dead after the first HTTP call in the process: every standalone
    ``Model.from_api()`` reused that one request's dedupe set.
    """
    scope = _decode.open_request_scope()
    assert _decode.current_sink() is scope

    with _decode._response_scope() as owned:
        # Every model of ONE response — including every element of a top-level
        # ``list[Model]`` parse — still shares one scope, so lock 5 collapses.
        assert owned is scope
        assert _decode.current_sink() is scope
        assert _decode.current_sink() is scope

    assert scope.closed is True
    first = _decode.current_sink()
    second = _decode.current_sink()
    assert first is not scope
    assert second is not scope
    assert first is not second


def test_response_scope_retires_once_when_parsers_nest() -> None:
    """Re-entrancy: a parser delegating to another retires the scope on the outer exit."""
    _decode.open_request_scope()
    with _decode._response_scope() as outer:
        with _decode._response_scope() as inner:
            assert inner is outer
        assert outer.closed is False
    assert outer.closed is True


def test_response_scope_creates_its_own_when_no_request_bound_one() -> None:
    """A parser driven directly, with no preceding request, still owns a scope."""
    _decode.DECODE_SCOPE.set(None)
    with _decode._response_scope() as scope:
        assert _decode.DECODE_SCOPE.get() is scope
    assert scope.closed is True
    assert _decode.current_sink() is not scope


def test_two_standalone_from_api_calls_after_a_response_parse_both_report(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CR-01: the false pass lock 6 rejects, reproduced and closed.

    Before the fix the second call decoded a divergent payload silently clean,
    because it inherited the previous response's dedupe set.
    """
    payload = {"vendorNewKey": 1}
    _decode.open_request_scope()
    with _decode._response_scope():
        _Bare.from_api(payload)

    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        caplog.clear()
        _Bare.from_api(payload)
        first = len(_divergences(caplog))
        caplog.clear()
        _Bare.from_api(payload)
        second = len(_divergences(caplog))

    assert first > 0
    assert second == first


# ---------------------------------------------------------------------------
# Phase 29 code review, WR-02 — an absent nested-model key is `missing`
# ---------------------------------------------------------------------------


def test_absent_nested_model_key_collapses_silently_on_the_outer_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An absent nested-model key becomes the empty instance and reports NOTHING.

    matriz is the package this hits hardest — roughly ten nested-model fields,
    every one of them defaulted via ``field(default_factory=X.empty)``.

    Phase 35, NOBJ-02 / D-13: this assertion was inverted deliberately, not
    weakened. WR-02's classification order is still in force — the branch still
    classifies BEFORE recursing, so an absent key never reaches ``walk_model`` as
    ``payload=None`` and can never be emitted as ``non_dict`` attributed to the
    NESTED class at a path rooted in the OUTER decode, which lock 10 would freeze
    into a Phase 33 finding identity. That is why the trailing ``non_dict``
    assertion below stays exactly as it was: it is the half NOBJ-02 does not
    touch. What NOBJ-02 retires is only the ``missing`` record; the returned
    VALUE is unchanged, which is the whole point.
    """
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        instance = _Nested.from_api({"tag": "t"})

    assert instance.leaf == _Leaf.empty()
    triples = [(r.model, r.field_path, r.divergence) for r in _divergences(caplog)]  # type: ignore[attr-defined]
    assert ("_Nested", ".leaf", "missing") not in triples
    assert not [t for t in triples if t[2] == "non_dict"]


def test_non_dict_nested_payload_keeps_the_nested_attribution(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WR-02: only ``None`` reclassifies — a real non-dict is still ``non_dict``."""
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        _Nested.from_api({"tag": "t", "leaf": "garbage", "rows": []})

    triples = [(r.model, r.field_path, r.divergence) for r in _divergences(caplog)]  # type: ignore[attr-defined]
    assert ("_Leaf", ".leaf", "non_dict") in triples


def test_wrong_typed_list_field_still_reports_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ROADMAP Phase 35 criterio 2, falsification half: the list site still reports.

    A ``str`` where a ``list[Model]`` is declared is NOT the legitimate-null case
    Phase 35 blesses: it is a wrong-typed value and it must keep emitting a
    ``type`` record, with the same ``[]`` return value it has today.

    This test is GREEN before plan 35-05 edits the walker and must stay GREEN
    after it. Its whole job is to redden if that edit's silencing over-reaches
    from ``value is None`` to every non-list value. Unlike most assertions in
    this module the check is an EQUALITY against a one-element list rather than
    a membership test, so a second, spurious record emitted by a mis-scoped
    walker edit would fail it too.
    """
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="matriz_client"):
        obj = _Nested.from_api({"leaf": {"name": "n", "count": 1}, "rows": "garbage", "tag": "t"})

    records = _divergences(caplog)
    assert obj.rows == []
    triples = [(r.model, r.field_path, r.divergence) for r in records]  # type: ignore[attr-defined]
    assert triples == [("_Nested", ".rows", "type")]
    assert records[0].declared_type == "list"  # type: ignore[attr-defined]
    assert records[0].observed_type == "str"  # type: ignore[attr-defined]


def test_strict_mode_still_raises_on_a_wrong_typed_list() -> None:
    """ROADMAP Phase 35 criterio 2: the list site stays FATAL under strict mode.

    The other half of the same falsification argument. Reporting and fatality
    are two separate dispositions in this walker — ``_INFO_KINDS`` exempts
    ``extra`` from the raise while still emitting it — so a walker edit could
    conceivably keep the record and lose the raise. Both are pinned.

    Green before plan 35-05's edit, and required to stay green after it. The
    assertion reaches into the exception's attributes rather than settling for
    its type, because an exception raised for a DIFFERENT divergence of the same
    payload would satisfy a bare check on the exception class alone.
    """
    token = _decode.STRICT_DECODE.set(True)
    try:
        with pytest.raises(MatrizDecodeError) as excinfo:
            walk_model(
                _Nested,
                {"leaf": {"name": "n", "count": 1}, "rows": "garbage", "tag": "t"},
                policy=POLICY,
                sink=DecodeScope(),
            )
    finally:
        _decode.STRICT_DECODE.reset(token)

    assert excinfo.value.field_path == ".rows"
    assert excinfo.value.declared_type == "list"
    assert excinfo.value.observed_type == "str"
    assert excinfo.value.model == "_Nested"


# ---------------------------------------------------------------------------
# Phase 29 code review, WR-01 — `non_dict_model` is load-bearing
# ---------------------------------------------------------------------------


def test_non_dict_model_axis_is_actually_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """WR-01: flipping the declared axis changes behaviour, as the matrix claims.

    ``non_dict_model`` was declared on ``DecodePolicy``, assigned per paquete and
    asserted by five tests — and read by no code path anywhere in the repo. The
    walker ran the identical ``data = {}`` substitution for all five paquetes, so
    setting matriz's value to ``"from_api_none"`` changed nothing. The axis is now
    read at matriz's own ``from_api``, which is where matrix row 5 places it.
    """
    calls: list[str] = []
    original = _SafeModel.empty.__func__  # type: ignore[attr-defined]

    @classmethod  # type: ignore[misc]
    def _spy(cls: type[Any]) -> Any:
        calls.append(cls.__name__)
        return original(cls)

    monkeypatch.setattr(_SafeModel, "empty", _spy)

    # Declared axis: matriz takes the ``empty()`` classmethod fallback.
    assert _decode.POLICY.non_dict_model == "empty_classmethod"
    _Bare.from_api("garbage")
    assert calls == ["_Bare"]

    # Flip the axis and the SAME call takes the other paquetes' fallback instead.
    calls.clear()
    monkeypatch.setattr(
        _decode,
        "POLICY",
        dataclasses.replace(_decode.POLICY, non_dict_model="from_api_none"),
    )
    _Bare.from_api("garbage")
    assert calls == []
