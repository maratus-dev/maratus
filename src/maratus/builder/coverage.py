"""A period in which a fact has no row at all (`gaps: empty`, model/coverage.py): its measures are empty in the answer's
rows of that period, not 0 (SEMANTICS section 2, docs/design/no-data.md).

The periods that have a row are read from the fact's table once more, whatever the request filters (nobody's row, not
no row of this group), as a CTE of distinct keys beside the watermarks'; the rows of the answer are then written again
with the values of the others left out, before any formula reads them."""
from __future__ import annotations

from collections.abc import Sequence

from sqlglot import exp

from .. import sqltree as t
from ..dates import _start
from ..model import Fact
from ..resolve import Inst
from . import _Builder

COVERED = "gp"          # the CTE of the answer's rows with the values in the gaps left out


def _keys(b: _Builder, i: Inst) -> list[int]:
    """The keys of the answer's row that say its days: the calendar's and the clock's (an hour's day), and those of the days before a shift."""
    return [j for j in b.kept(i) if b.by[j].kind in ("date", "clock", "own")]


def _judged(b: _Builder, i: Inst) -> bool:
    """Whether the instance counts rows on the days of its row: not a life window or a step of life (its row names
    cohorts), nor a window over dates (its days are others)."""
    return all(f.gaps == "empty" for f in b.facts_of(i)) and not i.life and not i.over_dates and not b.life_keys(i)


def _text(keys: Sequence[exp.Expr]) -> exp.Expr:
    """Several keys as one value to look up: not every database has a row value in IN."""
    if len(keys) == 1:
        return keys[0]
    return t.concat(*(x for n, k in enumerate(keys) for x in ([t.lit("|")] if n else []) + [t.cast(k, "VARCHAR")]))


def _covered(b: _Builder, i: Inst, f: Fact, keys: list[int]) -> str:
    """The CTE of the keys of the periods in which the fact has a row the instance could count: on a day of `period` (of its
    own cut), up to the last day known; moved as the instance's rows are."""
    d, cal, shift = b.d, b.m.calendar, i.shift
    own = t.column("__date", "o")

    def day() -> exp.Expr:
        return t.fresh(own) if shift is None else d.shift_t(own.copy(), -shift.n, shift.unit)

    def unit() -> exp.Expr:             # whole periods are read by the unit a row moved to
        return d.trunc_t(shift.unit, day()) if shift is not None and shift.whole else day()
    conds: list[exp.Expr] = []
    if span := b.span(i):
        first = _start(shift.unit, span[0], cal) if shift is not None and shift.whole else span[0]
        conds.append(t.between(unit(), d.date_t(first), d.date_t(span[1])))
    if i.cut:
        conds += [t.compare(day(), ">=", d.date_t(i.cut.first))] if i.cut.first else []
        conds += [t.compare(day(), "<=", d.date_t(i.cut.last))] if i.cut.last else []
    if not f.ahead:
        conds += [t.compare(own.copy(), "<=", b.known_t(f)), *([t.compare(unit(), "<=", b.known_t(f))] if shift else [])]

    def key(j: int) -> exp.Expr:
        k = b.by[j]
        return day() if k.kind == "clock" else d.trunc_t(k.grain, t.fresh(own) if k.kind == "own" else day())
    rows = t.select([t.aliased(d.as_date_t(t.piece(f.start(f.table))), "__date")], b.rel_t(f.table, f.table), where=t.not_(t.is_null(t.piece(f.start(f.table)))))
    if keys:
        columns: list[exp.Expr] = [t.aliased(_text([key(j) for j in keys]), "__k")]
    else:
        columns = [t.aliased(t.agg("count"), "__k")]
    body = t.select(columns, t.subquery(rows, "o"), where=t.and_(*conds) if conds else None, distinct=bool(keys))
    names = [n for n in b.marks if n.startswith(f"on_{f.name}_")]
    if (same := next((n for n in names if b.marks[n].this == body), None)) is not None:
        return same
    name = f"on_{f.name}_{len(names)}"
    b.marks[name] = t.cte(name, body, materialized=d.once_t)
    return name


def _there(b: _Builder, i: Inst) -> exp.Expr:
    """Whether a fact of the instance has a row in the periods of the answer's row (a row without a date: it is one)."""
    keys = _keys(b, i)
    found: list[exp.Expr] = []
    for f in b.facts_of(i):
        name = _covered(b, i, f, keys)
        if keys:
            row = _text([b.key_day_t(j, t.col(f"k{j}", quoted=False)) for j in keys])
            found.append(t.in_query(row, t.select([t.column("__k")], t.table(name))))
        else:
            found.append(t.compare(t.scalar(t.select([t.column("__k")], t.table(name))), ">", t.lit(0)))
    return t.or_(*(t.is_null(t.col(f"k{j}", quoted=False)) for j in keys), *found)


def covered_rows(b: _Builder, final: str, carry: Sequence[str], columns: dict[Inst, str]) -> exp.CTE | None:
    """The rows of `final` with each instance of facts with `gaps: empty` empty where they have no row; None when there is
    none. `carry`: the columns kept as they are, `columns`: each instance's."""
    judged = [i for i in columns if _judged(b, i)]
    if not judged:
        return None
    values = [t.alias(t.case([(_there(b, i), t.col(a))]) if i in judged else t.col(a), a) for i, a in columns.items()]
    return t.cte(COVERED, t.select([*(t.aliased(t.column(c), c) for c in carry), *values], t.table(final)))
