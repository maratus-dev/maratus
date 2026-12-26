"""Why a number I sent changed: the request read as known at the moment it was sent (`known_as_of`, known.py) and as
known now, both as of the day it was asked as of then, so that the rows loaded after that moment are the only
difference (docs: SEMANTICS section 12, "Revisions").

`revision` gives the change of the whole and of each group of a dimension (a calendar key too: the days the late rows
were for), the largest first, each group's share of the whole's change for a sum or a count, as `change_by` gives a
change between periods; and the number of the rows loaded after the moment, per fact, in the request's period and
filters. `revision_drivers` ranks the dimensions that explain the change of a ratio (or of a sum against its volume)
as `drivers` ranks a change between periods: change.py's split into mix and rate of each candidate's groups, the
readings in place of the periods.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .change import SUMS, Split, _part_t, split_request
from .compared import asked
from .compiler import _reads, compile_query, parse
from .dialect import DialectLike, DuckDB
from .dialect import dialect as get_dialect
from .drill import _additive
from .drivers import MAX_DIMENSIONS, MAX_GROUPS, MIN_SHARE, Search, label, scan, shown
from .errors import Conflict, QueryError, dated
from .formula import parse_reference
from .known import KNOWN, cut_fact, known_tables
from .known import shown as moment_shown
from .model import Measure, Model
from .notes import Note
from .request import Query, key_of, request_paths, values_only, with_anchor, with_formulas

THEN, NOW, CHANGE, SHARE, TOTAL = "then", "now", "change", "share", "is_total"
REFUSED = ("by", "totals", "subtotals", "sort", "limit", "having", "sort_groups", "fill", "min_group", "candidates", "chart", "others")   # the revision sets the rows itself
OWN = (KNOWN, "snapshot", "intervals")
LATE = "__late_rows"          # the measure added to count a fact's rows loaded after the moment


@dataclass(frozen=True, slots=True)
class Revision:
    """The statement of a revision and how its rows become the answer: steps 0 and 1 the readings then and now by the
    dimension, 2 and 3 their wholes, 4 + j the rows of the j-th fact in `late` loaded after the moment."""
    sql: str
    measure: str
    dimension: str | None
    sent: dt.datetime                 # the moment, in UTC
    as_of: dt.date
    period: tuple[dt.date, dt.date] | None
    adds: bool                        # a sum or a count: the groups' changes add up to the whole's
    late: tuple[str, ...]             # the facts read with `loaded_at`, whose late rows are counted
    whole: tuple[str, ...]            # the facts read without it: their late rows are in both readings
    notes: tuple[Note, ...]
    limit: int

    @property
    def columns(self) -> tuple[str, ...]:
        return (*([self.dimension] if self.dimension else []), THEN, NOW, CHANGE, *([SHARE] if self.adds and self.dimension else []), TOTAL)


def readings(model: Model, body: Any, sent: Any, what: str) -> tuple[dict[str, Any], dict[str, Any], Query]:
    """The request as known at `sent` and as known now: both as of the day it was asked as of then (its `as_of`, else the
    moment's day less the model's lag), its relative period's dates fixed there; and the first parsed."""
    if not isinstance(body, dict):
        raise QueryError(f"{what}: the request is a mapping")
    if given := [k for k in OWN if k in body]:
        raise Conflict(f"{what}: the request takes no {', '.join(given)}: " + {
            KNOWN: "the moment the number was sent is `sent`",
            "snapshot": "the two readings are the rows loaded by `sent` and every row, of the tables as they are",
            "intervals": "the change is the rows loaded late, not a draw of entities: it has no interval"}[given[0]])
    if sent is None:
        raise QueryError(f"{what}: `sent` is the moment the number was sent, an ISO date and time (\"2026-04-02T09:30\") or a date")
    try:
        q = parse(model, {**body, KNOWN: sent})
    except QueryError as e:
        raise type(e)(f"{what}: {e}") from e
    if len(q.measures) != 1:
        raise QueryError(f"{what}: the request names one measure, the number that was sent")
    assert q.as_of is not None
    fixed = {"as_of": q.as_of.isoformat(), **{k: [s[0].isoformat(), s[1].isoformat()] for k in ("period", "cohort") if (s := getattr(q, k)) is not None}}
    now = {**body, **fixed}
    return {**now, KNOWN: sent}, now, q


