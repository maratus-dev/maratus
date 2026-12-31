"""A row per value of a parameter (`by: [click_window]`): the answer of each value stacked under its value, then ordered and cut as one
answer (docs/design/parameters.md). Each value's rows are those of the request with that value in `filters`: its fills, small groups,
ranks and shares are its own, and no total adds the values up. The rows of the facts that no
value changes are written once for all of them on DuckDB (written_once.py), and read once per value elsewhere."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import replace
from typing import Any, TypeAlias, TypeVar

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .calcs import _every_one_old_enough
from .days_first import days_first
from .dialect import DuckDB
from .model import Model, lived
from .model.params import reads
from .notes import Note
from .orphans import Hoisted
from .probe import probe_of
from .request import OTHER, Query
from .request_answer import RollupUse
from .resolve import Inst, Resolver
from .row_notes import RowChecks
from .statement_types import Drafted
from .totals import _order
from .warned import Counting, NotRanked, OfValue
from .warned import names as columns_of
from .written_once import written_once

T = TypeVar("T", bound=Hashable)

Branch: TypeAlias = tuple[tuple[Any, ...], Drafted]          # the values of the parameters of `by`, and the answer with them


def stacked(ready: Sequence[tuple[Model, Query]], q: Query, parts: Sequence[Branch], tables: dict[str, str], d: DuckDB,
            known: Mapping[str, tuple[str, ...]]) -> Drafted:
    """The answer of `q` from the answer of each value (`parts`). `ready`: the model and the request of each value, ready to compile."""
    model, one = ready[0]
    first = parts[0][1].rest
    names = [p for p, _ in q.over]
    others = first.columns[len(one.by):]
    given = [{p: _value(v, model.parameters[p].values) for p, v in zip(names, values, strict=True)} for values, _ in parts]
    rests = [x.rest for _, x in parts]
    labels = [", ".join(f"{p} {v}" for p, v in zip(names, values, strict=True)) for values, _ in parts]
    counted = _counted([x.counted for _, x in parts], labels) if d.writes_once else None
    rows = t.union_all([_part(q, of, x.statement, others) for of, (_, x) in zip(given, parts, strict=True)])
    merge = OTHER in others
    columns = (*q.by, *others)
    answer = t.select([t.star()], t.subquery(rows, "u"), order_by=_order(q, merge), limit=q.limit)
    if d.writes_once and counted is None:              # the rows of the facts the values read alike, once
        written_once(days_first(answer))
    probe = probe_of(model, _probed(model, one, names), tables, d, answer, columns, merge, (), known, counted, asked=q)
    looked, sent = probe if probe is not None else (None, None)
    if counted is not None:         # the counts read the rows the answers have: written once for both, from the copies of each
        written_once(days_first(answer))
        if sent is not None:
            written_once(days_first(sent))

    def every(of: Callable[[Any], Sequence[Any]]) -> tuple[Any, ...]:
        return tuple(dict.fromkeys(x for r in rests for x in of(r)))
    notes = [_said(names, len(parts)), *_lives(_Builder(model, one, tables, d), names, [m for m, _ in ready], q.measures), *_labelled([r.notes for r in rests], labels, lambda n, at: Note(getattr(n, "code", "NO_ROWS"), f"{at}: {n}"))]
    checks = RowChecks(every(lambda r: r.checks.shares), every(lambda r: r.checks.started), every(lambda r: r.checks.distinct))

    def rolled(u: RollupUse, at: str) -> RollupUse:
        return replace(u, rows=at)
    return Drafted(answer, sent, replace(
        first, columns=columns, notes=tuple(notes), keys=q.by, rollups=tuple(_labelled([r.rollups for r in rests], labels, rolled)), probe=looked,
        reads=every(lambda r: r.reads), in_lives=every(lambda r: r.in_lives), from_anchor=every(lambda r: r.from_anchor), own_dated=every(lambda r: r.own_dated), entity_values=every(lambda r: r.entity_values), summed=every(lambda r: r.summed), compared=every(lambda r: r.compared), lookups=every(lambda r: r.lookups), windows=every(lambda r: r.windows), lived=every(lambda r: r.lived), told=every(lambda r: r.told), beside=every(lambda r: r.beside),
        apart=tuple(a for a in rests[0].apart if all(a in r.apart for r in rests)),
        parts=tuple((f, tuple(dict.fromkeys(p for r in rests for g, ps in r.parts if g == f for p in ps))) for f in every(lambda r: [g for g, _ in r.parts])), checks=checks))


def _counted(beside: Sequence[Hoisted | None], labels: Sequence[str]) -> Hoisted | None:
    """What the notes of each value's answer need counted (statement_warned.py), each with the CTEs of that answer, which it reads. Not the rows a trim does not
    rank: their note is one for all the values."""
    out = Hoisted()
    for h, at in zip(beside, labels, strict=True):
        if h is None or h.main is None:
            continue

        def own(x: exp.Select, h: Hoisted = h) -> exp.Subquery:
            return t.subquery(t.with_(x.copy(), *(c.copy() for c in h.withs), recursive=h.recursive), "e")
        for c in h.warned:
            if not isinstance(c.what, (NotRanked, OfValue)):
                columns = zip(c.select.expressions, columns_of(len(out.warned), c.what), strict=True)         # named by their place among all
                out.warned.append(Counting(t.select([t.alias(t.col(x.alias_or_name, "e"), n) for x, n in columns], own(c.select)), OfValue(c.what, at, len(labels))))
        out.empties += [replace(e, source=own(t.select([t.star()], e.source, where=e.where)), where=t.compare(t.lit(1), "=", t.lit(1))) for e in h.empties]
    return out if out.warned or out.empties else None


def _part(q: Query, given: Mapping[str, exp.Expr], statement: exp.Expr, others: Sequence[str]) -> exp.Select:
    """The rows of one value: its answer without its order, under the value (`given`: per parameter of `by`)."""
    statement.set("order", None)
    return t.select([t.alias(given[k] if k in given else t.col(k, "t"), k) for k in q.by] + [t.alias(t.col(c, "t"), c) for c in others], t.subquery(statement, "t"))


def _value(v: Any, among: tuple[Any, ...]) -> exp.Expr:
    """A parameter's value as a column, of one type for every value it lists (`among`)."""
    if isinstance(v, bool):
        return t.lit(v)
    if isinstance(v, str):
        return t.cast(t.lit(v), "VARCHAR")
    return t.cast(t.lit(v), "DOUBLE" if any(isinstance(x, float) for x in among) else "BIGINT")


