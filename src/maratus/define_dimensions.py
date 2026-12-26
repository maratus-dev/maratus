"""The groups of entities a request's `define` makes (docs/design/define-groups.md): what each entity did in a window the request chooses.

    "define": {"q1": {"measure": "doses", "period": ["2026-01-01", "2026-03-31"]},
               "q2": {"measure": "doses", "period": ["2026-04-01", "2026-06-30"]},
               "plan_then": {"of": "last_plan", "period": "last 12 months"}}

Each is a dimension of this request alone, as the model writes one: a dimension from a measure (`measure`, `period`, `bins`), or a dimension
of the model from a measure or of a first or last value (`of`) read in another window. The request's `filters`, `by`, the `filters` of other
definitions and their `of` read it as they read any dimension: had doses in the first quarter and none in the second is {"q1": {"gt": 0}, "q2": 0}.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .errors import Conflict, QueryError, UnknownDimension, UnknownMeasure, _measure_words, _suggest
from .model import (
    AroundRequest,
    Bins,
    Counting,
    Dimension,
    EvenBins,
    FixedDates,
    Model,
    ModelError,
    Peers,
    QuantileBins,
    counting_spec,
    load_peers,
    peers_spec,
    quantiles_spec,
)
from .model.keys import _bins, _counted
from .notes import Note
from .request_filters import filter_names
from .request_periods import _span, counted_days

if TYPE_CHECKING:
    from .define import Defined

WITH_MEASURE = ("measure", "period", "bins", "peers", "agg", "description")
WITH_OF = ("of", "period", "description")


def is_dimension(d: dict[str, Any]) -> bool:
    """Whether a raw definition is a dimension (a value per entity), not a measure."""
    return "measure" in d or "period" in d


def dimension_parts(model: Model, at: str, d: dict[str, Any], day: dt.date | None) -> tuple[str | None, str | None, Counting, Bins, Peers | None]:
    """(measure, of, period, bins, peers) of a raw definition of a dimension, its shape checked; `day`: what a relative period counts back from."""
    allowed = WITH_MEASURE if "measure" in d else WITH_OF
    if other := [k for k in d if k not in allowed]:
        raise Conflict(f"{at}: {other[0]} beside measure: a value per entity takes {', '.join(WITH_MEASURE)}; a condition on the rows it counts goes on "
                       "a measure of its own ({of: revenue, filters: {...}}), named in measure" if "measure" in d else
                       f"{at}: {other[0]} beside period: period is the window of a value per entity ({{measure: orders, period: [from, to]}}, or a first or "
                       "last value of the model in of); a measure on other days than the request's is written measure@after(date)@before(date)")
    for key in ("measure", "of"):
        if (v := d.get(key)) is not None and (not isinstance(v, str) or not v.strip()):
            raise QueryError(f"{at}.{key}: expected a name, not {v!r}")
    if d.get("measure") is None and d.get("of") is None:
        raise QueryError(f"{at}: give `measure` (counted per entity in the period), or `of` (a dimension from a measure or a first or last value of the model)")
    try:
        bins = _bins(d.get("bins"), f"{at}.bins", measured=True)
        peers = load_peers(d.get("peers"), d.get("agg"), at, d) if "measure" in d else None
    except ModelError as e:
        raise QueryError(str(e)) from e
    return d.get("measure"), d.get("of"), _window(model, d.get("period", "as_of"), at, day), bins, peers


def _window(model: Model, value: Any, at: str, day: dt.date | None) -> Counting:
    """A definition's `period`: as a dimension of the model takes it, or counted back from as_of as the request's (`last 3 months`)."""
    if isinstance(value, str) and value not in ("as_of", "request"):
        first, last = _span(value, f"{at}.period", day or model.default_as_of(), model.calendar) or (None, None)
        assert first and last
        return FixedDates(first, last)
    try:
        return _counted(value, "")
    except ModelError as e:
        raise QueryError(f"{at}.period: {str(e).removeprefix('dimension : period: ')}, or a period counted back from as_of ('last 3 months')") from e


def built(model: Model, defined: Iterable[Defined]) -> dict[str, Dimension]:
    """The dimensions the definitions make, not checked yet (their measures may be definitions too: `checked` reads the whole model)."""
    out = {}
    for d in defined:
        if d.period is None:
            continue
        at = f"define.{d.name}"
        if d.measure is not None:
            if model.entity is None:
                raise QueryError(f"{at}.measure: a value per entity, and the model has no `entity`")
            out[d.name] = Dimension(d.name, model.entity.table, "", d.description, measure=d.measure.strip(), bins=d.bins, period=d.period, peers=d.peers)
            continue
        x = model.dimensions.get(str(d.of))
        if x is None:
            raise UnknownDimension(f"{at}.of: unknown dimension {d.of!r}: with period, of names a dimension from a measure or a first or last value of the model",
                                   _suggest(str(d.of), {n: n for n, y in model.dimensions.items() if y.measure or y.take}))
        if not x.measure and not x.take:
            raise QueryError(f"{at}.of: {d.of} reads no window: a period is of a dimension from a measure or of a first or last value"
                             + (" (a dimension over dimensions has those of the dimensions it reads)" if x.over else ""))
        out[d.name] = replace(x, name=d.name, description=d.description or x.description, period=d.period, synonyms=())
    return out


def known_measure(model: Model, d: Defined) -> None:
    """A definition's `measure` names a measure of the model or of the request."""
    if d.measure is not None and (name := d.measure.split("@")[0].strip()) not in model.measures:
        raise UnknownMeasure(f"define.{d.name}.measure: unknown measure {name!r} (a measure of the model or a definition, with modifiers; not one of "
                             "`formulas`)", _suggest(name, _measure_words(model)))