@dated
def compile_revision(model: Model, body: Any, sent: Any, dimension: str | None = None, limit: int = 10, tables: dict[str, str] | None = None,
                     dialect: DialectLike = None, rollups: dict[str, Any] | None = None) -> Revision:
    """One statement: the request as known at `sent` and now by the dimension and whole, and the rows loaded after the
    moment per fact it reads."""
    if isinstance(body, dict) and (extra := [k for k in REFUSED if k in body]):
        raise Conflict(f"revision: the request takes no {', '.join(extra)}: the dimension is the breakdown, ordered by the size of each group's change")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= 1000:
        raise QueryError("revision: limit is a whole number from 1 to 1000")
    then, now, q = readings(model, body, sent, "revision")
    assert q.as_of is not None and q.known_as_of is not None
    m = q.measures[0]
    paths = with_anchor(with_formulas(request_paths(model, q), q.formulas), q.anchor)
    if dimension is not None and not isinstance(dimension, str):
        raise QueryError("revision: dimension is one name (country, day)")
    d = get_dialect(dialect)
    each = d.inside()
    rows = {"fill": False, "min_group": False}
    steps = {**({0: {**then, **rows, "by": [dimension]}, 1: {**now, **rows, "by": [dimension]}} if dimension else {}), 2: {**then, **rows}, 3: {**now, **rows}}
    facts = list(dict.fromkeys(f for f, _ in _reads(paths, q, asked(paths, q))[0]))
    late = [f for f in facts if cut_fact(paths, f)]
    # the rows of each such fact loaded after the moment, in the request's period and filters: a count added to the model
    counted = replace(model, measures={**model.measures, **{f"{LATE}{j}": Measure(f"{LATE}{j}", fact=f, agg="count") for j, f in enumerate(late)}})
    parts: list[exp.Expr] = []
    notes: list[Note] = []
    for n, step in steps.items():
        c = _compiled(model, step, tables, each, rollups)
        notes += [x for x in c.notes if isinstance(x, Note) and x not in notes]
        parts.append(_stacked(n, c.sql, c.columns[0] if n < 2 else None, m))
    gone = known_tables(paths, q.known_as_of, tables or {}, each, late=True)
    for j, _ in enumerate(late):
        name = f"{LATE}{j}"
        c = _compiled(counted, {**now, **rows, "measures": [name], "formulas": {}}, gone, each, None)
        parts.append(_stacked(4 + j, c.sql, None, name))
    adds = _additive(paths, m, dimension or "", q.period)
    return Revision(d.around(t.union_all(parts)), m, dimension, q.known_as_of, q.as_of, q.period, adds, tuple(late),
                    tuple(f for f in facts if f not in late), tuple(notes), limit)


def _compiled(model: Model, body: dict[str, Any], tables: dict[str, str] | None, each: DuckDB, rollups: dict[str, Any] | None) -> Any:
    try:
        return compile_query(model, values_only(parse(model, body)), tables, each, rollups)
    except QueryError as e:
        raise type(e)(f"revision, the request {'as known at ' + str(body[KNOWN]) if KNOWN in body else 'as known now'}: {e}") from e


def _stacked(step: int, sql: str, key: str | None, value: str) -> exp.Select:
    """One part of the stack: its step, the group's key (empty for a whole), the value as a double."""
    k = t.col(key, "s") if key is not None else t.lit(None)
    return t.select([t.alias(t.lit(step), "__step"), t.alias(k, "__k"), t.alias(t.cast(t.qcol(value, "s"), "DOUBLE"), "__v")], t.subquery(sql, "s"))


