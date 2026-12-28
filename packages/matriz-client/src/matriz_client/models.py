"""Safe-access models for the Primary API v1.21 client.

Each model is a frozen dataclass that exposes the wire payload through
attribute access with always-defined defaults: missing list keys become
``[]``, missing nested-model keys become an empty model instance, missing
scalars become ``None``, missing dicts become ``{}``. Chained access like
``snapshot.SE.price`` never raises ``KeyError`` or ``AttributeError`` —
the worst case is a final ``None`` for an absent scalar.

Construct an instance from a raw dict via ``Model.from_api(payload)``;
``Model.empty()`` builds a default instance with all attributes at their
safe defaults. Instances are frozen to discourage mutation of API
responses.

Phase 29 (DEC-01): the per-field coercion now runs inside
:mod:`matriz_client._decode`, which returns **exactly the same values** and
additionally reports every substituted default as a structured record on the
``matriz_client`` logger. Nothing a caller observes changes; what changes is
that the divergences this module used to swallow are now visible.

matriz's decode semantics are **not** the other paquetes' semantics, and that
is deliberate — every difference is a declared axis of
``29-SEMANTICS-MATRIX.md`` row 5, carried by :data:`matriz_client._decode.POLICY`
(``missing_* = None``, ``non_dict_model = "empty_classmethod"``,
``scalar_passthrough = True``), never a bug to be harmonized away. Two things
the policy constant cannot express live here instead:

- the **mapping axis** — a mapping-declared field falls back to ``{}``, and
  (Phase 37) its VALUES are decoded against the declared element type, with
  recursion for a nested mapping hint. The canonical walker has no ``dict``
  branch because higyrus and market-data declare no mapping fields, so both
  halves live here; see :func:`_apply_mapping_policy`.
- **UnknownFrame**, which is not a :class:`_SafeModel` at all and is exempt
  from extra-key reporting (matrix Section 3(c)).
"""

from __future__ import annotations

import collections.abc
import types
from dataclasses import dataclass, field, fields, replace
from functools import cache
from typing import Any, ClassVar, Self, Union, cast, get_args, get_origin

from matriz_client import _decode
from matriz_client.exceptions import PrimaryAPIError
from matriz_client.types import (
    CFICode,
    Currency,
    MarketId,
    OrderStatus,
    OrderType,
    SegmentId,
    Side,
    TimeInForce,
)

__all__ = [
    "AccountId",
    "AccountReport",
    "AvailableToOperate",
    "AvailableToOperateCash",
    "CurrencyBalance",
    "CurrencyBalanceDetail",
    "DetailedAccountReport",
    "DetailedPosition",
    "DetailedPositionItem",
    "ExecutionReportFrame",
    "Instrument",
    "InstrumentDetail",
    "InstrumentId",
    "InstrumentPositionReport",
    "MarketDataEntryValue",
    "MarketDataFrame",
    "MarketDataLevel",
    "MarketDataSnapshot",
    "NewOrderResponse",
    "Order",
    "OrderReport",
    "Pesos",
    "Position",
    "PositionInstrument",
    "PrimaryWsMessage",
    "Segment",
    "TickPriceRange",
    "Trade",
    "UnknownFrame",
]


# ----------------------------------------------------------------------
# Type-hint introspection helpers
# ----------------------------------------------------------------------


def _strip_optional(tp: Any) -> Any:
    """Return ``T`` from ``T | None`` / ``Optional[T]``; pass through otherwise."""
    if get_origin(tp) in (Union, types.UnionType):
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return tp


def _is_model(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, _SafeModel)


def _is_mapping_base(obj: Any) -> bool:
    """Whether ``obj`` is a class that IS a mapping — the axis's vocabulary.

    Expressed as a subclass test against :class:`collections.abc.Mapping` rather
    than as a hardcoded tuple, so it answers the same thing
    ``tools/check_surface_types.py``'s ``_MAPPING_BASES`` does *by construction*
    instead of by two lists happening to be kept in step. ``dict``,
    ``collections.abc.Mapping``/``MutableMapping``, ``defaultdict`` and
    ``OrderedDict`` all qualify;
    ``test_the_runtime_mapping_vocabulary_covers_the_gates`` pins the agreement.
    """
    return isinstance(obj, type) and issubclass(obj, collections.abc.Mapping)


def _is_mapping(tp: Any) -> bool:
    """True for a mapping-declared field, ``Optional`` unwrapped first.

    Three shapes answer True and are then handled IDENTICALLY by
    :func:`_apply_mapping_policy` and :func:`_mapping_value`: the parameterised
    ``dict[str, X]``, its blessed aliases (``Mapping[str, X]``,
    ``MutableMapping[str, X]``, ``defaultdict[str, X]``, ...), and the
    unparameterised base (bare ``dict``, bare ``Mapping``).

    Both widenings past bare ``dict[...]`` came from the Phase 37 code review:

    - **WR-01.** The axis tested ``get_origin(...) is dict`` and nothing else,
      while the surface gate blesses ``Mapping``/``MutableMapping`` *specifically*
      so "the ratchet cannot be bypassed by spelling the same untyped mapping as
      ``Mapping[str, Any]``". The disagreement was a TRAP, not a passive gap: an
      author whose ``Mapping[str, Any]`` field is reddened by the gate naturally
      "fixes" it to ``Mapping[str, Model]``, which turns the gate green and the
      runtime broken — ``get_origin`` answers ``collections.abc.Mapping``, the
      axis skipped the field, and the values reached the caller as RAW payload
      dicts under a model annotation. That is the exact type lie
      :func:`_mapping_value` exists to remove. Widening here rather than
      narrowing the gate: the gate's wider vocabulary is the correct one, and
      narrowing it would reopen the bypass it was written to close.
    - **WR-02.** ``get_origin(dict)`` is ``None``, so a field annotated with a
      bare ``dict`` was invisible to the axis — skipping the ``{}`` fallback, the
      element decode and the divergence report, passing garbage through verbatim
      and answering ``None`` for an absent key — in the spelling that states the
      LEAST.

    Neither widening changes the behaviour of any SHIPPED model: matriz declares
    four mapping fields and all four are parameterised ``dict[...]``, which is
    why the review filed them as warnings rather than blockers. What they change
    is the answer for the NEXT field, and ``Mapping[str, X]`` is one the surface
    gate actively steers an author toward.

    ``get_origin`` is consulted FIRST: on Python 3.12 ``isinstance(dict[str, X],
    type)`` is ``False``, but it was ``True`` on 3.9/3.10, and ordering the two
    checks this way makes the function's answer independent of that history.
    """
    stripped = _strip_optional(tp)
    origin = get_origin(stripped)
    if origin is not None:
        return _is_mapping_base(origin)
    return _is_mapping_base(stripped)


def _is_optional(tp: Any) -> bool:
    """True for ``T | None`` / ``Optional[T]`` / ``Union[T, None]``.

    Phase 37 code review, WR-03. :func:`_is_mapping` strips the optional wrapper
    before testing, which is right — an optional mapping IS a mapping — but it
    left :func:`_apply_mapping_policy` unable to tell the two apart, so a
    declared-nullable field was force-collapsed to ``{}`` and a legitimate null
    was reported as a ``missing`` divergence (fatal under ``strict_decode``).
    This predicate restores the distinction; :func:`_apply_mapping_policy`
    documents what it guards.

    Deliberately NOT expressed as ``_strip_optional(tp) is not tp``: a union of
    two non-``None`` arms is returned unchanged by ``_strip_optional``, and
    reading "unchanged" as "not optional" would be right today only by accident.
    """
    return get_origin(tp) in (Union, types.UnionType) and type(None) in get_args(tp)


def _element_hint(tp: Any) -> Any:
    """The declared VALUE type of a mapping annotation; ``Any`` when unparameterised.

    ``Optional`` is stripped first via :func:`_strip_optional`, so
    ``dict[str, X] | None`` answers ``X`` exactly as the bare form does — the
    same normalization :func:`_is_mapping` already performs, reused rather than
    re-derived.

    A legacy ``dict[str, Any]`` and an unparameterised ``dict`` both answer
    ``Any``, which :func:`_decode.walk_field` lands on its bare pass-through:
    the value is returned verbatim. That is the correct behaviour for an untyped
    mapping and it is what keeps ``test_convert_shim_still_coerces`` green (F-17)
    without a special case that skips the walker.

    Phase 37 code review, WR-02: the unparameterised half of that sentence used
    to be a lie. ``_is_mapping(dict)`` answered ``False``, so
    ``_apply_mapping_policy`` never visited such a field and this function was
    never called for it — the docstring documented a code path that could not be
    reached. WR-02's widening of :func:`_is_mapping` is what makes the claim true
    rather than aspirational, which is why the two fixes had to land together.
    """
    args = get_args(_strip_optional(tp))
    return args[1] if len(args) == 2 else Any


