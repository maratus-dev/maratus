"""The rows beside a row of a fact, in the order of its key's rows: the values of the row before and after (`previous`,
`next`), the columns they go along (`previous_per`), the row's number among the rows of a key (`row_number`), each maybe among the
rows a condition keeps (`where`, fits.py), and the order of the rows of one moment (`ties`); measures read them as columns, dimensions as values of the fact's rows. The rules are in
SEMANTICS.md, section 1, the design in docs/design/order-of-events.md; the order itself is written in row_order.py."""
from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any, Literal

from sqlglot import exp

from .. import sqltree as sq
from ..formula import FormulaError, columns_in, dimensions_of, qualify
from .counters import grown
from .facts import written_at
from .fits import fit_t
from .keys import MODEL_KEYS, _ident, _key_column, _mapping
from .objects import Dimension, Fact, ModelError
from .tables import _own_table

ORDER = re.compile(r"(?is)\s*(.+?)(?:\s+(asc|desc))?\s*")


def ties_of(value: Any, table: str, rows: str, what: str) -> tuple[tuple[str, bool], ...]:
    """`ties`: SQL on a row of `rows` (a fact), or a list of them, each maybe followed by `desc`: the order of the rows of one
    moment (`event_id`: by the number; `[version, amount desc]`), an empty value after the others either way."""
    items = [] if value is None else [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(x, str) and x.strip() for x in items):
        raise ModelError(f"{what}: ties is SQL on a row of {rows} (or a list of them), each maybe followed by desc: event_id, or [amount desc, id]")
    out = []
    for x in items:
        m = ORDER.fullmatch(x)
        assert m is not None
        if read := dimensions_of(m[1]):
            raise ModelError(f"{what}: ties reads {{{read[0]}}}: it reads columns of {table} only")
        try:
            qualify(m[1], table)
        except FormulaError as e:
            raise ModelError(f"{what}: ties: {e}") from e
        _own_table(m[1], table, f"{what}: ties", "order by a column of the fact's own table")
        out.append((m[1], (m[2] or "").lower() == "desc"))
    return tuple(out)


def previous_of(name: str, v: dict[str, Any], table: str, key: Literal["previous", "next"] = "previous") -> tuple[tuple[str, str], ...]:
    """`previous: {previous_mrr: mrr}`: names for values of the entity's previous row of the fact, read by its measures
    as columns (SQL's LAG over the entity's rows, DAX's OFFSET(-1) in a calculated column); `next:
    {next_order_date: order_date}` the same of its next row (SQL's LEAD, OFFSET(1))."""
    what = f"fact {name}: {key}"
    spec = v.get(key)
    if spec is None:
        return ()
    if key == "next" and isinstance(spec, str):
        raise ModelError(f"fact {name}: `next` is now `until_next` where a row holds until the next row of a key (until_next: {spec}); `next` names values "
                         "of the entity's next row (next: {next_plan: plan})")
    if v.get("entity") is None and v.get("previous_per") is None:
        raise ModelError(f"{what}: the {key} row is the entity's, and the fact has no `entity`; previous_per names the column whose rows "
                         f"it goes along (previous_per: product_id: the product's {key} row)")
    out = []
    for n, given in _mapping(spec, what).items():
        _ident(n, what)
        expr = _neighbour(given, f"{what}.{n}").get("expr") if isinstance(given, dict) else given
        if not isinstance(expr, str) or not expr.strip():
            raise ModelError(f"{what}.{n}: expected a column of {table} (or SQL over its columns) to read in the {key} row")
        try:
            qualify(expr, table)
        except FormulaError as e:
            raise ModelError(f"{what}.{n}: {e}") from e
        _own_table(expr, table, f"{what}.{n}", "put the column on the fact's table upstream")
        if n in columns_in(expr):
            raise ModelError(f"{what}.{n}: the name is a column it reads; give the {key} value a name of its own ({key}_{n})")
        if key == "next" and n in dict(previous_of(name, v, table)):
            raise ModelError(f"{what}.{n}: the name is a value of the previous row too (previous.{n}); give each a name of its own")
        out.append((n, expr.strip()))
    return tuple(out)


