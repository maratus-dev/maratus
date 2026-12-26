"""For sums, the rows two requests count on one side only, each with the differences of the difference that leave it out of
the other side (docs/design/difference.md, "Rows on one side only").

The rows behind a cell (drill.py) of the start, of the end and of the steps that move one difference alone are stacked in
one statement. Without a key of the fact's rows, a row is its entity, date, columns and value, counted per step: it is
on one side only where the start's count and the end's differ, and the differences that leave it out of the other side
are those whose step alone has fewer copies of it. With the key of the fact's table (`tables: {orders: {key:
order_id}}`), a row is its key: on one side only where one side has it, `changed` where both do with other values; the
differences named are those whose step alone drops it, or changes its value.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .dialect import DialectLike
from .dialect import dialect as get_dialect
from .difference import PART, STEP, VALUE, computed, prepare
from .difference_pair import Difference
from .drill import MAX_ROWS, Drilled, drill
from .errors import Conflict, QueryError, dated
from .model import Dimension, Model
from .model.private import is_private
from .notes import Note
from .request import SUBTOTAL, TOTAL

SIDE, LEFT_OUT = "side", "left_out_by"
START, END, CHANGED = "start", "end", "changed"
VALUE_START, VALUE_END = "value_start", "value_end"
TOGETHER = "two or more differences together"


@dataclass(frozen=True, slots=True)
class Sides:
    """The statement of the rows on one side only, and how its rows become the answer: for each difference the part
    of the statement of the start with it alone and of the end without it."""
    sql: str
    columns: tuple[str, ...]
    keys: tuple[str, ...]
    differences: tuple[Difference, ...]
    start: int                                # the part of the statement of the start's rows
    end: int
    alone: tuple[tuple[int, int], ...]        # difference -> (the start with it alone, the end without it)
    parts: int                                # how many parts (distinct statements) the stack holds
    width: int                                # the columns of a row: the entity, the date, the columns
    limit: int
    notes: tuple[Note, ...]
    key: str | None = None                    # the key of the fact's rows; None: a row is its values
    at: int = 0                               # the key's place among the columns of a row


@dated
def compile_difference_rows(model: Model, start: Any, end: Any = None, cell: Any = None, columns: Sequence[str] = (), limit: int = 100,
                        tables: dict[str, str] | None = None, dialect: DialectLike = None) -> Sides:
    """One statement: the rows the start counts in the cell and the end does not, and those the end counts and the start
    does not, with how many copies each step has of each (docs/design/difference.md)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= MAX_ROWS:
        raise QueryError(f"difference_rows: limit is a whole number from 1 to {MAX_ROWS}")
    plan, notes, references = prepare(model, start, end)
    if plan.intervals is not None:
        raise Conflict("difference_rows: the rows on one side take no intervals: they are rows, not numbers with noise; the difference's "
                       "parts and whole difference have intervals (`difference` with `intervals`)")
    picked = _cell(plan.base.get("by") or [], cell)
    d = get_dialect(dialect)
    each = d.inside()

    def ons(k: int) -> list[int]:
        full = (1 << k) - 1
        return [0, full, *(1 << i for i in range(k)), *(full ^ 1 << i for i in range(k))]

    def rows(q: Any) -> Drilled:
        return drill(model, q, picked, None, tuple(columns), None, tables, each)
    plan, steps = computed(model, plan, notes, ons, rows)
    drilled = [x for _, x in steps]
    _sums(drilled, references)
    key = row_key(model, drilled[0].fact)
    if key is not None:                       # the rows again, with the key of each as a column
        keyed, name = _keyed(model, drilled[0].fact, key)

        def keyed_rows(q: Any) -> Drilled:
            return drill(keyed, q, picked, None, (name, *columns), None, tables, each)
        plan, steps = computed(keyed, plan, [], ons, keyed_rows)
        drilled = [x for _, x in steps]
    first = drilled[0]
    names = (*([first.entity] if first.entity else []), first.date, *first.columns)
    if clash := [n for n in names if n in (SIDE, VALUE, LEFT_OUT)]:
        raise Conflict(f"difference_rows: the column {clash[0]!r} of the answer is a column of the rows too; leave it out of `columns`")
    distinct: dict[str, Drilled] = {}
    for x in drilled:
        distinct.setdefault(x.compiled.sql, x)
    number = {sql: n for n, sql in enumerate(distinct)}
    at = [number[x.compiled.sql] for x in drilled]
    k = len(plan.differences)
    parts = [_part_t(n, x) for n, x in enumerate(distinct.values())]
    date = int(bool(first.entity))
    seen: list[Note] = []
    for x in drilled:
        seen += [n for n in x.compiled.notes if isinstance(n, Note) and n not in seen]
    alone = tuple((at[2 + i], at[2 + k + i]) for i in range(k))
    if key is None:
        tree = _statement_t(parts, len(names), date, len(distinct), at[0], at[1], limit)
        return Sides(d.around(tree), (SIDE, *names, VALUE, LEFT_OUT), (SIDE, *names),
                     plan.differences, at[0], at[1], alone, len(distinct), len(names), limit, (*seen, *notes))
    place = date + 1                          # the key: after the entity and the date
    tree = _keyed_statement_t(parts, len(names), date, place, len(distinct), at[0], at[1], limit)
    shown = (names[place], *names[:place], *names[place + 1:])
    return Sides(d.around(tree), (SIDE, *shown, VALUE_START, VALUE_END, LEFT_OUT),
                 (SIDE, names[place]), plan.differences, at[0], at[1], alone, len(distinct), len(names), limit, (*seen, *notes), key, place)


