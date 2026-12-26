"""What a row has of the rows it makes pairs with (`pairs`): an aggregate over the other rows of the fact that a condition over the two joins to
it, `this.column` the row's own (DAX's EARLIER, SQL's join of a table to itself). The rules are in SEMANTICS.md, section 1, the design in
docs/design/pairs-of-rows.md. No row is made of a pair: the value is one of the row, as those of `previous` are."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, get_args

from sqlglot import exp

from .. import sqltree as sq
from ..formula import FormulaError, columns_in, dimensions_of, qualify, reads_as_of, tables_in
from .error import ModelError
from .keys import MODEL_KEYS, _ident, _mapping
from .pair import THIS, Pair, PairAgg, equal, never_itself

OTHER, FOUND = "__o", "__f"
ORDERED: tuple[PairAgg, ...] = ("first", "last")


def pairs_of(name: str, v: dict[str, Any], table: str, key: str | None) -> tuple[Pair, ...]:
    """`pairs: {back_soon: {agg: count, where: "patient = this.patient AND arrived > this.left_at AND arrived < this.left_at + INTERVAL 72 HOUR"}}`."""
    what = f"fact {name}: pairs"
    others = {str(n) for k in ("previous", "next", "row_number", "counters", "sessions") for n in _mapping(v.get(k), f"fact {name}: {k}")}
    out: list[Pair] = []
    for n, given in _mapping(v.get("pairs"), what).items():
        at = f"{what}.{_ident(n, what)}"
        spec = _mapping(given, at, MODEL_KEYS["fact pair"])
        agg: PairAgg | None = next((a for a in get_args(PairAgg) if a == spec.get("agg")), None)
        expr, where = spec.get("expr"), spec.get("where")
        if agg is None:
            raise ModelError(f"{at}: agg is one of {', '.join(get_args(PairAgg))}, got {spec.get('agg')!r}")
        if (expr is None) != (agg == "count") or expr is not None and (not isinstance(expr, str) or not expr.strip()):
            raise ModelError(f"{at}: " + ("a count counts the other rows: it takes no `expr`, put the condition into `where`" if agg == "count" else
                                          f"expr is the value of the other row the {agg} is of, SQL over the columns of {table}"))
        if not isinstance(where, str) or not where.strip():
            raise ModelError(f"{at}: where says which other rows make a pair with the row, whose own columns are this.column "
                             "(where: \"patient = this.patient AND arrived > this.left_at\")")
        for k, text in (("where", where), ("expr", expr)):
            _checked(f"{at}: {k}", text, table, k == "where", {*others, *v["pairs"]})
        if agg in ORDERED and v.get("date") is None and v.get("from") is None:
            raise ModelError(f"{at}: the {agg} row is by the date, and the fact has none")
        if not equal(where):
            raise ModelError(f"{at}: where has no equality of the two rows that must hold (patient = this.patient): every row would be compared with every other")
        if not never_itself(where):
            if key is None:
                raise ModelError(f"{at}: the condition may hold between a row and itself, and {table} has no `key` to tell the row by: add a part that never holds so "
                                 "(visit <> this.visit, arrived > this.arrived), or give the table its key")
            where = f"({where}) AND {key} <> {THIS}.{key}"
        out.append(Pair(n, agg, expr, where.strip()))
        if n in others:
            raise ModelError(f"{at}: the name is another value the engine makes of the rows around the row; give each a name of its own")
    return tuple(out)


def _checked(what: str, text: Any, table: str, both: bool, made: set[str]) -> None:
    if text is None:
        return
    if (read := dimensions_of(text)) or reads_as_of(text):
        raise ModelError(f"{what}: reads {{{read[0] if read else 'as_of'}}}: it reads the columns of {table} only")
    try:
        qualify(text, OTHER)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    for t in tables_in(text):
        if t != THIS or not both:
            raise ModelError(f"{what}: reads {t}.…: " + (f"a plain column is the other row's, {THIS}.column the row's own" if both else "it is a value of the other row alone, its plain columns"))
    if after := next((c for c in columns_in(text) if c in made), None):
        raise ModelError(f"{what}: reads {after}, which the engine makes of the rows around the row; it reads the table's own columns")


def paired_t(rows: exp.Expr, alias: str, pairs: Sequence[Pair], these: Callable[[str], exp.Expr], others: Callable[[str], exp.Expr],
             order: Callable[[str, bool], list[exp.Ordered]], date: Callable[[str], exp.Expr], same: Callable[[exp.Expr, exp.Expr], exp.Expr]) -> exp.Expr:
    """`rows` (as FROM reads the fact under `alias`) with the value of each pair. The rows' own columns a condition reads are taken once per
    combination of values (`these`: the rows asked for), joined to the `others`, grouped, and joined back by the same values, an empty one to an empty
    one: no row is numbered, as databases that write a CTE out where it is read would number it twice. A count of none is 0."""
    joins, values = [], []
    for k, p in enumerate(pairs):
        found, own, tied = f"{FOUND}{k}", p.own, {b for _, b in p.tied}

        def mine(table: str, columns: tuple[str, ...] = own) -> list[exp.Expr]:
            return [sq.column(c, table) for c in columns]
        this = sq.subquery(sq.select(mine(THIS), these(THIS), distinct=True), THIS)
        on = sq.paren(qualify(p.where, OTHER))
        if p.expr is None:
            each = sq.select([*mine(THIS), sq.aliased(sq.agg("count"), "__v")], this, joins=[sq.join(others(OTHER), on)], group_by=mine(THIS))
        elif p.agg in ORDERED:
            place = sq.window(sq.func("row_number"), mine(THIS), order(OTHER, p.agg == "last"))
            inner = sq.select([*mine(THIS), sq.aliased(sq.paren(qualify(p.expr, OTHER)), "__v"), sq.aliased(place, "__n")], this,
                              joins=[sq.join(others(OTHER), on)], where=sq.not_(sq.is_null(date(OTHER))))
            each = sq.select([*mine(OTHER), sq.column("__v", OTHER)], sq.subquery(inner, OTHER), where=sq.compare(sq.column("__n", OTHER), "=", sq.lit(1)))
        else:
            each = sq.select([*mine(THIS), sq.aliased(sq.agg(p.agg, sq.paren(qualify(p.expr, OTHER))), "__v")], this, joins=[sq.join(others(OTHER), on)],
                             group_by=mine(THIS))
        back = [sq.compare(sq.column(c, found), "=", sq.column(c, alias)) if c in tied else same(sq.column(c, found), sq.column(c, alias)) for c in own]
        joins.append(sq.join(sq.subquery(each, found), sq.and_(*back), "LEFT"))
        v = sq.column("__v", found)
        values.append(sq.aliased(sq.func("coalesce", v, sq.lit(0)) if p.agg == "count" else v, p.name))
    return sq.subquery(sq.select([sq.star(alias), *values], rows, joins=joins), alias)