def revision_rows(r: Revision, rows: Sequence[Sequence[Any]]) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...], tuple[Note, ...]]:
    """The answer of a revision from the rows of its statement: a row per group, the largest changes first, at most
    `limit`, then the whole's (is_total)."""
    groups: dict[Any, list[float | None]] = {}
    whole: list[float | None] = [None, None]
    late: dict[int, float | None] = {}
    for step, key, value in ((int(x[0]), x[1], None if x[2] is None or x[2] != x[2] else float(x[2])) for x in rows):
        if step < 2:
            groups.setdefault(key, [None, None])[step] = value
        elif step < 4:
            whole[step - 2] = value
        else:
            late[step - 4] = value
    zero = r.adds                     # a sum or a count is 0 in a reading where its group has no row
    w0, w1 = ((0.0 if v is None and zero else v) for v in whole)
    total = None if w0 is None or w1 is None else w1 - w0
    shared = bool(r.adds and r.dimension)
    out = []
    for key, (a, b) in groups.items():
        a, b = (0.0 if a is None and zero else a), (0.0 if b is None and zero else b)
        ch = None if a is None or b is None else b - a
        out.append((key, a, b, ch, *((None if ch is None or not total else ch / total,) if shared else ()), False))
    out.sort(key=lambda x: (x[3] is None, -abs(x[3] or 0.0), x[0] is None, str(x[0])))
    tail = (w0, w1, total, *((1.0 if total else None,) if shared else ()), True)
    answer = (*out[:r.limit], (None, *tail)) if r.dimension else (tail,)
    notes = [_note(r, w0, w1, total, late, out)]
    if r.dimension and not r.adds:
        notes.append(Note("REVISION_NOT_ADDITIVE", f"revision: {r.measure} is not a sum or a count (or it is trimmed, or {r.dimension} is read "
                                                   f"through a bridge), so the groups' changes do not add up to the whole's: no share is given"))
    if len(out) > r.limit:
        notes.append(Note("ROWS_CUT", f"revision: the {r.limit} groups of {len(out)} with the largest changes; give `limit` for more"))
    return r.columns, tuple(answer), (*notes, *r.notes)


def _num(v: float | None) -> str:
    return "empty" if v is None else f"{v:,.6g}"


def _note(r: Revision, then: float | None, now: float | None, total: float | None, late: dict[int, float | None], groups: Sequence[tuple[Any, ...]]) -> Note:
    """REVISION: the two readings, the change, the rows loaded after the moment per fact, the groups that hold most of it."""
    span = f" over {r.period[0]} to {r.period[1]}" if r.period else ""
    said = (f"revision: {r.measure}{span} as of {r.as_of}: {_num(then)} with the rows loaded by {moment_shown(r.sent)} (`sent`), {_num(now)} "
            f"with every row loaded now, a change of {_num(total)}")
    if r.late:
        counts = [f"{int(n):,} of {f}" if (n := late.get(j)) is not None else f"{f} not counted (no link to a dimension the request reads)"
                  for j, f in enumerate(r.late)]
        said += f"; the rows loaded after {moment_shown(r.sent)} in its period and filters: {', '.join(counts)}"
    if r.whole:
        said += (f"; {', '.join(r.whole)} without `loaded_at`: their rows are read whole in both readings, so a late one of them changes "
                 f"no reading here")
    if r.dimension and total:
        top = [g for g in groups if g[3]][:3]
        if top:
            said += f"; by {r.dimension}, the largest: " + ", ".join(f"{shown(g[0])} {g[3]:+,.6g}" for g in top)
    said += ("; a row changed or deleted in place since, or a dimension's value rewritten, is in neither reading: the reading then is "
             "today's data without the rows loaded after the moment")
    return Note("REVISION", said)