def side_rows(s: Sides, rows: Sequence[Sequence[Any]]) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...], tuple[Note, ...]]:
    """The answer from the rows of the statement: each tuple's key, value, count per part, then the totals of both sides."""
    if s.key is not None:
        return _keyed_rows(s, rows)
    out: list[tuple[Any, ...]] = []
    totals: tuple[Any, ...] = (0, 0.0, 0, 0.0)
    for r in rows:
        key, value, counts = tuple(r[:s.width]), r[s.width], [int(c) for c in r[s.width + 1:s.width + 1 + s.parts]]
        totals = tuple(r[s.width + 1 + s.parts:])
        here, there = counts[s.start], counts[s.end]
        side, many = (START, here - there) if here > there else (END, there - here)
        why = [d.label for d, (alone, without) in zip(s.differences, s.alone)
               if (counts[alone] < here if side == START else counts[without] < there)]
        out += [(side, *key, value, "; ".join(why) or TOGETHER)] * many
    n_start, v_start, n_end, v_end = (int(totals[0] or 0), float(totals[1] or 0), int(totals[2] or 0), float(totals[3] or 0))
    notes = list(s.notes)
    notes.append(Note("DIFFERENCE_ROWS", f"difference_rows: {n_start:,} rows counted by the start only, adding up to {v_start:,.2f}; {n_end:,} by the end "
                                     f"only, adding up to {v_end:,.2f}; the end's less the start's, {v_end - v_start:,.2f}, is the cell's end less "
                                     f"its start; each row with the differences that, alone, leave it out of the other side. A row is told apart by "
                                     f"its values (its fact's table has no `key`): two equal rows are two rows, and a row whose value changed is on "
                                     f"both sides; a key of the table (`tables: {{orders: {{key: order_id}}}}`) makes it one row with two values"))
    if len(out) > s.limit:
        notes.append(Note("ROWS_CUT", f"only the first {s.limit} rows on one side: give `limit` (up to {MAX_ROWS:,}), or a cell of a finer breakdown"))
    return s.columns, tuple(out[:s.limit]), tuple(notes)