def _mapping_value(
    value: Any,
    element: Any,
    *,
    path: str,
    model: str,
    sink: _decode.DecodeScope,
) -> Any:
    """matriz's mapping axis: decode a ``dict``-declared field, element type included.

    A non-mapping wire value falls back to ``{}``; a mapping is rebuilt with each
    value routed through :func:`_decode.walk_field` against ``element``.

    The canonical walker has **no** ``dict`` branch, so ``walk_field`` lands such
    a value on its bare pass-through and hands the raw dict back unchanged
    (``_decode.py:555`` is ``return value`` — 37-RESEARCH F-6 corrects the
    long-standing claim in this docstring that it returned ``None``). matriz
    declares four mapping fields (``InstrumentDetail.tickPriceRanges``,
    ``DetailedPosition.report``, ``AccountReport.detailedAccountReports`` /
    ``.portfolio``) whose documented contract is "missing dicts become ``{}``".

    The axis lives here rather than in ``_decode.py`` because that file is a
    byte-verbatim copy across five paquetes (D-02) and Plan 09 hashes it; a
    per-paquete branch there would be the first crack in that invariant. This
    mirrors the mechanism ``29-SEMANTICS-MATRIX.md`` Section 3 already blesses
    for market-data's two model-level exemptions: the call site normalizes, the
    walker stays untouched.

    Phase 29 code review, CR-03: the axis was **not** matriz-only. market-data
    declared a mapping field too (``MarketDataSnapshot.market_data``) and never
    received the compensating pass, so its flagship model carried a completely
    invisible divergence. ``market_data_client.models`` was given a verbatim copy
    of this function and of :func:`_apply_mapping_policy`, and the two had to
    stay identical.

    **That obligation ENDED with Phase 36 (NOBJ-MD-01, D-05).** market-data's
    ``market_data`` is no longer a mapping: it is the typed Null Object
    ``MarketDataEntries``, so the walker's own nested-model branch owns it and the
    compensating pass had nothing left to compensate for. Both helpers were
    DELETED from ``market_data_client.models`` in that phase — there is no second
    copy to keep in sync any more, and this axis is matriz-only again. Do not
    re-create a copy over there to restore the symmetry: per-paquete ``from_api``
    differences are declared policy axes (``29-SEMANTICS-MATRIX.md``, "never
    harmonize"), and market-data is form A of D-07 (a bare walk) on purpose.
    Recorded by the Phase 36 code review (WR-03), which found this paragraph
    still instructing a maintainer to synchronize a function that no longer
    exists.

    Reporting matches what the walker would emit for any other substituted
    default — ``missing`` when the payload carried nothing, ``type`` otherwise
    — so strict mode is fatal here exactly as it is on every other axis.

    **Phase 37 (NOBJ-MTZ-01, D-05 / D-06): the axis now also OWNS element
    decoding.** Until this phase it only coerced the outer CONTAINER and returned
    a present mapping verbatim, which was adequate while every mapping field was
    declared ``dict[str, Any]``. It is not adequate for ``dict[str, Model]``: the
    walker's missing ``dict`` branch means an element type is never consulted by
    anything else, so without the loop below the inner values would reach the
    caller as raw payload dicts under a model annotation — a type lie. Each value
    is therefore routed through :func:`_decode.walk_field` with the element hint,
    the extended path and, critically, **the sink this function was handed**.

    Never ``Model.from_api`` here: an override resolves its own sink through
    ``current_sink()`` rather than accepting the one threaded through this
    recursion, so the nested decode would leave the surrounding
    :class:`~matriz_client._decode.DecodeScope` and lock 5's dedupe collapse
    would stop firing inside it (``_decode.py:459-506`` documents the same trap
    for the walker's own nested-model branch). ``walk_field`` takes the sink as a
    parameter, which is why it is the correct entry point.

    The function **self-recurses** when the element hint is itself a mapping.
    That exists for ``DetailedPosition.report``, which Plan 37-03 types as
    ``dict[str, dict[str, InstrumentPositionReport]]`` — two levels of
    vendor-open keys (``contractType`` then ``symbol``), the only honest shape
    for a payload whose key sets are not enumerable.

    **A mapping key is a DATA segment, not a schema segment, and does not enter
    ``field_path`` (Phase 37 code review, WR-04).** Each element's path is
    ``f"{path}{{}}"`` — an index-free ``{}`` marker, the exact counterpart of the
    ``[]`` the walker uses for list elements. The walker chose that deliberately
    for lock 5, so that *"N identically-diverging rows of an unbounded catalogue
    read collapse into one record"*, and an open-keyed mapping is the SAME
    unbounded axis: ``report[contractType][symbol]`` is keyed by account data,
    not by schema.

    Until the review the key WAS interpolated, which silently opted this axis out
    of lock 5. Measured over a 500-symbol ``report`` where each leaf carries the
    vendor's ``detailedPositions`` key (present in **every** vendor sample,
    ``Primary-API.md:1710``)::

        records emitted: 1000
        sample paths: ['.report.FUT.SYM0.vendorNew',
                       '.report.FUT.SYM0.instrumentInitialSize',
                       '.report.FUT.SYM1.vendorNew']

    Two facts about one field produced 1000 log records and 1000 entries in
    ``DecodeScope._seen``, where the equivalent ``list[Model]`` shape produces 2.
    That is not hypothetical: ``test_report_deferred_detailedPositions_is_one_
    non_fatal_extra`` proves the ``detailedPositions`` extra fires for every leaf,
    so every real ``get_detailed_positions`` call flooded the package logger in
    proportion to the account's position count.

    The cost is locatability: a record now says *which field* and *which
    divergence*, not *which key*. That is precisely the trade the walker already
    made for list indices, and the dedupe triple is the record path — there is no
    second field to carry the key in, so keeping it would have meant keeping the
    flood. Ask the payload, not the log, for the key.

    A consequence worth naming rather than leaving to be rediscovered: because no
    payload-supplied key reaches a ``field_path`` from here any more, this
    function no longer needs :func:`_decode._safe_key`. Lock 11 (a key carrying a
    newline could forge a line in a text handler) is not *skipped* here, it is
    structurally out of reach — and it is still enforced by the walker where a
    wire key genuinely does enter a path, on ``extra`` keys.
    """
    if not isinstance(value, dict):
        sink(model, path, "missing" if value is None else "type", "dict", type(value).__name__)
        return {}
    decoded: dict[Any, Any] = {}
    item_path = f"{path}{{}}"
    for key, item in value.items():
        if _is_mapping(element):
            decoded[key] = _mapping_value(
                item,
                _element_hint(element),
                path=item_path,
                model=model,
                sink=sink,
            )
        else:
            walked = _decode.walk_field(
                item,
                element,
                path=item_path,
                model=model,
                policy=_decode.POLICY,
                sink=sink,
            )
            # Quick 261228-lg1: a model element built by the walker skipped the
            # mapping pass, so a ``dict[str, Mid]`` whose ``Mid`` carries maps
            # (at any depth) gets the same recursive fixup here.
            decoded[key] = _fixup_nested(walked, element, item, path=item_path, sink=sink)
    return decoded


@cache
def _carries_mapping(cls: Any) -> bool:
    """Whether ``cls`` declares a mapping field at ANY depth of its model graph.

    Driven by the static type hints only (never the payload), so the recursion
    is bounded by the model graph (T-lg1-02). A nested model field, a
    ``list[Model]`` element and a mapping's model element all count.
    """
    for hint in _decode.hints_for(cls).values():
        if _is_mapping(hint):
            return True
        target = _model_target(hint)
        if target is not None and _carries_mapping(target):
            return True
    return False


def _model_target(hint: Any) -> Any:
    """The ``_SafeModel`` class behind ``Model`` / ``Model | None`` / ``list[Model]``.

    ``None`` for anything else. Mapping elements are NOT resolved here: the
    mapping axis reaches them through :func:`_mapping_value`.
    """
    stripped = _strip_optional(hint)
    if _is_model(stripped):
        return stripped
    if get_origin(stripped) is list:
        args = get_args(stripped)
        inner = _strip_optional(args[0]) if args else None
        if _is_model(inner):
            return inner
    return None