@dated
def revision_drivers(model: Model, body: Any, sent: Any, compile: Callable[[dict[str, Any], dict[str, Any], Any], Split],
                     run: Callable[[str], Sequence[Sequence[Any]]], volume: Any = None, dimensions: Any = None, max_dimensions: int = MAX_DIMENSIONS,
                     max_groups: int = MAX_GROUPS, min_share: float = MIN_SHARE) -> Search:
    """The dimensions that explain the change of the request's measure between the two readings, ranked as drivers ranks
    a change between periods (its mix, rate, top group and lift); `compile` (then, now, candidate) -> the candidate's
    split of the two readings (compile_readings)."""
    if isinstance(body, dict) and (extra := [k for k in REFUSED if k in body]):
        raise Conflict(f"revision_drivers: the request takes no {', '.join(extra)}: each dimension's groups are the rows of its split")
    then, now, q = readings(model, body, sent, "revision_drivers")
    if q.period is None:
        raise QueryError("revision_drivers: the request needs `period`, the days of the number sent (\"period\": \"last 1 month\")")
    _summed(model, q, volume)
    found = scan(model, now, lambda c: compile(then, now, c), run, volume, dimensions, max_dimensions, max_groups, min_share)
    factor = ("volume",) if found.factors == 3 else ()
    columns = ("dimension", "groups", *factor, "mix", "rate", "top", "top_lift", "explained")
    rows = tuple((label(x.dimension), x.groups, *(float(p) for p in x.parts), None if x.top is None else shown(x.top), float(x.lift),
                  None if x.explained is None else float(x.explained)) for x in found.ranked)
    notes = [n for n in found.notes if n.code != "DRIVERS_CHANGE"]
    if found.whole is not None:
        (a, b), change = found.whole[1].whole, found.whole[1].change
        assert q.known_as_of is not None and q.as_of is not None
        notes.insert(0, Note("REVISION", f"revision: {q.measures[0]} over {q.period[0]} to {q.period[1]} as of {q.as_of}: {_num(a)} with the rows loaded "
                                         f"by {moment_shown(q.known_as_of)} (`sent`, start), {_num(b)} with every row loaded now (end), a change of "
                                         f"{_num(None if change is None else float(change))}; per dimension, as drivers ranks a change: mix, rate, "
                                         f"top, top_lift, explained (the readings in place of the periods)"))
    return Search(columns, rows, tuple(notes), ";\n".join(found.statements))


def _summed(model: Model, q: Query, volume: Any) -> None:
    """A sum without a volume: its groups' own changes are `revision` by the dimension; a ranking needs a ratio."""
    m = with_formulas(model, q.formulas)
    ref = parse_reference(q.measures[0], frozenset(m.measures))
    x = m.measures[ref.name] if ref is not None else None
    if volume is None and x is not None and x.volume is None and (x.base or x.nested or x.funnel) and x.agg in SUMS:
        raise Conflict(f"revision_drivers: {q.measures[0]} is a sum or a count: each group's own change is `revision` with the dimension "
                       f"(its share of the change); the ranking splits a ratio into mix and rate, or a sum against a volume: give `volume` "
                       f"(revenue per orders), or `volume` in the model")


@dated
def compile_readings(model: Model, then: dict[str, Any], now: dict[str, Any], candidate: Any, volume: Any = None, tables: dict[str, str] | None = None,
                     dialect: DialectLike = None, rollups: dict[str, Any] | None = None, limit: int | None = None) -> Split:
    """One statement holding the two readings by the candidate (a dimension, or a pair of them) with the measure, its a
    and its b and the totals row: a Split as change.py makes one for two periods, read by split_rows."""
    q, shape = split_request(model, now, volume)
    dims = (candidate,) if isinstance(candidate, str) else tuple(candidate)
    paths = request_paths(model, {**now, "by": list(dims)})
    for name in dims:
        if key_of(paths, name).kind not in ("dimension", "stage", "part"):
            raise QueryError(f"revision_drivers: {name} is a calendar key or a step of life: give it to `revision` as its dimension (the days the late rows were for)")
    d = get_dialect(dialect)
    each = d.inside()
    rows = {"by": list(dims), "totals": True, "min_group": False, **({"limit": limit + 1} if limit is not None else {})}
    common = {"measures": [shape.measure, shape.a, shape.b], "formulas": dict(shape.formulas)}
    steps = [_compiled(model, {**side, **rows, **common}, tables, each, rollups) for side in (then, now)]
    sql = d.around(t.union_all([_part_t(n, c) for n, c in enumerate(steps)]))
    seen: list[Note] = []
    for c in steps:
        seen += [n for n in c.notes if isinstance(n, Note) and n not in seen]
    assert q.period is not None and q.as_of is not None
    return Split(sql, dims, shape, (q.period, q.period), (0, "day"), q.as_of, tuple(seen), limit)


__all__ = ["CHANGE", "NOW", "SHARE", "THEN", "Revision", "compile_readings", "compile_revision", "readings", "revision_drivers", "revision_rows"]