def _keyed_rows(s: Sides, rows: Sequence[Sequence[Any]]) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...], tuple[Note, ...]]:
    """The answer with a key: a row per key on one side only or changed, with its value at the start and at the end."""
    out: list[tuple[Any, ...]] = []
    totals: tuple[Any, ...] = (0,) * 6
    w, n = s.width, s.parts
    repeated = 0
    for r in rows:
        keys, counts, values = tuple(r[:w]), [int(c) for c in r[w:w + n]], [None if v is None else float(v) for v in r[w + n:w + 2 * n]]
        side = (START, END, CHANGED)[int(r[w + 2 * n])]
        totals = tuple(r[w + 2 * n + 1:])
        a, b = values[s.start], values[s.end]
        repeated += counts[s.start] > 1 or counts[s.end] > 1
        why = [d.label for d, (alone, without) in zip(s.differences, s.alone)
               if (side == START and counts[alone] < counts[s.start]) or (side == END and counts[without] < counts[s.end])
               or (side == CHANGED and (_moved(values[alone], a) or _moved(values[without], b)))]
        shown = (keys[s.at], *keys[:s.at], *keys[s.at + 1:])
        out.append((side, *shown, a if side != END else None, b if side != START else None, "; ".join(why) or TOGETHER))
    n_start, v_start, n_end, v_end, n_changed, v_changed = (int(totals[0] or 0), float(totals[1] or 0), int(totals[2] or 0), float(totals[3] or 0),
                                                            int(totals[4] or 0), float(totals[5] or 0))
    notes = list(s.notes)
    notes.append(Note("DIFFERENCE_ROWS", f"difference_rows: rows told apart by the key {s.key}: {n_start:,} counted by the start only, adding up to "
                                     f"{v_start:,.2f}; {n_end:,} by the end only, adding up to {v_end:,.2f}; {n_changed:,} by both with another "
                                     f"value, which moves by {v_changed:,.2f}; the end's less the start's, {v_end - v_start + v_changed:,.2f}, is "
                                     f"the cell's end less its start; each row with the differences that, alone, leave it out of the other side "
                                     f"or change its value"))
    if repeated:
        notes.append(Note("DIFFERENCE_ROWS", f"difference_rows: the key {s.key} is on several rows of a side ({repeated:,} keys of the rows found): the "
                                         f"key is not unique in the data (the contracts check it); such a key's values are added up"))
    if len(out) > s.limit:
        notes.append(Note("ROWS_CUT", f"only the first {s.limit} rows: give `limit` (up to {MAX_ROWS:,}), or a cell of a finer breakdown"))
    return s.columns, tuple(out[:s.limit]), tuple(notes)


def _moved(x: float | None, y: float | None) -> bool:
    if x is None or y is None:
        return (x is None) != (y is None)
    return abs(x - y) > 1e-9 * max(abs(x), abs(y))


def row_key(model: Model, fact: str) -> str | None:
    """The key of a fact's rows: the key of its table (`tables: {orders: {key: order_id}}`), the entity's key on the
    entity's table; None when the model gives none."""
    table = model.facts[fact].table
    key = model.tables.get(table)
    if key is None and model.entity is not None and table == model.entity.table:
        key = model.entity.key
    return None if key is not None and is_private(model, table, key) else key


def _keyed(model: Model, fact: str, key: str) -> tuple[Model, str]:
    """The model with a dimension of the key of the fact's rows (one already there when the model has it)."""
    table = model.facts[fact].table
    for d in model.dimensions.values():
        if d.table == table and d.expr == key and d.measure is None and d.per is None and d.state is None and not d.bins and not d.of_facts:
            return model, d.name
    name = key if key not in model.dimensions and key not in (SIDE, VALUE_START, VALUE_END, LEFT_OUT) else "__row_key"
    return replace(model, dimensions={**model.dimensions, name: Dimension(name, table, key, description="the key of the fact's rows")}), name