def _fixup_nested(value: Any, hint: Any, raw: Any, *, path: str, sink: _decode.DecodeScope) -> Any:
    """Run the mapping pass over a walker-built nested model (or list of them).

    Quick 261228-lg1 (matriz-client 0.5.0). ``walk_field`` builds a nested model
    with ``hint(**walk_model(...))``, never through ``from_api``, so its mapping
    fields reach this module as the RAW wire value (or ``None`` when absent).
    This function rebuilds such an instance with :func:`dataclasses.replace` —
    the models are frozen dataclasses and ``replace`` calls ``__init__`` — with
    its mapping fields run through :func:`_mapping_value` and its own nested
    carriers handled recursively.

    ``raw`` is the wire sub-payload the walker consumed for ``value``. When it is
    not a dict (absent, ``None`` or garbage) the subtree is fixed up through
    ``SILENT_SINK``: the walker already reported a non-dict non-null value as a
    terminal ``non_dict`` (lock 8) and reported nothing for a null (NOBJ-02),
    and this pass must not add records on top of either.
    """
    target = _model_target(hint)
    if target is None or not _carries_mapping(target) or value is None:
        return value
    if isinstance(value, list):
        raws = raw if isinstance(raw, list) and len(raw) == len(value) else [None] * len(value)
        return [
            _fixup_model(item, sub, path=f"{path}[]", sink=sink)
            for item, sub in zip(value, raws, strict=True)
        ]
    if isinstance(value, target):
        return _fixup_model(value, raw, path=path, sink=sink)
    return value


def _fixup_model(instance: Any, raw: Any, *, path: str, sink: _decode.DecodeScope) -> Any:
    """Apply the mapping pass to one walker-built nested instance (see :func:`_fixup_nested`)."""
    # ``cast(Any, ...)``: the module's mypy-strict discipline for ``lru_cache``
    # wrappers, whose ``Hashable`` parameter rejects ``type[Any]``.
    cls = cast(Any, type(instance))
    if not _carries_mapping(cls):
        return instance
    kwargs = {f.name: getattr(instance, f.name) for f in fields(cls)}
    _apply_mapping_policy(
        cls,
        kwargs,
        sink=sink if isinstance(raw, dict) else _decode.SILENT_SINK,
        raw=raw,
        path=path,
    )
    return replace(instance, **kwargs)


def _apply_mapping_policy(
    cls: type[Any],
    kwargs: dict[str, Any],
    *,
    sink: _decode.DecodeScope,
    raw: Any = None,
    path: str = "",
) -> None:
    """Apply :func:`_mapping_value` to every mapping-declared field of ``cls``.

    Runs after :func:`matriz_client._decode.walk_model` and mutates its kwargs
    in place.

    **Depth-agnostic since quick 261228-lg1 (matriz-client 0.5.0).** Until then
    this pass reached TOP-LEVEL fields only, because ``walk_field`` recurses into
    a nested model through ``walk_model`` directly and skips it; the precondition
    "no mapping-carrying model is ever another model's field type" was pinned by
    ``test_no_mapping_carrying_model_is_ever_a_nested_field_type``. Neither
    statement holds any more: the live bbsa account report carries open-keyed
    currency maps at depth 3 and 4
    (``DetailedAccountReport.availableToOperate.cash.detailedCash`` and
    ``.currencyBalance.detailedCurrencyBalance``). The pass therefore also
    descends into every field whose value is a nested model (or ``list`` of
    them) carrying a mapping at any depth, via :func:`_fixup_nested`, and the
    guard test was replaced by its inverse capability. The axis was extended
    HERE rather than in the walker because ``_decode.py`` is byte-identical
    across five paquetes and CI hashes it (``tools/check_decode_intactness.py``).

    ``raw`` is the (normalized) wire payload ``walk_model`` consumed for
    ``kwargs``; nested sub-payloads are read from it so a null nested object can
    be fixed up silently. ``path`` roots the records of a nested decode at the
    outer path (``.field.sub``), with the nested class as ``model`` — the same
    attribution ``walk_model`` already uses for that nested model.

    Phase 37: the declared ELEMENT hint is derived here (:func:`_element_hint`)
    and handed to :func:`_mapping_value`, which owns the decoding of the values.

    **The nullable opt-in is honoured (Phase 37 code review, WR-03).**
    :func:`_is_mapping` strips ``Optional`` before testing — correct, an optional
    mapping IS a mapping — so an ``Optional[dict[str, X]]`` field entered the
    axis and had its ``None`` overwritten with ``{}``. Two defects in one, both
    measured::

        OptMap.from_api({})          -> OptMap(m={})  + WARNING divergence (missing)
        OptMap.from_api({"m": None}) -> OptMap(m={})  + WARNING divergence (missing)

    A field declared nullable could never hold ``None``, and a legitimate null on
    an explicitly-nullable field was reported as a ``missing`` divergence — which
    ``DecodeScope.__call__`` makes **fatal** under ``strict_decode``, so a strict
    driver run would crash on a well-formed payload. ``walk_field`` had already
    returned the right answer (``_decode.py``: *"Optional[T] / T | None: explicit
    opt-in to nullable — a missing value stays None ... and is NOT a
    divergence"*); this pass was overwriting it. No shipped model declares an
    optional mapping today, which is the only reason it was not live.

    The guard is an early ``continue``, so the field keeps ``walk_field``'s
    ``None`` AND no record is emitted. A non-``None``, non-mapping value on an
    optional field is NOT skipped: it still falls through to
    :func:`_mapping_value`, which substitutes ``{}`` and reports a ``type``
    divergence. Nullable means "may be absent", never "may be anything".
    """
    # ``cast(Any, cls)`` is the walker's own mypy-strict discipline for
    # ``get_type_hints``-driven code: mypy rejects ``type[Any]`` against
    # ``lru_cache``'s ``Hashable`` parameter. No ``type: ignore`` is introduced.
    target = cast(Any, cls)
    hints = _decode.hints_for(target)
    model = cls.__name__
    raw_fields: dict[str, Any] = raw if isinstance(raw, dict) else {}
    for f in fields(target):
        hint = hints[f.name]
        if _is_mapping(hint):
            if _is_optional(hint) and kwargs[f.name] is None:
                continue  # WR-03: declared nullable, wire said null — that is the answer
            kwargs[f.name] = _mapping_value(
                kwargs[f.name],
                _element_hint(hint),
                path=f"{path}.{f.name}",
                model=model,
                sink=sink,
            )
        else:
            kwargs[f.name] = _fixup_nested(
                kwargs[f.name],
                hint,
                raw_fields.get(f.name),
                path=f"{path}.{f.name}",
                sink=sink,
            )


@cache
def _needs_wire_normalization(cls: Any) -> bool:
    """Whether ``cls`` or any model reachable from its hints declares a wire unwrap."""
    if cls._wire_id_wrapped:
        return True
    for hint in _decode.hints_for(cls).values():
        target = _model_target(hint)
        if target is None and _is_mapping(hint):
            target = _model_target(_element_hint(hint))
        if target is not None and _needs_wire_normalization(target):
            return True
    return False


def _normalize_hinted(hint: Any, value: Any) -> Any:
    """Normalize ``value`` against ``hint`` (model, ``list[Model]`` or mapping of models)."""
    stripped = _strip_optional(hint)
    if _is_model(stripped):
        return _normalize_wire(stripped, value)
    if get_origin(stripped) is list and isinstance(value, list):
        target = _model_target(stripped)
        if target is None:
            return value
        items = [_normalize_wire(target, item) for item in value]
        changed = any(new is not old for new, old in zip(items, value, strict=True))
        return items if changed else value
    if _is_mapping(stripped) and isinstance(value, dict):
        element = _element_hint(stripped)
        entries = {key: _normalize_hinted(element, item) for key, item in value.items()}
        changed = any(entries[key] is not item for key, item in value.items())
        return entries if changed else value
    return value