def among_names(d: dict[str, Any]) -> list[str]:
    """The dimensions a raw definition's `bins: {quantiles, among}` or `peers` reads (define.names)."""
    out = [n for key in ("bins", "peers") if isinstance(x := d.get(key), dict) for n in filter_names(x.get("among"))]
    if isinstance(peers := d.get("peers"), dict):
        same = peers.get("same")
        out += [n for n in (peers.get("alike_in"), *(same if isinstance(same, list) else [same])) if isinstance(n, str)]
    return out


def bins_spec(bins: Bins) -> dict[str, Any] | list[float]:
    """The bins as a model writes them."""
    match bins:
        case QuantileBins():
            return quantiles_spec(bins)
        case EvenBins(width, first):
            return {"width": width, **({} if first is None else {"from": first})}
        case _:
            return list(bins)


def entry_of(x: Dimension) -> dict[str, Any]:
    """The dimension as an entry of the model's `dimensions:`, for the draft."""
    bins = bins_spec(x.bins)
    labels = x.labels if isinstance(x.labels, str) else list(x.labels)
    what: dict[str, Any] = {"measure": x.measure, "per": x.per} if x.measure else {
        "fact": x.take_fact, "take": x.take, "table": x.table, "expr": x.expr, "where": x.take_where, "ties": [f"{sql} desc" if down else sql for sql, down in x.ties],
        "type": "date" if x.value_type == "date" else None}
    if x.peers is not None:
        what |= {"peers": peers_spec(x.peers), "agg": x.peers.agg}
    what |= {"period": counting_spec(x.period) if x.period != "as_of" else None, "bins": bins, "labels": labels, "description": x.description, "caveat": x.caveat}
    return {k: v for k, v in what.items() if v not in (None, "", [])}


def words(d: Defined, whose: str = "entity") -> str:
    """In words, for the note: `doses per id of patients in 2026-01-01 to 2026-03-31`; `whose`: the entity's key, so that nobody reads it as a value of a row."""
    assert d.period is not None
    if d.peers is not None:
        return f"{d.peers.agg} of {d.measure} {window_words(d.period)} over {d.peers.text()}"
    groups = f" in {d.bins.groups} groups by its quantiles" if isinstance(d.bins, QuantileBins) else ""
    return f"{d.measure} per {whose} {window_words(d.period)}{groups}" if d.measure is not None else f"{d.of} {window_words(d.period)}"


def window_words(c: Counting) -> str:
    match c:
        case FixedDates(first, last):
            return f"on {first}" if first == last else f"in {first} to {last}"
        case AroundRequest(unit, start, end):
            return f"from {start:+d} to {end:+d} {unit}s around the request's period"
        case "request":
            return "in the request's period"
        case _:
            return "on every day up to as_of"


def _spans(model: Model, defined: Iterable[Defined], period: tuple[dt.date, dt.date] | None) -> list[tuple[str, dt.date, dt.date]]:
    """(name, first day, last day) of each window with days of its own or around the request's period."""
    found = [(d.name, counted_days(d.period, period, model.calendar)) for d in defined if d.period not in (None, "as_of", "request")]
    return [(name, *days) for name, days in found if days is not None]


def refuse_ahead(model: Model, defined: Iterable[Defined], period: tuple[dt.date, dt.date] | None, as_of: dt.date) -> None:
    """A window that starts after as_of is refused: nobody has done anything in it yet, and 0 for everyone would read as 'did not'."""
    for name, first, _ in _spans(model, defined, period):
        if first > as_of:
            raise Conflict(f"define.{name}.period: starts on {first}, after as_of ({as_of}): what the entities do in it is not known yet, and 0 would say "
                           "that they did nothing; give an earlier period, or a later as_of")


def so_far(model: Model, defined: Iterable[Defined], period: tuple[dt.date, dt.date] | None, as_of: dt.date) -> Note | None:
    """WINDOW_SO_FAR: the windows that end after as_of are counted up to it; None when none does."""
    cut = [f"{name} (to {last})" for name, _, last in _spans(model, defined, period) if last > as_of]
    return Note("WINDOW_SO_FAR", f"{', '.join(cut)}: counted up to as_of, {as_of}: an entity with nothing in the window so far may still have something by its "
                                 "last day") if cut else None


__all__ = ["built", "dimension_parts", "entry_of", "is_dimension", "known_measure", "refuse_ahead", "so_far", "words"]