def _cell(by: Any, cell: Any) -> dict[str, Any]:
    """The cell as `rows` takes it: the keys of `by` and the total flags; a row of the difference's answer will do."""
    if cell is None:
        return {}
    if not isinstance(cell, dict):
        raise QueryError("difference_rows: cell is a mapping of the keys of `by` to a row's values")
    keys = list(by) if isinstance(by, list) else [by]
    known = {*keys, TOTAL, *(SUBTOTAL + k for k in keys)}
    if odd := [k for k in cell if k not in known and k not in (STEP, PART, VALUE)]:
        raise QueryError(f"difference_rows: cell names {', '.join(map(repr, odd))}, not a key of `by` ({', '.join(keys) or 'none'})")
    return {k: v for k, v in cell.items() if k in known}


def _sums(drilled: list[Drilled], references: tuple[str, str]) -> None:
    """Each step's measure a sum of its rows' values, one base measure of one fact, the same on every step."""
    for x in drilled:
        if x.kind != "fact":
            kind = {"window": "a window over dates", "state": "a state", "funnel": "a funnel's step",
                    "nested": "a nested measure over a formula"}.get(x.kind, x.kind)
            raise Conflict(f"difference_rows: the rows behind a cell of {kind} are not built here; ask for `rows`")
    for x in drilled:
        if len(x.targets) != 1 or not x.additive:
            shown = ", ".join(x.values)
            raise Conflict(f"difference_rows: {references[0]} -> {references[1]}: a step reads {shown}, not a sum or a count of rows (a distinct count, an average, a ratio or a formula over several "
                           f"measures): its difference is not a sum of rows on one side. For a ratio, ask for its numerator and its denominator")
    facts = sorted({x.fact for x in drilled})
    if len(facts) > 1:
        raise Conflict(f"difference_rows: {references[0]} and {references[1]} count rows of different facts ({', '.join(facts)}): every row is on one "
                       f"side; ask for the rows of each (`rows`)")


def _part_t(n: int, x: Drilled) -> exp.Select:
    """One step's rows in the stack, as a tree: its number, the row's entity, date and columns, its value as a double."""
    names = [*([x.entity] if x.entity else []), x.date, *x.columns]
    cols: list[exp.Expr] = [
        t.alias(t.lit(n), "__s"),
        *(t.alias(t.col(c, "r"), f"__k{j}") for j, c in enumerate(names)),
        t.alias(t.cast(t.qcol(x.values[0], "r"), "DOUBLE"), "__v"),
    ]
    return t.select(cols, t.subquery(x.compiled.sql, "r"))


def _statement_t(parts: Sequence[exp.Expr], width: int, date: int, n: int, start: int, end: int, limit: int) -> exp.Select:
    """The tuples whose copies at the start and at the end differ, their copies per part, the totals of each side; by side,
    then the date (the key at `date`), the entity, the columns, the value."""
    def keys() -> list[exp.Column]:
        return [t.col(f"__k{j}") for j in range(width)]

    def counted() -> list[exp.Expr]:
        return [t.alias(t.agg("sum", t.case([(t.compare(t.col("__s"), "=", t.lit(j)), t.lit(1))], t.lit(0))), f"__n{j}") for j in range(n)]

    def difference(later: int, earlier: int) -> exp.Expr:
        return t.case([(t.compare(t.col(f"__n{later}"), ">", t.col(f"__n{earlier}")),
                        t.minus(t.col(f"__n{later}"), t.col(f"__n{earlier}")))], t.lit(0))

    def windowed(x: exp.Expr) -> exp.Expr:
        return t.window(t.agg("sum", x))

    def totals() -> list[exp.Expr]:
        return [
            t.alias(windowed(difference(start, end)), "__ts"),
            t.alias(windowed(t.times(t.paren(difference(start, end)), t.col("__v"))), "__vs"),
            t.alias(windowed(difference(end, start)), "__te"),
            t.alias(windowed(t.times(t.paren(difference(end, start)), t.col("__v"))), "__ve"),
        ]

    grouped = t.select([*keys(), t.col("__v"), *counted()], t.subquery(t.union_all(parts), "u"), group_by=[*keys(), t.col("__v")])
    first = t.case([(t.compare(t.col(f"__n{start}"), ">", t.col(f"__n{end}")), t.lit(0))], t.lit(1))
    order = [t.ordered(x, desc=None, nulls_last=True) for x in [
        first, *(t.col(f"__k{j}") for j in [date, *range(date), *range(date + 1, width)]), t.col("__v")]]
    out = [*keys(), t.col("__v"), *(t.col(f"__n{j}") for j in range(n)), *totals()]
    return t.select(out, t.subquery(grouped, "g"), where=t.compare(t.col(f"__n{start}"), "<>", t.col(f"__n{end}")), order_by=order, limit=limit + 1)