def _normalize_wire(cls: Any, payload: Any) -> Any:
    """Pre-walk wire normalization: unwrap ``{"id": ...}`` on declared fields.

    Quick 261228-lg1 (matriz-client 0.5.0, option b). ``Order.accountId`` is
    declared ``str | None``, but the Primary API sends it as an object
    ``{"id": "5208"}`` — observed live against bbsa with 0.4.0, and shown in
    EVERY order-bearing sample of ``documentation/Primary-API.md``: the WS
    execution reports at lines 711 and 1304 and the REST order samples at 887,
    940, 961, 1015, 1069, 1123, 1149 and 1203. No sample shows a plain string.
    The walker reported a ``type`` divergence and, under
    ``scalar_passthrough``, still handed the dict through under a ``str``
    annotation, which broke callers that trusted the type.

    A field listed in ``cls._wire_id_wrapped`` whose value is a dict with
    EXACTLY the key set ``{"id"}`` is replaced by that ``"id"`` value before
    :func:`_decode.walk_model` runs. The plain-string form passes through
    untouched. The wrapper must be exactly ``{"id"}``: any other object shape is
    unknown, and must still reach the walker so it is reported as a ``type``
    divergence (fatal under ``strict_decode``) rather than hidden (T-lg1-01). A
    non-``str`` id (``{"id": 5208}``) is unwrapped and then reported by the
    walker's ordinary ``str`` check.

    The function recurses through nested-model, ``list[Model]`` and
    mapping-of-model hints, because the walker builds nested models (e.g.
    ``ExecutionReportFrame.orderReport``) without calling ``from_api``. It is
    copy-on-write: a dict is shallow-copied only when something inside it
    changed, and the caller's payload is never mutated. A non-dict payload is
    returned untouched, so lock 8's terminal ``non_dict`` reporting is unchanged.
    """
    if not isinstance(payload, dict) or not _needs_wire_normalization(cls):
        return payload
    hints = _decode.hints_for(cls)
    wrapped: frozenset[str] = cls._wire_id_wrapped
    out: dict[str, Any] | None = None
    for f in fields(cls):
        if f.name not in payload:
            continue
        value = payload[f.name]
        if f.name in wrapped and isinstance(value, dict) and set(value) == {"id"}:
            new = value["id"]
        else:
            new = _normalize_hinted(hints[f.name], value)
        if new is not value:
            if out is None:
                out = dict(payload)
            out[f.name] = new
    return out if out is not None else payload


def _convert(tp: Any, value: Any) -> Any:
    """Coerce ``value`` to the shape declared by ``tp``, applying safe defaults.

    Back-compat shim over :func:`matriz_client._decode.walk_field`. The
    argument order — type hint FIRST, value second — is **reversed** relative
    to higyrus's and market-data's ``_coerce`` and is kept exactly as it was:
    swapping it would be a silent break for anything that already imports this
    helper. The mapping branch stays here because it is matriz's own axis (see
    :func:`_mapping_value`).

    The throwaway sink is a fresh :class:`~matriz_client._decode.DecodeScope`,
    not the silent one, so a legacy caller reaching for the shim gets the same
    observability as a caller going through ``from_api`` — and never shares
    dedupe state with a surrounding request scope.

    Phase 37: the element hint is derived from ``get_args(tp)`` via
    :func:`_element_hint` and handed on, so the shim INHERITS the new element
    routing instead of bypassing it. A bare ``dict[str, Any]`` still yields
    ``Any``, which walks to a verbatim pass-through — ``_convert(dict[str, Any],
    None) == {}`` and the reversed ``(tp, value)`` order are both pinned by
    committed tests (F-17) and neither moves.

    The shim inherits WR-03's nullable guard for the same reason it inherits the
    element routing: it is the same axis, and one module answering ``{}`` here
    and ``None`` through ``from_api`` for the identical annotation would be a
    wart, not a policy. The non-optional case is untouched, so
    ``_convert(dict[str, Any], None) == {}`` still holds.
    """
    sink = _decode.DecodeScope()
    if _is_mapping(tp):
        if _is_optional(tp) and value is None:
            return None
        return _mapping_value(value, _element_hint(tp), path="", model="", sink=sink)
    return _decode.walk_field(
        value,
        tp,
        path="",
        model="",
        policy=_decode.POLICY,
        sink=sink,
    )


# ----------------------------------------------------------------------
# Base
# ----------------------------------------------------------------------


class _SafeModel:
    """Mixin providing safe ``from_api``/``empty`` constructors for dataclasses."""

    # Declared so pyright accepts ``cls`` as a dataclass; populated by ``@dataclass``.
    __dataclass_fields__: ClassVar[dict[str, Any]]

    #: Fields whose wire value may arrive wrapped as ``{"id": ...}`` and is
    #: unwrapped before the walk (quick 261228-lg1; see :func:`_normalize_wire`).
    #: Deliberately UNANNOTATED: a ``ClassVar`` annotation would surface in
    #: :func:`typing.get_type_hints`, which several gates and tests compare
    #: against the dataclass field set. Unannotated, it is neither a field nor
    #: a hint.
    _wire_id_wrapped = frozenset[str]()

    @classmethod
    def from_api(cls, data: Any) -> Self:
        """Build an instance from an API payload, with matriz's safe defaults.

        Phase 29 code review, WR-01. The previous docstring claimed that
        ``POLICY``'s ``non_dict_model = "empty_classmethod"`` "makes the walker"
        take matriz's non-dict fallback. It does not, and never did: the walker
        runs the identical ``data = {}`` substitution for all five paquetes and
        reads that field nowhere. A docstring attributing behaviour to an unread
        constant is worse than no docstring, and it also falsified
        ``29-SEMANTICS-MATRIX.md``'s central safety argument ("there is no
        unparameterized path in the walker").

        The axis is made load-bearing here instead, which is where matrix row 5
        always said it lived: the walker implements ``"from_api_none"``
        unconditionally, and a paquete whose policy declares
        ``"empty_classmethod"`` applies it at its own call site. The walker still
        emits the single terminal ``non_dict`` record first (lock 8), so the
        branch below changes the construction path, not the reporting.

        ``test_non_dict_returns_empty`` asserts the resulting equality, which is
        now true by construction rather than by coincidence.
        """
        sink = _decode.current_sink()
        # Quick 261228-lg1: wire normalization (``{"id": ...}`` unwrap) runs
        # BEFORE the walk, copy-on-write, recursing into nested models.
        data = _normalize_wire(cls, data)
        kwargs = _decode.walk_model(cls, data, policy=_decode.POLICY, sink=sink)
        if _decode.POLICY.non_dict_model == "empty_classmethod" and not isinstance(data, dict):
            # Matrix row 5, now actually READ: matriz's non-dict fallback is the
            # ``empty()`` classmethod. Flipping the constant to ``"from_api_none"``
            # changes this line's behaviour, which is the property the matrix
            # claims for every cell in it.
            return cls.empty()
        # Lock 8 again: under a non-dict payload the walker already swapped its
        # field sink to ``SILENT_SINK``, so the mapping pass must be silent too
        # — otherwise a 204 body would emit one extra record per mapping field
        # on top of the terminal ``non_dict`` one.
        _apply_mapping_policy(
            cls,
            kwargs,
            sink=sink if isinstance(data, dict) else _decode.SILENT_SINK,
            raw=data,
        )
        return cls(**kwargs)

    @classmethod
    def empty(cls) -> Self:
        """Build an all-defaults instance. Emits nothing (T-29-33).

        ``empty()`` does not decode wire data: it is the nested-model default,
        the ``default_factory`` of several shipped fields, and the shape a
        non-dict payload converges on. Routing it through an emitting sink
        would produce one spurious ``missing`` record per field on every one of
        those calls and would break the terminal-``non_dict`` rule.
        """
        kwargs = _decode.walk_model(cls, {}, policy=_decode.POLICY, sink=_decode.SILENT_SINK)
        _apply_mapping_policy(cls, kwargs, sink=_decode.SILENT_SINK)
        return cls(**kwargs)

    def __bool__(self) -> bool:
        """A model carrying nothing is falsy (Phase 35, NOBJ-01).

        Emptiness is decided field by field against ``empty()``, so ``if
        snapshot:`` answers "did the wire carry anything for this shape" and
        never "did the request succeed". A field that is meaningful on its own
        should still be asked directly.
        """
        return self != type(self).empty()


# ----------------------------------------------------------------------
# Identifiers
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class InstrumentId(_SafeModel):
    """Canonical identifier for an instrument (§5.1)."""

    marketId: MarketId | None = None
    symbol: str | None = None


@dataclass(frozen=True)
class AccountId(_SafeModel):
    """Account wrapper used by WebSocket subscriptions (§7.1)."""

    id: str | None = None