def _neighbour(given: dict[str, Any], what: str) -> dict[str, Any]:
    out = _mapping(given, what, MODEL_KEYS["fact neighbour"])
    if not isinstance(out.get("skip_empty", False), bool):
        raise ModelError(f"{what}: skip_empty is true (the nearest row that has a value: the last known weight) or false (the row beside, "
                         f"whatever it holds), got {out['skip_empty']!r}")
    return out


def skips_empty_of(name: str, v: dict[str, Any]) -> frozenset[str]:
    """The names of `previous` and `next` written `{expr: weight, skip_empty: true}`: read on the nearest row before (after)
    whose value is not empty (SQL's LAG ... IGNORE NULLS, DAX's LASTNONBLANKVALUE before the row)."""
    return frozenset(n for k in ("previous", "next") for n, given in _mapping(v.get(k), f"fact {name}: {k}").items()
                     if isinstance(given, dict) and _neighbour(given, f"fact {name}: {k}.{n}").get("skip_empty"))


def previous_per_of(name: str, v: dict[str, Any]) -> tuple[str, ...]:
    """`previous_per: product_id`: the column, or the columns, whose rows `previous` and `next` go along instead of the entity
    (SQL's LAG ... OVER (PARTITION BY product_id), DAX's OFFSET with PARTITIONBY). With the date among them (`[tail_number,
    flight_date]`) the row beside is one of the same day."""
    per = v.get("previous_per")
    if per is None:
        return ()
    if all(v.get(k) is None for k in ("previous", "next", "counters")):
        raise ModelError(f"fact {name}: previous_per names the column whose rows `previous`, `next` and `counters` go along; the fact has none of them")
    columns = per if isinstance(per, list) else [per]
    if not columns or len(set(map(str, columns))) != len(columns):
        raise ModelError(f"fact {name}: previous_per: a column (product_id), or a list of distinct columns ([tail_number, flight_date]), got {per!r}")
    return tuple(_key_column(c, f"fact {name}: previous_per") for c in columns)


