"""The order of a fact's rows, one rule for whatever reads it (SEMANTICS section 1): by the row's date, then by its `time`, a row
whose `time` is empty before every other of its day. Emptiness is a key of its own: no database's place for NULLs decides,
and the time may be any column that orders (a number of the order too), so it is not read as a clock here. Rows of one day
with one time, or with none, are at one moment: the fact's `ties` order them, an empty value after the others, and what is
left is for the rule of a tie of the reader. Read by the previous and the next row of an entity,
the next row of a key that ends an interval, and the first and the last value."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

from sqlglot import exp

from . import sqltree as t
from .formula import qualify
from .model import Fact, Hop, Model, with_previous
from .model.fits import Link, marked_t
from .model.neighbours import ROW
from .model.pairs import paired_t
from .one_row import by_key
from .sqltree import Piece


def _keys(date: str, times: Sequence[str]) -> list[exp.Expr]:
    known = [(t.case([(t.is_null(t.piece(x)), t.lit(0))], t.lit(1)), t.piece(x)) for x in times]
    return [t.piece(date), *(k for pair in known for k in pair)]


def stands_t(f: Fact, alias: str) -> list[exp.Expr]:
    """The keys of the order on the row `alias`: its date and, when the fact names a `time` beside it, whether it has one (0, 1) and
    the time; instants in their own order, not in that of the clocks, which show an hour twice."""
    return _keys(f.ordered(alias, f.date) if f.date else f.start(alias), [f.ordered(alias, f.time)] if f.time and f.time != f.date else [])


def ties_t(f: Fact, alias: str, last: bool = False) -> list[exp.Ordered]:
    """The keys that order the rows of one moment, the fact's `ties`: whether the value is empty (after the others, whatever
    the direction), then the value; `last`: the same order from its end."""
    out: list[exp.Ordered] = []
    for text, desc in f.ties:
        x = qualify(text, alias)
        out += [t.ordered(t.case([(t.is_null(t.paren(x)), t.lit(1))], t.lit(0)), last or None), t.ordered(t.paren(x), (desc != last) or None)]
    return out


def order_t(f: Fact, alias: str) -> list[exp.Ordered]:
    return [*(t.ordered(x) for x in stands_t(f, alias)), *ties_t(f, alias)]


def after_t(f: Fact, alias: str, x: Piece) -> exp.Expr:
    """SQL over `x` on the next row of the same `until_next` key: none after a row without a value of it, which is of no key, as an empty key equals
    nothing (the derived rows of a fact of changes all have one)."""
    key = t.column(str(f.end), alias)
    following = t.window(t.func("lead", x), [key], order_t(f, alias))
    return following if f.changes is not None or f.end in f.not_null else t.case([(t.not_(t.is_null(key.copy())), following)])


def neighbours_t(f: Fact, alias: str, last: bool = False) -> list[exp.Ordered]:
    """The order of `previous` and `next`: of the fact's own date and time, whatever date a measure follows
    (Fact.order_by), columns that hold instants in the order of the instants, then its `ties`; `last`: the same order from its end."""
    date, *times = dict.fromkeys(f.order_by or (str(f.date), *([f.time] if f.time else [])))
    return [*(t.ordered(x, last or None) for x in _keys(f.ordered(alias, date), [f.ordered(alias, x) for x in times])), *ties_t(f, alias, last)]


def valued_t(m: Model, f: Fact, rows: Callable[[str], exp.Expr], alias: str, link: Link, these: Callable[[str], exp.Expr] | None = None,
             others: Callable[[str], exp.Expr] | None = None, same: Callable[[exp.Expr, exp.Expr], exp.Expr] = t.not_distinct, one_sort: bool = False) -> exp.Expr:
    """The fact's rows as FROM reads them under `alias`, with the values each has of the rows around it (Fact.row_values):
    `rows(alias)` for a fact without any. `link`: the joins of the tables a `where` of such a value reads a dimension of. For the
    pairs of its rows (model/pairs.py): `these`, the rows whose pairs are asked for, `others`, those they make pairs with (each `rows` without it), `same`: equal or both empty.
    `one_sort`: as with_previous."""
    if not f.row_values:
        return rows(alias)
    out = rows(alias)
    if f.along or f.row_number:
        own = t.subquery(marked_t(m, f, rows(f.table), link), ROW) if f.fits else rows(ROW)
        out = t.subquery(with_previous(f, own, neighbours_t(f, ROW), one_sort), alias)
    if not f.pairs:
        return out
    date = f.order_by[0] if f.order_by else f.date
    return paired_t(out, alias, f.pairs, these or rows, others or rows, partial(neighbours_t, f), lambda x: t.piece(f.ordered(x, date)), same)


def linked(m: Model, rel: Callable[[str], str]) -> Link:
    """The LEFT JOINs of tables read as `rel` names them, each by its key to the column of the table before it, one row per key where the key
    is known to repeat (outside a builder, whose joined_t it is)."""
    def join(h: Hop) -> exp.Join:
        return t.join(t.relation(f"{by_key(m, h.to, rel(h.to))} AS {h.to}"), t.compare(t.column(h.key, h.to), "=", t.column(h.column, h.frm)), "LEFT")
    return lambda hops: [join(h) for h in hops]