# ----------------------------------------------------------------------
# Segments and instruments
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class Segment(_SafeModel):
    """Market segment descriptor (§4.1)."""

    marketSegmentId: SegmentId | None = None
    marketId: MarketId | None = None


@dataclass(frozen=True)
class Instrument(_SafeModel):
    """Instrument header returned by list endpoints (§5.1)."""

    instrumentId: InstrumentId = field(default_factory=InstrumentId.empty)
    cficode: CFICode | None = None


@dataclass(frozen=True)
class TickPriceRange(_SafeModel):
    """One tick-size band inside :attr:`InstrumentDetail.tickPriceRanges` (§5.2).

    Live-capture provenance (D-04a class ``baseline``): field set taken verbatim
    from ``.planning/verification/schemas/matriz-client/get-instrument-detail.remarkets.json``,
    captured 2026-06-10T01:01:55Z against ``https://api.remarkets.primary.com.ar``
    (reMarkets, symbol ``SOJ.ROS/NOV26 308 P``). The capture records exactly one
    key ``"0"`` carrying exactly these three names. Not from the vendor doc and
    not from a mock — the samples at ``documentation/Primary-API.md:330,378,454``
    agree on all three names, on the single key and on the runtime types, and are
    cited here as **vendor-documented corroboration only**, never as a capture.

    ``lowerLimit`` is declared ``float | None`` although the capture records
    ``int`` on the wire: ``_decode.walk_field``'s ``float`` arm widens ``int`` to
    ``float`` BEFORE consulting ``scalar_passthrough``, so the widening is silent
    and fabricates no divergence (37-RESEARCH F-5; identical reasoning to Phase
    36's ``BookLevel.price``). A future reader must not "fix" it to ``int`` —
    that would start reporting a divergence on every well-formed payload.
    ``upperLimit`` was ``null`` in every observed sample, so an absent one
    answers ``None`` rather than a typed zero.

    The roster is CLOSED at these three keys because that is what the capture
    shows (T-37-08). A fourth key the vendor adds later is discarded from the
    model but reported as a non-fatal ``extra`` divergence by the walker, which
    is the "closed roster + divergence reporting" form Phase 36's
    ``MarketDataEntries`` established for a partially observed payload.
    """

    lowerLimit: float | None = None
    upperLimit: float | None = None
    tick: float | None = None


@dataclass(frozen=True)
class InstrumentDetail(_SafeModel):
    """Full instrument detail (§5.2).

    The Primary API omits many fields depending on segment/CFI; safe defaults
    keep attribute access non-throwing.

    0.5.3 (quick 261228-ozz): the last seven fields (``securityId`` ..
    ``symbol``) were observed live on bbsa in all 13,665 instruments returned by
    ``/rest/instruments/details``. ``settlType`` is TEXT here, while in
    :class:`PositionInstrument` / :class:`DetailedPositionItem` it is an ``int``:
    each is declared as it arrives. ``securityType`` and ``symbol`` were ALWAYS
    ``null`` live, so their ``str`` type is ASSUMED from the name, not observed.
    """

    instrumentId: InstrumentId = field(default_factory=InstrumentId.empty)
    cficode: CFICode | None = None
    segment: Segment = field(default_factory=Segment.empty)
    lowLimitPrice: float | None = None
    highLimitPrice: float | None = None
    minPriceIncrement: float | None = None
    minTradeVol: float | None = None
    maxTradeVol: float | None = None
    tickSize: float | None = None
    contractMultiplier: float | None = None
    roundLot: float | None = None
    priceConvertionFactor: float | None = None
    maturityDate: str | None = None
    currency: Currency | None = None
    orderTypes: list[OrderType] = field(default_factory=list)
    timesInForce: list[TimeInForce] = field(default_factory=list)
    instrumentPricePrecision: int | None = None
    instrumentSizePrecision: int | None = None
    securityDescription: str | None = None
    # D-05: a string-keyed MAPPING, never ``list[TickPriceRange]``. All three
    # observed samples carry exactly one key ``"0"``; nothing observed proves the
    # keys are contiguous or ordered, and flattening to a list would assert a
    # sequence property no evidence supports.
    tickPriceRanges: dict[str, TickPriceRange] = field(default_factory=dict)
    # 0.5.3 (quick 261228-ozz): observed live on bbsa in all 13,665 instruments
    # (each produced an ``extra`` decode divergence with 0.5.2), appended at the
    # END so the existing positional order is preserved. ``settlType`` is TEXT
    # here (it is an ``int`` inside ``Position.instrument``): declared as it
    # arrives. ``securityType`` and ``symbol`` were ALWAYS ``null`` live, so their
    # ``str`` type is ASSUMED from the name.
    securityId: str | None = None
    securityIdSource: str | None = None
    settlType: str | None = None
    strike: float | None = None
    underlying: str | None = None
    securityType: str | None = None
    symbol: str | None = None


# ----------------------------------------------------------------------
# Orders
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class NewOrderResponse(_SafeModel):
    """Identifiers returned by ``newSingleOrder`` / ``replaceById`` / ``cancelById`` (§6.3)."""

    clientId: str | None = None
    proprietary: str | None = None


@dataclass(frozen=True)
class Order(_SafeModel):
    """Single order status record (§6.8).

    ``orderId`` is ``None`` until the exchange accepts the order (§13).

    ``accountId`` stays declared ``str | None`` (0.5.0, option b): the wire
    object ``{"id": "5208"}`` is unwrapped to ``"5208"`` before the walk by
    :func:`_normalize_wire`; a plain string is still accepted. Inherited by
    :class:`OrderReport`, so the WS execution reports get the same unwrap.
    """

    _wire_id_wrapped = frozenset({"accountId"})  # unannotated on purpose (see _SafeModel)

    orderId: str | None = None
    clOrdId: str | None = None
    proprietary: str | None = None
    execId: str | None = None
    accountId: str | None = None
    instrumentId: InstrumentId = field(default_factory=InstrumentId.empty)
    price: float | None = None
    orderQty: float | None = None
    ordType: OrderType | None = None
    side: Side | None = None
    timeInForce: TimeInForce | None = None
    transactTime: str | None = None
    avgPx: float | None = None
    lastPx: float | None = None
    lastQty: float | None = None
    cumQty: float | None = None
    leavesQty: float | None = None
    status: OrderStatus | None = None
    text: str | None = None
    # 0.5.0 (quick 261228-lg1): fields observed live against bbsa with 0.4.0,
    # appended at the END so the existing positional order is preserved.
    displayQty: int | None = None
    # TEXT on the wire (e.g. ``"true"``), not a JSON boolean — declared ``str``
    # so the observed shape decodes silently. Do not coerce to ``bool``.
    iceberg: str | None = None
    numericOrderId: str | None = None
    originatingUsername: str | None = None
    secondaryTradeID: str | None = None
    # 0.5.2 (quick 261228-nx0): observed live against bbsa with 0.5.1 on CANCEL
    # requests (``get_order_status`` / ``get_all_orders``): the clOrdId of the
    # original order. TEXT on the wire — declared ``str``; do not coerce to a
    # number. Absent on ordinary orders -> ``None``. Appended at the END.
    origClOrdId: str | None = None


@dataclass(frozen=True)
class OrderReport(Order):
    """Execution report (§7.5) — superset of :class:`Order`."""

    wsClOrdId: str | None = None


# ----------------------------------------------------------------------
# Market data
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class MarketDataLevel(_SafeModel):
    """Price level inside an order-book entry (``BI`` / ``OF``)."""

    price: float | None = None
    size: int | None = None


@dataclass(frozen=True)
class MarketDataEntryValue(_SafeModel):
    """Scalar market-data entry (``LA``, ``SE``, ``OI`` …) per §8.1."""

    price: float | None = None
    size: int | None = None
    date: int | None = None


