"""A subquery in a condition of WHERE, read as a join and a condition of the model (docs/design/drafts.md, "A subquery
in a condition"): `x IN (SELECT y FROM t WHERE c)` and `EXISTS (SELECT 1 FROM t WHERE t.y = x AND c)` keep the rows
whose x has a row of t where c holds, which is the model's join of t by x and a filter on t's dimensions (through a
bridge when y repeats in t: the filter passes when one of the rows passes, SEMANTICS section 1); `NOT IN` and `NOT
EXISTS` keep the rows none of whose rows of t passes, the filter `{not: [...], every: true}` (`NOT IN` also leaves out
an empty x, and keeps no row at all when the subquery gives an empty y: SQL's trap, refused).

Only a subquery of one table by name, without aggregates, joins or subqueries of its own, alone in a condition joined
to the others by AND, is read; anything else is named. The trees are sqlglot's; nothing of the log runs as written."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from .exprs import Col, Unread, as_filter, equality


@dataclass(frozen=True, slots=True)
class Semi:
    """A semi-join of WHERE as written: the outer column (`outer`, a column of the query), the subquery (`select`), its
    table's column it is matched with (`key`), its own conditions (`conds`), and whether it is negated and an EXISTS."""
    outer: exp.Column
    select: exp.Select
    key: exp.Column
    conds: tuple[exp.Expr, ...]
    negated: bool
    exists: bool


def take(tree: exp.Select) -> tuple[exp.Select, list[Semi]]:
    """The query without the semi-joins of its WHERE (its conditions joined by AND), and those semi-joins."""
    where = tree.args.get("where")
    if where is None or not where.find(exp.Subquery, exp.Exists):
        return tree, []
    tree = tree.copy()
    keep: list[exp.Expr] = []
    semis: list[Semi] = []
    for c in _conjuncts(tree.args["where"].this):
        if not c.find(exp.Subquery, exp.Exists):
            keep.append(c)
            continue
        semis.append(_semi(c))
    tree.set("where", exp.Where(this=exp.and_(*keep)) if keep else None)
    return tree, semis


def _semi(c: exp.Expr) -> Semi:
    negated = isinstance(c, exp.Not)
    inner = c.this if negated else c
    while isinstance(inner, exp.Paren):
        inner = inner.this
    text = c.sql("duckdb")[:80]
    if isinstance(inner, exp.In) and isinstance(inner.args.get("query"), exp.Subquery) and isinstance(inner.args["query"].this, exp.Select):
        select = inner.args["query"].this
        if not isinstance(inner.this, exp.Column):
            raise Unread(f"{text}: an IN of an expression; x IN (SELECT y FROM t ...) of a column is read")
        _plain(select, text)
        items = select.expressions
        if len(items) != 1 or not isinstance(items[0].unalias(), exp.Column):
            raise Unread(f"{text}: a subquery of IN that selects other than one column")
        where = select.args.get("where")
        return Semi(inner.this, select, items[0].unalias(), tuple(_conjuncts(where.this)) if where is not None else (), negated, False)
    if isinstance(inner, exp.Exists) and isinstance(inner.this, exp.Select):
        select = inner.this
        _plain(select, text)
        outer, key, conds = _correlation(select, text)
        return Semi(outer, select, key, conds, negated, True)
    raise Unread(f"{text}: a subquery inside a condition; x [NOT] IN (SELECT y FROM t ...) and [NOT] EXISTS (SELECT ... FROM t WHERE t.y = x ...), "
                 f"each a condition of WHERE of its own, are read")


def _plain(select: exp.Select, text: str) -> None:
    frm = select.args.get("from_") or select.args.get("from")
    if frm is None or not isinstance(frm.this, exp.Table) or not isinstance(frm.this.this, exp.Identifier) or select.args.get("joins"):
        raise Unread(f"{text}: a subquery of one table by name is read")
    for arg in ("group", "having", "limit", "offset", "qualify", "with_", "with", "windows", "order"):
        if select.args.get(arg):
            raise Unread(f"{text}: a subquery with {arg.rstrip('_').upper().replace('_', ' ')} (not read)")
    if any(e.find(exp.AggFunc) for e in select.expressions):
        raise Unread(f"{text}: a subquery that aggregates (not read)")


def source(select: exp.Select) -> exp.Table:
    """The table a semi-join's subquery reads (checked by _plain)."""
    frm = select.args.get("from_") or select.args.get("from")
    assert frm is not None and isinstance(frm.this, exp.Table)
    return frm.this


def _correlation(select: exp.Select, text: str) -> tuple[exp.Column, exp.Column, tuple[exp.Expr, ...]]:
    """EXISTS: the one equality of the subquery's WHERE between a column of its table and one of the query's, and its
    other conditions (over its table only)."""
    own = (source(select).alias or source(select).name).lower()
    where = select.args.get("where")
    links: list[tuple[exp.Column, exp.Column]] = []
    rest: list[exp.Expr] = []
    for c in _conjuncts(where.this) if where is not None else []:
        outer = [col for col in c.find_all(exp.Column) if col.table and col.table.lower() != own]
        if not outer:
            rest.append(c)
            continue
        if isinstance(c, exp.EQ) and isinstance(c.this, exp.Column) and isinstance(c.expression, exp.Column) and len(outer) == 1:
            mine = c.expression if outer[0] is c.this else c.this
            if not mine.table or mine.table.lower() == own:
                links.append((outer[0], mine))
                continue
        raise Unread(f"{text}: a condition of the subquery on the query's columns other than one equality of columns (a row against other rows: "
                     f"a model relates a row to its entity's dates, as a life window, not to other rows)")
    if len(links) != 1:
        raise Unread(f"{text}: EXISTS linked to the query by {'no' if not links else 'more than one'} equality of columns (one is read, its columns "
                     f"qualified by their tables)")
    return links[0][0], links[0][1], tuple(rest)


def negated_filter(conds: list[tuple[Col, exp.Expr]], key: Col, text: str) -> tuple[Col, Any]:
    """The filter of a NOT IN or NOT EXISTS: none of the rows of the table passes its condition. Its condition is one
    equality (or IN) of a column against values, or none."""
    if not conds:
        return key, {"empty": True}
    if len(conds) == 1 and (eq := equality(conds[0][1])) is not None:
        return eq[0], {"not": sorted(eq[1], key=repr), "every": True}
    raise Unread(f"{text}: NOT IN or NOT EXISTS of a subquery whose condition is other than one column equal to values: none of the rows passing it "
                 f"is no filter of the model")


def needs_row(trees: list[exp.Expr]) -> bool:
    """Does an IN of these conditions need the key's row named apart (no condition, or one that an empty value passes)?"""
    for t in trees:
        f = as_filter(t)
        if f is not None and (isinstance(f[1], list) or not (f[1].get("empty") is True or ("not" in f[1] and f[1].get("empty") is not False))):
            return False
    return True


def _conjuncts(tree: exp.Expr) -> list[exp.Expr]:
    while isinstance(tree, exp.Paren):
        tree = tree.this
    if isinstance(tree, exp.And):
        return _conjuncts(tree.this) + _conjuncts(tree.expression)
    return [tree]