def _keyed_statement_t(parts: Sequence[exp.Expr], width: int, date: int, key: int, n: int, start: int, end: int, limit: int) -> exp.Select:
    """The keys the start and the end count differently (one has the row, or both with other values), their copies and
    values per part, the side (0 start only, 1 end only, 2 both), the totals; by side, date, entity, the columns, the key."""
    def keys() -> list[exp.Column]:
        return [t.col(f"__k{j}") for j in range(width)]

    def counted() -> list[exp.Expr]:
        return [t.alias(t.agg("sum", t.case([(t.compare(t.col("__s"), "=", t.lit(j)), t.lit(1))], t.lit(0))), f"__n{j}") for j in range(n)]

    def summed() -> list[exp.Expr]:
        return [t.alias(t.agg("sum", t.case([(t.compare(t.col("__s"), "=", t.lit(j)), t.col("__v"))])), f"__x{j}") for j in range(n)]

    grouped = t.select([*keys(), *counted(), *summed()], t.subquery(t.union_all(parts), "u"), group_by=keys())
    side = t.case([(t.compare(t.col(f"__n{end}"), "=", t.lit(0)), t.lit(0)), (t.compare(t.col(f"__n{start}"), "=", t.lit(0)), t.lit(1))], t.lit(2))
    sided = t.select(
        [t.star("g"), t.alias(side, "__side")],
        t.subquery(grouped, "g"),
        where=t.or_(t.compare(t.col(f"__n{start}"), "<>", t.col(f"__n{end}")), t.compare(t.col(f"__x{start}"), "<>", t.col(f"__x{end}"))),
    )

    def totals() -> list[exp.Expr]:
        def sum_over(condition: exp.Expr, value: exp.Expr) -> exp.Expr:
            return t.window(t.agg("sum", t.case([(condition, value)], t.lit(0))))

        def when_side(code: int) -> exp.Expr:
            return t.compare(t.col("__side"), "=", t.lit(code))

        moved = t.minus(t.func("coalesce", t.col(f"__x{end}"), t.lit(0)), t.func("coalesce", t.col(f"__x{start}"), t.lit(0)))
        return [
            t.alias(sum_over(when_side(0), t.lit(1)), "__ts"),
            t.alias(sum_over(when_side(0), t.col(f"__x{start}")), "__vs"),
            t.alias(sum_over(when_side(1), t.lit(1)), "__te"),
            t.alias(sum_over(when_side(1), t.col(f"__x{end}")), "__ve"),
            t.alias(sum_over(when_side(2), t.lit(1)), "__tc"),
            t.alias(sum_over(when_side(2), moved), "__vc"),
        ]

    order = [t.ordered(t.col(name), desc=None, nulls_last=True) for name in [
        "__side", f"__k{date}", *(f"__k{j}" for j in range(date)), *(f"__k{j}" for j in range(date + 1, width) if j != key), f"__k{key}"]]
    out = [*keys(), *(t.col(f"__n{j}") for j in range(n)), *(t.col(f"__x{j}") for j in range(n)), t.col("__side"), *totals()]
    return t.select(out, t.subquery(sided, "h"), order_by=order, limit=limit + 1)