@dataclass(frozen=True)
class MarketDataSnapshot(_SafeModel):
    """Market-data response (§8.1).

    Each entry is optional in the wire payload; missing entries fall back
    to safe defaults so chained access (``snapshot.SE.price``) never
    raises.

    Phase 37 / ``NOBJ-MTZ-02`` adds six human-facing alias properties over the
    wire-named entry fields, in the form ``market-data-client`` established in
    Phase 36 (``MarketDataEntries``). Three things a future reader needs:

    1. **They are views and carry no behaviour.** Each is a single ``return``
       of the wire attribute — no copy, no cache, no default and no
       transformation, and none has a setter. ``test_null_object.py``'s
       ``test_each_alias_returns_the_identical_object_on_a_rest_parsed_snapshot``
       asserts this with ``is`` rather than ``==``, which is what makes a
       copying or caching alias fail rather than pass unnoticed.
    2. **``OP`` is excluded on purpose**, and so are ``HI``, ``LO``, ``TV`` and
       matriz's extra ``IV`` / ``EV`` / ``NV`` / ``ACP``. ``OP`` arrives as a
       BARE SCALAR rather than an ``{price, size, date}`` entry object — the
       comment at the ``CL`` declaration below already records that asymmetry
       (issue #102) — so an ``open`` alias would return a float where its five
       siblings return a model. The Phase 36 template excluded the scalar
       entries for the same reason.
    3. **This ONE class is both surfaces.** It is the REST return type of the
       ``/marketdata`` endpoints AND the payload type of
       :attr:`MarketDataFrame.marketData`, the WebSocket ``type == "Md"`` frame
       model. The six properties therefore serve the WebSocket surface with no
       ``ws_client.py`` change whatsoever (37-RESEARCH F-12) — a separate
       WS-side alias change would be a no-op. Because properties are invisible
       to :func:`typing.get_type_hints` and to :func:`dataclasses.fields`
       (Phase 35 criterio 5, D-16), they are equally invisible to
       ``_decode.walk_model`` and add no decode path on either surface.
    """

    BI: list[MarketDataLevel] = field(default_factory=list)
    OF: list[MarketDataLevel] = field(default_factory=list)
    LA: MarketDataEntryValue = field(default_factory=MarketDataEntryValue.empty)
    SE: MarketDataEntryValue = field(default_factory=MarketDataEntryValue.empty)
    OI: MarketDataEntryValue = field(default_factory=MarketDataEntryValue.empty)
    # CL viene como objeto {price, size, date} en la wire format (§8.1),
    # igual que LA/SE/OI. OP en cambio es escalar. Ver issue #102.
    CL: MarketDataEntryValue = field(default_factory=MarketDataEntryValue.empty)
    OP: float | None = None
    HI: float | None = None
    LO: float | None = None
    TV: float | None = None
    IV: float | None = None
    EV: float | None = None
    NV: float | None = None
    ACP: float | None = None

    @property
    def bids(self) -> list[MarketDataLevel]:
        """Human-facing alias over the wire-named field ``BI`` (NOBJ-MTZ-02, D-16)."""
        return self.BI

    @property
    def offers(self) -> list[MarketDataLevel]:
        """Human-facing alias over the wire-named field ``OF`` (NOBJ-MTZ-02, D-16)."""
        return self.OF

    @property
    def last(self) -> MarketDataEntryValue:
        """Human-facing alias over the wire-named field ``LA`` (NOBJ-MTZ-02, D-16)."""
        return self.LA

    @property
    def settlement(self) -> MarketDataEntryValue:
        """Human-facing alias over the wire-named field ``SE`` (NOBJ-MTZ-02, D-16)."""
        return self.SE

    @property
    def close(self) -> MarketDataEntryValue:
        """Human-facing alias over the wire-named field ``CL`` (NOBJ-MTZ-02, D-16)."""
        return self.CL

    @property
    def open_interest(self) -> MarketDataEntryValue:
        """Human-facing alias over the wire-named field ``OI`` (NOBJ-MTZ-02, D-16)."""
        return self.OI


@dataclass(frozen=True)
class Trade(_SafeModel):
    """Historical trade record (§8.4)."""

    symbol: str | None = None
    servertime: int | None = None
    size: int | None = None
    price: float | None = None
    datetime: str | None = None


# ----------------------------------------------------------------------
# Risk API
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class PositionInstrument(_SafeModel):
    """``instrument`` object of a :class:`Position` (§9.1).

    Added in 0.5.3 (quick 261228-ozz) from the live bbsa
    ``/rest/risk/position/getPositions`` shape (2026-12-28, an account with 73
    positions): ``{"settlType": int, "symbolReference": str}``. ``settlType`` is
    an ``int`` here, while in :class:`InstrumentDetail` it is TEXT: each is
    declared as it arrives on its own endpoint.
    """

    symbolReference: str | None = None
    settlType: int | None = None


@dataclass(frozen=True)
class Position(_SafeModel):
    """Aggregated position per symbol for an account (§9.1).

    0.5.3 (quick 261228-ozz): ``instrument`` and the four ``original*`` fields
    were observed live on bbsa and are appended at the END. ``instrument`` is a
    non-optional Null Object: when absent it answers the empty, falsy
    :class:`PositionInstrument`, never ``None`` (the surface gate forbids
    ``Model | None``). ``originalBuySize`` arrives as ``int`` or ``float``
    depending on the value; the ``float`` declaration widens ``int`` silently.
    """

    symbol: str | None = None
    buySize: float | None = None
    buyPrice: float | None = None
    sellSize: float | None = None
    sellPrice: float | None = None
    totalDailyDiff: float | None = None
    totalDiff: float | None = None
    tradingSymbol: str | None = None
    # 0.5.3 (quick 261228-ozz): observed live on bbsa, appended at the END.
    instrument: PositionInstrument = field(default_factory=PositionInstrument.empty)
    originalBuyPrice: float | None = None
    originalSellPrice: float | None = None
    originalBuySize: float | None = None
    originalSellSize: float | None = None


@dataclass(frozen=True)
class DetailedPositionItem(_SafeModel):
    """One element of :attr:`InstrumentPositionReport.detailedPositions` (§9.2).

    Added in 0.5.3 (quick 261228-ozz). **Provenance: LIVE-MEASURED** on bbsa
    (``/rest/risk/detailedPosition``, 2026-12-28, an account with 73 positions;
    in every entry the list carried exactly one element with these 25 fields),
    corroborated by ``documentation/Primary-API.md:1710-1744``.

    Sizes, prices and amounts are declared ``float | None``: several arrive as
    ``int`` or ``float`` depending on the value, and the walker widens ``int``
    to ``float`` silently. ``settlType`` and ``settlementDate`` are ``int``
    (``settlementDate`` looks like epoch MILLISECONDS and is NOT converted).
    ``currency`` is plain ``str``: live values such as ``"USD G"`` are not
    guaranteed to fit the ``Currency`` Literal.

    ``detailedDailyDiff`` (vendor sample ``Primary-API.md:1733-1742``) was NOT
    observed in any of the 73 live elements and stays unmodelled: if it arrives
    it is reported as a non-fatal ``extra`` divergence.
    """

    symbolReference: str | None = None
    settlType: int | None = None
    settlementDate: int | None = None
    contractType: str | None = None
    priceConversionFactor: float | None = None
    contractSize: float | None = None
    marketPrice: float | None = None
    currency: str | None = None
    exchangeRate: float | None = None
    contractMultiplier: float | None = None
    totalInitialSize: float | None = None
    buyInitialSize: float | None = None
    sellInitialSize: float | None = None
    buyInitialPrice: float | None = None
    sellInitialPrice: float | None = None
    totalFilledSize: float | None = None
    buyFilledSize: float | None = None
    sellFilledSize: float | None = None
    buyFilledPrice: float | None = None
    sellFilledPrice: float | None = None
    totalCurrentSize: float | None = None
    buyCurrentSize: float | None = None
    sellCurrentSize: float | None = None
    marketValue: float | None = None
    tradingSymbol: str | None = None


