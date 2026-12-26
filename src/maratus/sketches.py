"""Approximate answers by sketches (`approximate` in a request; docs/design/sketches.md): what a request may ask to
approximate, the quantiles a statement reads at the ends of a sketch's rank error, and the answer's note."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any, Literal, get_args

from .dialect import DuckDB
from .dialect_sketches import MIN_VALUES
from .errors import Conflict, QueryError
from .model import Model, quantile_of
from .notes import Note

Approximate = Literal["counts", "quantiles"]     # distinct counts; medians and quantiles, of rows or of groups
KINDS: tuple[Approximate, ...] = get_args(Approximate)
End = Literal["low", "high"]
ENDS: tuple[End, ...] = get_args(End)
END_OF: dict[str, End] = {e: e for e in ENDS}
SKETCH = "__sketch"           # in the name of a measure read at an end of a rank error: `median_amount__sketch_low`
UNCUT = "__uncut"             # ... of a fact and its distinct counts read in full beside a sample
APPROXIMATE_SCHEMA = {"oneOf": [{"type": "boolean"}, {"type": "array", "items": {"enum": list(KINDS)}, "minItems": 1, "uniqueItems": True}],
                      "description": "faster on large data, each value with an interval in the columns <measure>__low and <measure>__high: `counts` (true "
                                     "is the same) the measures' distinct counts by HyperLogLog, a few percent off; `quantiles` their medians and quantiles "
                                     "by a quantile sketch. With `sample`, `counts` reads the distinct "
                                     "counts a sample cannot estimate (campaigns, products) in full. A database without the sketch counts distinct values "
                                     "exactly (PostgreSQL), and refuses `quantiles`"}


def parse_approximate(spec: Any) -> tuple[Approximate, ...]:
    """The kinds a request asks to approximate, in one order: true is ("counts",)."""
    if spec is None or isinstance(spec, bool):
        return ("counts",) if spec else ()
    if not isinstance(spec, list) or not spec or any(k not in KINDS for k in spec) or len(set(spec)) < len(spec):
        raise QueryError(f"approximate: expected true or false (true: the measures' distinct counts approximated, faster on large data), or a list "
                         f"of what to approximate, each once: {', '.join(KINDS)}")
    return tuple(k for k in KINDS if k in spec)


def refuse_unknown(kinds: tuple[Approximate, ...], d: DuckDB) -> None:
    """Refuses what the database has no sketch for (a distinct count is counted exactly there instead, with a note)."""
    if "quantiles" in kinds and d.sketches.quantiles is None:
        raise Conflict(f"approximate: {d.name} has no quantile sketch built in: leave out quantiles (they are then exact)")


def quantile_at(agg: object) -> float | None:
    """The quantile an aggregate reads, the median among them; None for any other."""
    return 0.5 if agg == "median" else quantile_of(agg)


def end_name(name: str, end: End) -> str:
    return f"{name}{SKETCH}_{end}"


def end_of(agg: object) -> tuple[End, float] | None:
    """(end, quantile) of the aggregate of a measure at an end of a rank error (with_ends): `low quantile(0.5)`."""
    if not isinstance(agg, str) or " " not in agg:
        return None
    end, inner = agg.split(" ", 1)
    return (END_OF[end], q) if end in END_OF and (q := quantile_of(inner)) is not None else None


def with_ends(model: Model, d: DuckDB) -> Model:
    """The model with every quantile at both ends of the sketch's rank error too, as measures of their own; as it is
    where the database states none."""
    ends = {n: replace(x, name=n, agg=f"{end} quantile({q!r})", guard=None) for x in model.measures.values()
            if (q := quantile_at(x.agg)) is not None and d.sketches.rank_error(q) is not None for end in ENDS for n in [end_name(x.name, end)]}
    return replace(model, measures={**model.measures, **ends})


def with_whole_counts(model: Model, names: Iterable[str]) -> Model:
    """The model with the distinct counts `names` on copies of their facts that a sample does not cut (Fact.uncut)."""
    facts, routes, measures = dict(model.facts), dict(model.routes), dict(model.measures)
    dims = dict(model.dimensions)
    for n in names:
        x = model.measures[n]
        f = model.facts[str(x.fact)]
        own = f.name + UNCUT
        if own not in facts:
            facts[own], routes[own] = replace(f, name=own, of=f.of or f.name, uncut=True), model.routes.get(f.name, {})
            for k, dim in dims.items():
                if (sql := dim.given_by(f)) is not None:
                    dims[k] = replace(dim, of_facts=(*dim.of_facts, (own, sql)))
        measures[n + UNCUT] = replace(x, name=n + UNCUT, fact=own)
    return replace(model, facts=facts, routes=routes, measures=measures, dimensions=dims)


def own_notes(notes: list[Note]) -> list[Note]:
    """The notes without those of the copies a statement reads at the ends of an error (their measure has the same)."""
    return [n for n in notes if SKETCH not in n]


def approximate_note(kinds: tuple[Approximate, ...], found: dict[Approximate, list[str]], without: list[tuple[str, str]], d: DuckDB,
                     intervals: bool, sampled: bool, ranges: bool = True) -> Note | None:
    """The note APPROXIMATE: what of the request each sketch reads (`found`: the kind -> the measures), how far it may be
    off, and the measures without an interval, each with the reason (`without`). `intervals`: the request's own
    intervals are shown, of the entities' noise. `sampled`: only the distinct counts read in full beside the sample.
    `ranges`: the answer has the columns of the errors."""
    s = d.sketches
    parts: list[str] = []
    if counted := found["counts"]:
        parts.append(f"{', '.join(counted)}: " + (f"distinct values counted approximately, as the request asked ({d.approximation})" if d.approximates else
                                                  f"counted exactly: {d.exactly or f'{d.name} has no approximate distinct count built in'}"))
    if read := found["quantiles"]:
        mid = s.rank_error(0.5)
        parts.append(f"{', '.join(read)}: read from a quantile sketch ({s.quantiles})" + ("" if mid is None else
                     f": a median's rank is within {mid * 100:.2g} % of the values from the middle; no interval in a cell of fewer than {MIN_VALUES} values"))
    if not parts:
        return None
    if sampled:
        parts.append("read over every entity, not the sampled ones: a sample cannot estimate it" + (
                     "" if not d.approximates or intervals else "; its columns __low and __high hold the sketch's error" if s.count_error is not None else
                     f"; no interval, {d.name} states no error of its approximate distinct count"))
    elif intervals:
        parts.append("the columns __low and __high are of the entities' noise: the sketch's error is not in them")
    elif d.approximates and ranges:
        parts.append("the columns __low and __high hold what the sketches' errors allow, the errors of a formula's parts added up")
        parts += [f"{name}: no interval, {why}" for name, why in without]
    return Note("APPROXIMATE", "; ".join(parts))