def _said(names: Sequence[str], n: int) -> Note:
    what = f"{names[0]}: a parameter, not a part of the data: each of its {n} values" if len(names) == 1 else \
        f"{', '.join(names)}: parameters, not parts of the data: each of the {n} combinations of their values"
    return Note("PER_VALUE", f"{what} is an answer of its own over the same rows of the data, so the rows of different values are compared, never added up")


def _lives(b: _Builder, names: Sequence[str], models: Sequence[Model], measures: Sequence[str]) -> list[Note]:
    """LIFE_MIXED between the rows: a measure whose life window is the parameter's value counts in each row the cohorts that have lived that window, so
    rows of a longer one leave out the youngest, which the shorter ones count."""
    out = []
    for name in measures:
        used: dict[Inst, None] = {}
        for m in models:
            r = Resolver(m, b.q.guards, b.q.period)
            r.ref(name)
            used |= dict.fromkeys(i for i in r.insts if i.life)
        found = {lived(i.life): i for i in used if i.life}
        if len(found) < 2 or _every_one_old_enough(b, list(used), [i for i in used if i.life and lived(i.life) == max(found)], max(found)):
            continue
        out.append(Note("LIFE_MIXED", f"{name}: the rows of {', '.join(names)} read life windows of {', '.join(map(str, sorted(found)))} days, and each counts "
                                      f"only the cohorts that have lived its own by as_of: a shorter one also counts younger cohorts, so its rows compare "
                                      f"different cohorts; `cohort` up to {b.as_of - dt.timedelta(days=max(found) - 1)} keeps the same cohorts in every row"))
    return out


def _labelled(lists: Sequence[Sequence[T]], labels: Sequence[str], label: Callable[[T, str], T]) -> list[T]:
    """The items of every value once, and those of some values only with the values they are of."""
    out = []
    for x in dict.fromkeys(x for xs in lists for x in xs):
        at = [w for xs, w in zip(lists, labels, strict=True) if x in xs]
        out.append(x if len(at) == len(lists) else label(x, "; ".join(at)))
    return out


def _probed(model: Model, one: Query, names: Sequence[str]) -> Query:
    """The request whose filter values are looked for in the data: without the filters on dimensions that read a parameter of `by`, whose values
    differ from answer to answer."""
    dims = (model.unbound or model).dimensions
    moving = {n for n, x in dims.items() if set(reads(x.expr)) & set(names)}
    return replace(one, filters=tuple(f for f in one.filters if f[0] not in moving), filter_trees=tuple(w for w in one.filter_trees if not moving & set(w.dims())))