@dataclass(frozen=True)
class InstrumentPositionReport(_SafeModel):
    """One ``report[contractType][symbol]`` entry of :class:`DetailedPosition` (§9.2).

    **Provenance: LIVE-MEASURED** (0.5.3, quick 261228-ozz). The roster was
    measured on bbsa (``/rest/risk/detailedPosition``, 2026-12-28, an account
    with 73 positions): ``instrumentCurrentSize``, ``instrumentFilledSize``,
    ``instrumentInitialSize``, ``instrumentMarketValue`` and
    ``detailedPositions``. It is no longer "vendor-documented, UNMEASURED": the
    three original sizes were transcribed in Phase 37 from
    ``documentation/Primary-API.md:1745-1747`` and the live run confirmed them.

    **``detailedPositions`` is modelled now.** It was the subtree D-07 deferred
    while nobody had seen it on the wire; the live measurement gives its element
    shape, modelled as :class:`DetailedPositionItem` (25 fields). The
    ``detailedDailyDiff`` object the vendor sample shows inside each element
    (``:1733-1742``) was not observed live and stays unmodelled.

    **The cost of the closed roster, disclosed (T-37-12).** This is a closed
    dataclass, so any key the vendor adds later is DISCARDED: its value never
    reaches the caller. Detection is not silent, and it runs on BOTH the
    mechanisms this repo has:

    - the decoder emits a non-fatal ``extra`` divergence for each dropped key
      (reported, never raised, not even under ``strict_decode``), on the
      ``matriz_client`` logger;
    - ``main_matriz.py``'s probe 20 diffs the wire payload against this roster
      through ``verification/safemodel_diff.py`` and files a ``SHAPE`` finding in
      the append-only ``.planning/verification/matriz-client-findings.md``.

    Widening the roster is the right answer once a live run MEASURES a new key.

    **No field is a mapping** (a list is not a mapping) — F-11 measured that
    ``test_no_mapping_carrying_model_is_ever_a_nested_field_type`` walks a
    single level of ``__args__``, so a mapping declared on a model nested at
    depth 2 (which this class is) would be invisible to that guard. Keeping the
    model, and :class:`DetailedPositionItem`, mapping-free is the answer.

    The wire carries ``int`` or ``float`` for the sizes and the market value
    depending on the value; they are declared ``float | None`` because
    ``_decode.walk_field``'s ``float`` arm widens ``int`` BEFORE consulting
    ``scalar_passthrough``, so the widening is silent and fabricates no
    divergence — same reasoning as ``TickPriceRange``'s ``lowerLimit``. Do not
    "fix" them to ``int``.
    """

    instrumentInitialSize: float | None = None
    instrumentFilledSize: float | None = None
    instrumentCurrentSize: float | None = None
    # 0.5.3 (quick 261228-ozz): observed live on bbsa, appended at the END.
    instrumentMarketValue: float | None = None
    detailedPositions: list[DetailedPositionItem] = field(default_factory=list)


@dataclass(frozen=True)
class DetailedPosition(_SafeModel):
    """Detailed position aggregated per account (§9.2).

    ``lastCalculation`` is an epoch in MILLISECONDS (confirmed live on bbsa,
    2026-12-28: a 13-digit ``int``; the vendor sample at ``Primary-API.md:1791``
    is a number too). It is returned RAW and never converted. Declared
    ``int | None`` since 0.5.3; 0.5.2 declared ``str`` and every live payload
    produced a ``type`` divergence (fatal under ``strict_decode``).
    """

    account: str | None = None
    totalDailyDiffPlain: float | None = None
    totalMarketValue: float | None = None
    # TWO levels of vendor-open keys — ``contractType`` then ``symbol``
    # (``Primary-API.md:1707-1790``) — decoded by the self-recursing mapping
    # axis (D-06/D-07). Neither level is enumerable, so this is the only honest
    # shape: flattening it would fabricate an enum of contract types, and
    # forcing it to share a container shape with
    # ``AccountReport.detailedAccountReports`` would be wrong in the other
    # direction — that field is genuinely ONE level (37-RESEARCH F-7/F-8).
    #
    # NAMING SLIP, recorded so a later verification pass does not chase a ghost:
    # ``REQUIREMENTS.md`` and ``ROADMAP.md`` both say "AccountReport.report".
    # ``AccountReport`` has no ``report`` field and never did — the field is
    # ``DetailedPosition.report``, right here.
    report: dict[str, dict[str, InstrumentPositionReport]] = field(default_factory=dict)
    # Epoch MILLISECONDS (live ``int``, 13 digits; vendor ``:1791`` is a number).
    # RAW value, NOT converted. 0.5.3 (quick 261228-ozz) corrected the declared
    # type from ``str`` to ``int``: with 0.5.2 the live ``int`` produced a
    # ``type`` divergence, fatal under ``strict_decode``.
    lastCalculation: int | None = None


@dataclass(frozen=True)
class AvailableToOperateCash(_SafeModel):
    """``availableToOperate.cash`` of a :class:`DetailedAccountReport` (§9.3).

    Added in 0.5.0 (quick 261228-lg1) from the live bbsa account report observed
    with 0.4.0, corroborated by ``documentation/Primary-API.md:1861-1873``.
    ``detailedCash`` is keyed by currency; the keys are DYNAMIC (observed:
    ``"ARS"``, ``"U$S"``, ``"USD C"``, ``"USD D"``, ``"USD DB"``, ``"USD G"``,
    ``"USD MtR"``, ``"USD R"``, ``"USD UY"``; the vendor sample also shows
    ``"ARS BCRA"`` and ``"EUR"``), so it is a ``dict[str, float]``, never fixed
    fields. ``int`` amounts are widened to ``float`` silently by the walker.
    """

    totalCash: float | None = None
    detailedCash: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class AvailableToOperate(_SafeModel):
    """``availableToOperate`` of a :class:`DetailedAccountReport` (§9.3).

    Added in 0.5.0 (quick 261228-lg1); see :class:`AvailableToOperateCash` for
    provenance. ``cash`` is a non-optional Null Object (an absent or null
    ``cash`` answers the empty, falsy model) because the Phase 38 surface gate
    forbids ``Model | None`` fields. The vendor sample's ``credit`` (``null``
    there, absent from the live shape, type unknown) is NOT modelled: if it
    arrives it is reported as a non-fatal ``extra`` divergence.
    """

    cash: AvailableToOperateCash = field(default_factory=AvailableToOperateCash.empty)
    movements: float | None = None
    total: float | None = None
    pendingMovements: float | None = None


@dataclass(frozen=True)
class CurrencyBalanceDetail(_SafeModel):
    """One currency entry of ``currencyBalance.detailedCurrencyBalance`` (§9.3).

    Added in 0.5.0 (quick 261228-lg1), from the live bbsa shape and
    ``documentation/Primary-API.md:1828-1859``.
    """

    consumed: float | None = None
    available: float | None = None


@dataclass(frozen=True)
class CurrencyBalance(_SafeModel):
    """``currencyBalance`` of a :class:`DetailedAccountReport` (§9.3).

    Added in 0.5.0 (quick 261228-lg1). ``detailedCurrencyBalance`` is keyed by
    currency with DYNAMIC keys (see :class:`AvailableToOperateCash`), so it is a
    ``dict[str, CurrencyBalanceDetail]``; each value decodes to a model
    instance, never a raw dict, through the depth-agnostic mapping pass.
    """

    detailedCurrencyBalance: dict[str, CurrencyBalanceDetail] = field(default_factory=dict)


@dataclass(frozen=True)
class DetailedAccountReport(_SafeModel):
    """One ``detailedAccountReports[key]`` entry of :class:`AccountReport` (§9.3).

    **Provenance (0.5.0, quick 261228-lg1).** The roster now has three fields:
    ``settlementDate`` (``documentation/Primary-API.md:1888``) and the two
    subtrees ``availableToOperate`` and ``currencyBalance``. Those two were
    DEFERRED in Phase 37 (D-07) as unobserved; they are no longer deferred. Their
    shape is the LIVE bbsa account report observed with matriz-client 0.4.0,
    where each surfaced as a ``decode divergence``, corroborated by the vendor
    sample at ``Primary-API.md:1828-1887``. Both carry open-keyed currency maps,
    modelled as ``dict[str, ...]`` rather than fixed fields, and decoded by the
    depth-agnostic mapping pass (``_apply_mapping_policy``) at depth 3 and 4.

    Both object-valued fields are non-optional Null Objects
    (``field(default_factory=X.empty)``): an absent or null subtree answers the
    empty, falsy model, never ``None``, because the Phase 38 surface gate
    (``tools/check_surface_types.py``) forbids ``Model | None``. Only scalar
    fields default to ``None``.

    **What is still not modelled.** ``availableToOperate.credit`` (``null`` in
    the vendor sample, absent from the live shape, type unknown) and the outer
    ``errorDetail`` are left out on purpose. If they arrive they are reported as
    non-fatal ``extra`` divergences (reported, never raised, not even under
    ``strict_decode``) and probe 20 of ``main_matriz.py`` diffs the wire against
    this roster through ``verification/safemodel_diff.py``. The roster stays
    closed: a key the vendor adds later is discarded from the model and
    reported the same way (T-37-12).

    This entry sits under **ONE** level of vendor-open keys, unlike
    :class:`InstrumentPositionReport` which sits under two. The asymmetry is
    measured (37-RESEARCH F-7/F-8), not an oversight.

    ``settlementDate`` is an epoch-millis ``int`` on the wire and is declared
    ``int | None`` accordingly.
    """

    settlementDate: int | None = None
    availableToOperate: AvailableToOperate = field(default_factory=AvailableToOperate.empty)
    currencyBalance: CurrencyBalance = field(default_factory=CurrencyBalance.empty)