def row_number_of(name: str, v: dict[str, Any]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """`row_number: {nth_exposure: [user_id, campaign]}`: a row's number, from 1, among the fact's rows with the same values of
    the columns, in the order of `previous` (SQL's ROW_NUMBER, DAX's with PARTITIONBY); `{per: user_id, where: "status = 'paid'"}`:
    among those that fit (fits.py)."""
    what = f"fact {name}: row_number"
    out = []
    for n, given in _mapping(v.get("row_number"), what).items():
        _ident(n, what)
        if isinstance(given, dict):
            if "per" not in (given := _mapping(given, f"{what}.{n}", MODEL_KEYS["fact row number"])) or "where" not in given:
                raise ModelError(f"{what}.{n}: `per` names the columns whose rows are numbered and `where` which of them ({{per: user_id, where: \"status = 'paid'\"}}); "
                                 "without a condition the columns alone (user_id)")
            given = given["per"]
        columns = given if isinstance(given, list) else [given]
        if not columns or len(set(map(str, columns))) != len(columns):
            raise ModelError(f"{what}.{n}: the column whose rows are numbered (user_id: the user's first, second ... row), or a list of distinct "
                             f"columns ([user_id, campaign]), got {given!r}")
        if next((True for k in ("previous", "next") if n in _mapping(v.get(k), what)), False):
            raise ModelError(f"{what}.{n}: the name is a value of the previous or the next row too; give each a name of its own")
        out.append((n, tuple(_key_column(c, f"{what}.{n}") for c in columns)))
        if n in out[-1][1]:
            raise ModelError(f"{what}.{n}: the name is a column it reads; give the number a name of its own")
    return tuple(out)


def on_its_rows(dim: Dimension, facts: Mapping[str, Fact]) -> Dimension:
    """A dimension of a table whose `expr` reads a value its rows have beside the table's columns only as rows of a fact (the
    previous row's group, the row's number): a dimension of that fact, or of each on the table that has them."""
    named = {n: f.name for f in facts.values() if f.of is None and f.table == dim.table for n in f.row_values}
    if not (read := [c for c in columns_in(dim.expr) if c in named]):
        return dim
    owners = [f.name for f in facts.values() if f.of is None and f.table == dim.table and set(read) <= set(f.row_values)]
    if not owners:
        raise ModelError(f"dimension {dim.name}: reads {read[0]} of the fact {named[read[0]]} and {next(c for c in read if named[c] != named[read[0]])} "
                         "of another one: a row is one fact's; name both on one fact")
    return replace(dim, table="", expr="", of_facts=tuple((f, dim.expr) for f in owners))


ROW = "__p"        # the alias of a fact's rows in with_previous


PLACE = "__place"   # a row's place among those of its key, given once where several windows follow one order
SEEN, HELD = "__seen_", "__held_"       # of a value read past some rows: how many a key's rows have had so far, and the last of them


def _sought(f: Fact, name: str) -> bool:
    """Whether a value of `previous` or `next` is read past the rows beside that do not fit, or are empty."""
    return name in f.skips_empty or name in dict(f.fits)


def _filled(f: Fact, rows: exp.Expr, order: Sequence[exp.Ordered]) -> exp.Expr:
    """The rows with, per name sought past some rows, the value of the last row that counts (it fits, and is not empty with
    `skip_empty`) up to each row of its key (from it on, for `next`), itself included. A row belongs to the run its count of such
    rows so far names, and a run has one: its first. The count is made once for the values read among the same rows. Two windows
    that every database has, where IGNORE NULLS is written in three ways and by some not at all."""
    held = [(n, e, frame) for refs, frame in ((f.previous, sq.RUNNING), (f.next, sq.REST)) for n, e in refs if _sought(f, n)]

    def key() -> list[exp.Expr]:
        return [sq.column(k, ROW) for k in f.sequence]

    def value(n: str, e: str) -> exp.Expr:
        fits = fit_t(f, n, ROW)
        return sq.piece(qualify(e, ROW)) if fits is None else sq.case([(sq.compare(fits, "=", sq.lit(1)), sq.paren(qualify(e, ROW)))])

    def counted(n: str, e: str) -> exp.Expr:
        fits = fit_t(f, n, ROW)
        return value(n, e) if fits is None or n in f.skips_empty else sq.case([(sq.compare(fits, "=", sq.lit(1)), sq.lit(1))])
    seen: dict[tuple[str | None, str | None, bool], tuple[str, exp.Expr]] = {}         # (the condition, the value not to be empty, the side) -> (the column, the count)
    run: dict[str, str] = {}
    wheres, after = dict(f.fits), dict(f.next)
    for n, e, frame in held:
        column, _ = seen.setdefault((wheres.get(n), e if n in f.skips_empty else None, n in after),
                                    (f"{SEEN}{n}", sq.framed(sq.agg("count", counted(n, e)), key(), [sq.ordered(sq.column(PLACE, ROW))], frame)))
        run[n] = column
    # rows at one moment that nothing orders: each window would choose an order of its own, and a row could then read itself as the row before it
    rows = sq.subquery(sq.select([sq.star(ROW), sq.aliased(sq.window(sq.func("row_number"), key(), [o.copy() for o in order]), PLACE)], rows), ROW)
    counts = sq.select([sq.star(ROW), *(sq.aliased(x, c) for c, x in seen.values())], rows)
    return sq.subquery(sq.select([sq.star(ROW), *(sq.aliased(sq.window(sq.agg("max", value(n, e)), [*key(), sq.column(run[n], ROW)]), f"{HELD}{n}")
                                                  for n, e, _ in held)], sq.subquery(counts, ROW)), ROW)


def _in_one_sort(f: Fact, rows: exp.Expr, order: Sequence[exp.Ordered]) -> exp.Select:
    """with_previous of a fact with a value sought past some rows, for DuckDB, whose windows of one order share one sort: the last row before (the first
    after) that counts, its values together in one struct, and a number as the count of the rows that fit so far. The other databases sort for each of four
    windows (`_filled`); DuckDB took 8.2 s so for the leg before each of two million flights, 2 threads."""
    wheres, after = dict(f.fits), dict(f.next)

    def known(*columns: str) -> exp.Expr:
        return sq.and_(*(sq.not_(sq.is_null(sq.column(c, ROW))) for c in columns))

    def fitting(n: str) -> list[exp.Expr]:
        fits = fit_t(f, n, ROW)
        return [] if fits is None else [sq.compare(fits, "=", sq.lit(1))]

    def over(x: exp.Expr, columns: Sequence[str], frame: sq.Span) -> exp.Window:
        return sq.framed(x, [sq.column(c, ROW) for c in columns], [o.copy() for o in order], frame)
    groups: dict[tuple[str | None, str | None, bool, str | None], list[tuple[str, str]]] = {}       # (the condition, the value not to be empty, the side, one read as it is) -> the values of one row
    for n, e in f.neighbours:
        alone = None if _sought(f, n) else ""
        groups.setdefault((wheres.get(n), e if n in f.skips_empty else None, n in after, alone), []).append((n, e))
    held: list[exp.Alias] = []
    values: dict[str, exp.Expr] = {}
    for k, ((_, filled, later, alone), read) in enumerate(groups.items()):
        conds = [*fitting(read[0][0]), *([sq.not_(sq.is_null(sq.paren(qualify(filled, ROW))))] if filled is not None else [])]
        row: exp.Expr = sq.func("struct_pack", *(exp.PropertyEQ(this=sq.name(f"v{j}", False), expression=sq.paren(qualify(e, ROW))) for j, (_, e) in enumerate(read)))
        row = sq.case([(sq.and_(*conds), row)]) if conds else row
        nearest = (exp.FirstValue if later else exp.LastValue)(this=row)
        frame: sq.Span = (1, "FOLLOWING", 1 if alone is not None else "UNBOUNDED", "FOLLOWING") if later else (1 if alone is not None else "UNBOUNDED", "PRECEDING", 1, "PRECEDING")
        held.append(sq.aliased(over(nearest if alone is not None else exp.IgnoreNulls(this=nearest), f.sequence, frame), f"{HELD}{k}"))
        for j, (n, _) in enumerate(read):
            values[n] = sq.case([(known(*f.sequence), sq.func("struct_extract", sq.column(f"{HELD}{k}", ROW), sq.lit(f"v{j}")))])
    for n, columns in f.row_number:
        dated = sq.not_(sq.is_null(written_at(ROW, f.order_by[0] if f.order_by else f.date)))
        counts = sq.and_(known(*columns), dated, *fitting(n))
        held.append(sq.aliased(sq.case([(counts, over(sq.agg("count", sq.case([(counts.copy(), sq.lit(1))])), columns, sq.RUNNING))]), n))
    inner = sq.subquery(sq.select([sq.star(ROW), *held], rows), ROW)
    return sq.select([sq.star(ROW), *(sq.aliased(x, n) for n, x in values.items())], inner)


def reads_number(f: Fact) -> bool:
    """Whether a value of the previous or the next row is made of that row's number (`{expr: nth}`)."""
    return not {n for n, _ in f.row_number}.isdisjoint(c for _, e in f.neighbours for c in columns_in(e))


def reading(f: Fact, names: Collection[str]) -> Fact:
    """The fact with those of its `row_values` a query reads: each is a window over the fact's rows, made for nobody else. A number a
    value beside is made of is read with it."""
    if any(c.since in names for c in f.counters):
        names = {*names, *(c.name for c in f.counters if c.since in names)}
        f = replace(f, counters=tuple(replace(c, dated=c.since in names) for c in f.counters))
    if set(f.row_values) <= set(names):
        return f
    previous, after = (tuple((n, e) for n, e in refs if n in names) for refs in (f.previous, f.next))
    within = {*names, *(c for _, e in (*previous, *after) for c in columns_in(e))}
    kept = replace(f, previous=previous, next=after, pairs=tuple(p for p in f.pairs if p.name in names), row_number=tuple((n, c) for n, c in f.row_number if n in within),
                   counters=tuple(c for c in f.counters if c.name in names or c.fell in names))
    return replace(kept, fits=tuple((n, w) for n, w in f.fits if n in kept.row_values))


def with_previous(f: Fact, rows: exp.Expr, order: Sequence[exp.Ordered], one_sort: bool = False) -> exp.Select:
    """The fact's rows (`rows`: its table as FROM reads it, aliased ROW, with the marks of `fits`) with their `row_values`. A `previous`
    value is the one in the row before among the same entity's rows (of the same values of `previous_per`), in `order`
    (row_order.neighbours_t); empty for an entity's first row and for a row without an entity; its `next` values the same of the row
    after, empty for its last row. One row exactly: the maximum over a frame of the one row before (after), which is empty (NULL on
    every database) where there is none; one with a `where` or of `skips_empty` of the nearest row before (after) that counts: `_filled` has
    carried the last value along, so the row beside holds it. A `row_number` counts the rows of the same values (that fit) in that order,
    those without a date after the others, so that they shift no number; a row that does not fit, without a date or one of the values has
    none. The rows are numbered in a query of their own when a value beside reads a number: no database takes a window over a window. `one_sort`:
    the database sorts once for the windows of one order (_in_one_sort)."""
    sought = any(_sought(f, n) for n, _ in f.neighbours)
    if one_sort and sought and not f.counters and not reads_number(f):
        return _in_one_sort(f, rows, order)

    def known(*columns: str) -> exp.Expr:
        return sq.and_(*(sq.not_(sq.is_null(sq.column(c, ROW))) for c in columns))

    def beside(n: str, e: str, side: sq.Side) -> exp.Expr:
        keys = f.sequence
        x = sq.column(f"{HELD}{n}", ROW) if _sought(f, n) else qualify(e, ROW)
        placed = [sq.ordered(sq.column(PLACE, ROW))] if sought else [o.copy() for o in order]
        return sq.case([(known(*keys), sq.framed(sq.agg("max", x), [sq.column(k, ROW) for k in keys], placed, (1, side, 1, side)))])

    def number(n: str, columns: tuple[str, ...]) -> exp.Expr:
        def undated() -> exp.Expr:
            return sq.is_null(written_at(ROW, f.order_by[0] if f.order_by else f.date))
        dated = sq.ordered(sq.case([(undated(), sq.lit(1))], sq.lit(0)))
        fits = fit_t(f, n, ROW)
        among = [] if fits is None else [fits]          # those that fit are numbered apart from the others, which get no number
        return sq.case([(sq.and_(known(*columns), sq.not_(undated()), *(sq.compare(x.copy(), "=", sq.lit(1)) for x in among)),
                         sq.window(sq.func("row_number"), [*(sq.column(c, ROW) for c in columns), *among], [dated, *(o.copy() for o in order)]))])
    numbers = [sq.aliased(number(n, columns), n) for n, columns in f.row_number]
    if reads_number(f):
        rows, numbers = sq.subquery(sq.select([sq.star(ROW), *numbers], rows), ROW), []
    out = sq.select([sq.star(ROW), *(sq.aliased(beside(n, e, "PRECEDING"), n) for n, e in f.previous),
                     *(sq.aliased(beside(n, e, "FOLLOWING"), n) for n, e in f.next), *numbers],
                    _filled(f, rows, order) if sought else rows)
    return grown(f, out, ROW, order)