@dataclass(frozen=True)
class AccountReport(_SafeModel):
    """Full account report with cash, margins and portfolio (§9.3)."""

    accountName: str | None = None
    marketMember: str | None = None
    marketMemberIdentity: str | None = None
    collateral: float | None = None
    margin: float | None = None
    availableToCollateral: float | None = None
    # ONE level of vendor-open keys (``Primary-API.md:1826-1890``). Deliberately
    # NOT mirrored on ``DetailedPosition.report``'s two-level shape — F-7
    # measured the asymmetry and forcing a shared depth here would fabricate a
    # level of keys the vendor sample does not show.
    detailedAccountReports: dict[str, DetailedAccountReport] = field(default_factory=dict)
    # D-02: a SCALAR leaf, not a mapping and not a model. Evidence: the vendor
    # sample carries a bare number at ``Primary-API.md:1894``
    # (``"portfolio":60240``), and the identical value appears as
    # ``"totalMarketValue":60240`` for the SAME account in the detailed-position
    # sample (``:1706``) — which is what makes "account market value" the
    # reading rather than "an object we failed to model". Consequence: it leaves
    # the mapping axis entirely (``_apply_mapping_policy`` no longer visits it)
    # and a malformed value is now a reported ``type`` divergence, fatal under
    # strict mode, instead of silently collapsing to ``{}`` (T-37-14).
    portfolio: float | None = None
    ordersMargin: float | None = None
    currentCash: float | None = None
    dailyDiff: float | None = None
    uncoveredMargin: float | None = None
    # 0.5.0 (quick 261228-lg1): fields observed live against bbsa with 0.4.0
    # (also at ``Primary-API.md:1891-1893``), appended at the END.
    hasError: bool | None = None
    # RAW value, deliberately NOT converted. Epoch MILLISECONDS: the Primary API
    # documentation never states its unit (13-digit sample ``1669996836647`` at
    # ``Primary-API.md:1893``), but it is CONFIRMED by live observation on bbsa
    # (0.5.3, quick 261228-ozz: 2026-12-28 values decode to that date).
    lastCalculation: int | None = None
    uncoveredMarginA3: float | None = None


@dataclass(frozen=True, slots=True)
class Pesos:
    """ARS (pesos) available balance of an account at settlement terms 0 and 1.

    Returned by ``get_pesos(account_id)`` (0.5.1, quick 261228-m19), computed
    from ``GET /rest/risk/accountReport/{account_id}``:

    - ``t0`` = ``accountData.detailedAccountReports["0"]
      .currencyBalance.detailedCurrencyBalance["ARS"].available``;
    - ``t1`` = the same amount of term ``"1"``. When term ``"1"`` is absent
      (closed market) or carries no ARS ``available`` amount, ``t1 == t0``
      (a normal case: no error, no warning).

    Deliberately NOT a ``_SafeModel``: it is computed by the client, never
    decoded from the wire, and both fields are required non-null floats. A
    missing term ``"0"`` / ARS amount raises ``PrimaryAPIError`` instead of
    defaulting to ``0``/``None``.

    0.5.2 (quick 261228-nx0): :meth:`from_account_report` derives it from an
    :class:`AccountReport` the caller already has, with no HTTP call.
    """

    t0: float
    t1: float

    @classmethod
    def from_account_report(cls, report: AccountReport, account_id: str | None = None) -> Pesos:
        """Extract :class:`Pesos` (ARS ``available`` of terms ``"0"``/``"1"``) from ``report``.

        Pure: no HTTP call, no logging. Same rules as ``get_pesos``
        (``261228-m19-REQUEST.md``), which delegates here:

        1. ``t0``/``t1`` come from ``detailedAccountReports["0"|"1"]
           .currencyBalance.detailedCurrencyBalance["ARS"].available``.
        2. Term ``"1"`` absent (closed market) -> ``t1 = t0``, silently.
        3. Term ``"1"`` without ``currencyBalance`` / ``"ARS"`` / a numeric
           ``available`` -> ``t1 = t0``, silently.
        4. Term ``"0"`` absent, or without a numeric ARS ``available`` -> raises
           :class:`PrimaryAPIError` naming the account and what was missing; it
           never returns ``0`` or ``None``.
        6. ``currentCash`` / ``availableToOperate`` are never read: they mix every
           currency valued in pesos, not only ARS.

        ``account_id`` only names the account in the rule-4 error message. When
        omitted, ``report.accountName`` is used: the Risk API's ``accountName`` is
        the same identifier ``get_account_report(account_name)`` and
        ``get_pesos(account_id)`` take.

        Use it to avoid a second ``GET /rest/risk/accountReport`` when the
        report is already at hand: the Risk API answers 429 to back-to-back
        calls (~1 request per second).
        """
        account = report.accountName if account_id is None else account_id
        terms = report.detailedAccountReports
        term0 = terms.get("0")
        if term0 is None:
            raise PrimaryAPIError(
                status="ERROR",
                description=(
                    f"get_pesos: account {account!r}: settlement term '0' missing from "
                    f"accountData.detailedAccountReports (terms present: {sorted(terms)})"
                ),
                message=None,
            )
        t0 = _ars_available(term0)
        if t0 is None:
            raise PrimaryAPIError(
                status="ERROR",
                description=(
                    f"get_pesos: account {account!r}: settlement term '0' carries no ARS "
                    "available balance in currencyBalance.detailedCurrencyBalance"
                ),
                message=None,
            )
        t1 = _ars_available(terms.get("1"))
        return cls(t0=t0, t1=t0 if t1 is None else t1)


def _ars_available(term: DetailedAccountReport | None) -> float | None:
    """ARS ``available`` of one settlement term, or ``None`` if not usable.

    Only a real number (``int``/``float``, never ``bool``) is accepted; any
    other value (absent, null, text, container) answers ``None`` and is never
    coerced (T-m19-01).
    """
    if term is None:
        return None
    detail = term.currencyBalance.detailedCurrencyBalance.get("ARS")
    if detail is None:
        return None
    amount: object = detail.available
    if isinstance(amount, bool) or not isinstance(amount, int | float):
        return None
    return float(amount)


# ----------------------------------------------------------------------
# WebSocket frames
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class MarketDataFrame(_SafeModel):
    """Market-data WebSocket frame (``type == "Md"``, §8.2)."""

    type: str | None = None
    timestamp: int | None = None
    instrumentId: InstrumentId = field(default_factory=InstrumentId.empty)
    marketData: MarketDataSnapshot = field(default_factory=MarketDataSnapshot.empty)


@dataclass(frozen=True)
class ExecutionReportFrame(_SafeModel):
    """Execution-report WebSocket frame (``type == "or"``, §7.5)."""

    type: str | None = None
    timestamp: int | None = None
    orderReport: OrderReport = field(default_factory=OrderReport.empty)


@dataclass(frozen=True)
class UnknownFrame:
    """Catch-all for WebSocket frames whose ``type`` is not modeled.

    Preserves the raw payload in :attr:`raw` so callers can still inspect
    forward-compatible fields without losing information. Implements the
    ``from_api``/``empty`` duck-typed contract so the WS dispatcher can
    treat it like any other frame model.

    Phase 29: exempt from the walker entirely per ``29-SEMANTICS-MATRIX.md``
    Section 3(c) — under a naive extra-key rule every key of every unknown
    frame would be "extra", but those keys are a deliberate catch-all, not a
    modelling gap. All three methods below stay hand-written and untouched.

    Phase 35 (D-08): the third of them is ``__bool__``. This class does not
    inherit :class:`_SafeModel`, but it IS a member of the public
    ``PrimaryWsMessage`` union, so ``if frame:`` has to read the same for every
    variant a caller can receive.
    """

    type: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_api(cls, data: Any) -> Self:
        if not isinstance(data, dict):
            return cls()
        return cls(type=data.get("type"), raw=dict(data))

    @classmethod
    def empty(cls) -> Self:
        return cls()

    def __bool__(self) -> bool:
        return self != type(self).empty()


PrimaryWsMessage = MarketDataFrame | ExecutionReportFrame | UnknownFrame
"""Union of inbound WebSocket frame variants surfaced to user callbacks."""
