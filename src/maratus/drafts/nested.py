"""A query over a view that aggregates, read as nested measures (docs/design/drafts.md, "A view that aggregates"):
`WITH per_customer AS (SELECT customer_id, sum(amount) AS spent FROM orders GROUP BY 1) SELECT avg(spent) FROM
per_customer` is the model's `{agg: avg, of: sum_amount, per: entity}`, as Cube's multi-stage measures and Tableau's
INCLUDE: the view's measure per its keys, then the query's aggregate over those values. The view is read as a query
of its own (its joins, conditions, period); the query's grouping columns must be keys of the view, the keys it does not
keep are the nested measure's `per`; its conditions on the view's keys are conditions on the rows.

A query of another shape over such a view (a key computed from the view's aggregate: the first day of a customer
grouped by month) is not this one: the caller reads it as before (views.py, anchors.py)."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

import sqlglot
from sqlglot import exp

from .exprs import Agg, Nest, PerKey, Unread, agg_kind
from .tables import Tables
from .views import inline

if TYPE_CHECKING:
    from .parse import Cond, Key, Out, Query

NESTED_AGGS = frozenset({"sum", "avg", "min", "max", "median", "stddev", "count"})


class Reader(Protocol):
    """What the nested reader needs of parse.py's reader of the view: its query, and a condition over its columns."""

    def read(self) -> Query: ...

    def cond(self, tree: exp.Expr) -> Cond: ...


def read_nested(tree: exp.Select, db: Tables, reader: Callable[[exp.Select, list[str]], Reader],
                anchor: Callable[[exp.Select, str], exp.Select | None]) -> Query | None:
    """The query as nested measures over the view it reads, None when it is not of that shape (one view that
    aggregates, alone in FROM; each selected column a key of the view; each aggregate over one of its measures)."""
    from .parse import Key, Out, Query
    found = _view(tree)
    if found is None:
        return None
    body, name, ctes = found
    if body.args.get("group") is None and not any(e.find(exp.AggFunc) for e in body.expressions):
        return None
    outputs = _outputs(body)
    if outputs is None or not _shape(tree, outputs):
        return None
    if anchor(body, name) is not None:
        return None                                       # the first day of an entity: views.py reads it as the entity's column
    for arg in ("having", "qualify", "windows"):
        if tree.args.get(arg):
            raise Unread(f"{arg.upper()} over the view {name}, which aggregates (not read)")
    if tree.find(exp.Window):
        raise Unread(f"a window function over the view {name}, which aggregates (not read)")
    inner_tree = body.copy()
    if ctes is not None:
        inner_tree.set("with_", ctes)
    notes: list[str] = []
    inner_tree, notes = inline(inner_tree, db, anchor)
    r = reader(inner_tree, notes)
    inner = r.read()
    if inner.calcs or inner.having or inner.limit is not None or any(o.lives for o in inner.outs):
        raise Unread(f"the view {name} aggregates with HAVING, LIMIT, a window function or a life window: a nested measure of that is not read")
    keys = {k.position: k for k in inner.keys}
    outs = {o.position: o for o in inner.outs if o.shown}
    by_name: dict[str, Key | Out] = {}
    for i, n in enumerate(outputs):
        item = keys.get(i) or outs.get(i)
        if item is not None and n:
            by_name[n] = item
    lefts = {e.one.table for e in inner.edges if e.left}
    outer_keys: list[Key] = []
    outer_outs: list[Out] = []
    for i, item in enumerate(tree.expressions):
        alias = item.alias if isinstance(item, exp.Alias) else None
        node = item.unalias()
        if isinstance(node, exp.Column):
            k = by_name.get(node.name.lower())
            if not isinstance(k, Key):
                return None                                   # a measure of the view selected as it is: views.py names it
            outer_keys.append(Key(i, alias or k.alias or node.name.lower(), k.table, k.expr, k.column, k.grain))
            continue
        formula, aggs = _formula(node, inner, by_name, name)
        outer_outs.append(Out(i, alias, formula, aggs))
    per = [k for k in inner.keys if k.position not in {_inner_position(k2, inner) for k2 in outer_keys}]
    if not per:
        raise Unread(f"the query keeps every key of the view {name}: nothing to aggregate over")
    group = _grouping(tree, outputs)
    if group != {k.position for k in outer_keys}:
        raise Unread(f"the query over the view {name} groups by other columns than those it selects")
    pers = tuple(PerKey(k.table, k.expr, k.column, k.grain) for k in per)
    for p in pers:
        if p.table in lefts:
            raise Unread(f"a key of the view {name} ({p.expr}) from a table it joins by LEFT JOIN: its rows without a match are a group in SQL and in "
                         f"none of a nested measure")
        if p.column is not None and not db.full(p.table, p.column):
            raise Unread(f"a key of the view {name} ({p.table}.{p.column}) has empty values: SQL groups them, a nested measure's empty key is in "
                         f"no group")
    outer_outs = [Out(o.position, o.alias, o.formula, tuple(Agg(a.fact, a.agg, None, None, Nest(a.of.formula, a.of.aggs, pers, a.of.alias))
                                                            for a in o.aggs if a.of is not None)) for o in outer_outs]
    conds = list(inner.conds)
    where = tree.args.get("where")
    if where is not None:
        conds += [r.cond(_on_keys(c, by_name, name)) for c in _conjuncts(where.this)]
    from .answer import order
    sort, limit, note = order(list(tree.args["order"].expressions) if tree.args.get("order") else [], tree.args.get("limit"),
                              lambda n: _position(n, tree, outputs))
    notes = [*inner.notes, f"the view {name} read as nested measures per {', '.join(p.expr for p in pers)}", *([note] if note else [])]
    return Query(inner.entry, inner.fact, inner.edges, tuple(outer_keys), tuple(outer_outs), tuple(conds), inner.tables, (), (), sort, limit,
                 tuple(notes))


def _view(tree: exp.Select) -> tuple[exp.Select, str, exp.With | None] | None:
    """The view the query reads alone (a CTE or a subquery of FROM, no join), its name and the query's WITH."""
    frm = tree.args.get("from_") or tree.args.get("from")
    if frm is None or tree.args.get("joins"):
        return None
    source = frm.this
    ctes = tree.args.get("with_") or tree.args.get("with")
    if isinstance(source, exp.Subquery) and isinstance(source.this, exp.Select):
        return source.this, f"the subquery {(source.alias or '').lower() or '(no alias)'}", ctes
    if isinstance(source, exp.Table) and len(source.parts) == 1 and ctes is not None:
        before: list[exp.CTE] = []
        for cte in ctes.expressions:
            if cte.alias_or_name.lower() == source.name.lower():
                if not isinstance(cte.this, exp.Select) or cte.args["alias"].args.get("columns"):
                    return None
                rest = exp.With(expressions=[c.copy() for c in before]) if before else None
                return cte.this, f"the WITH {cte.alias_or_name.lower()}", rest
            before.append(cte)
    return None


def _outputs(body: exp.Select) -> list[str] | None:
    """The view's column names, in order; None when one is `*` or has no name."""
    out = []
    for e in body.expressions:
        inner = e.unalias()
        if isinstance(inner, exp.Star) or (isinstance(inner, exp.Column) and isinstance(inner.this, exp.Star)):
            return None
        out.append(e.alias_or_name.lower() if isinstance(e, exp.Alias) or isinstance(inner, exp.Column) else "")
    return out


def _shape(tree: exp.Select, outputs: list[str]) -> bool:
    """Is each selected item a column of the view or arithmetic over aggregates of its columns?"""
    names = set(outputs) - {""}
    for item in tree.expressions:
        node = item.unalias()
        if isinstance(node, exp.Column):
            if node.name.lower() not in names:
                return False
            continue
        if not node.find(exp.AggFunc):
            return False
        for c in node.find_all(exp.Column):
            if c.name.lower() not in names or c.find_ancestor(exp.AggFunc, exp.Filter) is None:
                return False
    return True


def _formula(node: exp.Expr, inner: Query, by_name: dict[str, Key | Out], name: str) -> tuple[str, tuple[Agg, ...]]:
    """A selected item of the query: arithmetic over its aggregates, each a nested measure in a place __m0, __m1, ..."""
    aggs: list[Agg] = []

    def put(n: exp.Expr) -> exp.Expr:
        if not isinstance(n, (exp.AggFunc, exp.Filter)) or isinstance(n.parent, exp.Filter):
            return n
        aggs.append(_nested(n, inner, by_name, name))
        return exp.column(f"__m{len(aggs) - 1}")
    return node.copy().transform(put).sql("duckdb"), tuple(aggs)


def _nested(node: exp.Expr, inner: Query, by_name: dict[str, Key | Out], name: str) -> Agg:
    """An aggregate of the query over a measure of the view, as a nested measure (its `per` set later)."""
    from .parse import Out
    text = node.sql("duckdb")[:60]
    if isinstance(node, exp.Filter):
        raise Unread(f"{text}: a FILTER over the values of the view {name} (not read)")
    if isinstance(node, exp.Count) and (node.this is None or isinstance(node.this, exp.Star)):
        return Agg(inner.fact, "count", None, None, Nest("__m0", (Agg(inner.fact, "count", None, None),), (), None))
    agg, arg = agg_kind(node)
    if agg not in NESTED_AGGS and not (agg or "").startswith("quantile("):
        raise Unread(f"{text}: {agg or 'this aggregate'} over the values of the view {name}; a nested measure takes sum, count, min, max, avg, median, "
                     f"quantile or stddev")
    if not isinstance(arg, exp.Column):
        raise Unread(f"{text}: an aggregate of an expression over the view {name}; a nested measure aggregates one of its measures")
    item = by_name.get(arg.name.lower())
    if not isinstance(item, Out):
        raise Unread(f"{text}: an aggregate of {arg.name}, a key of the view {name}, not one of its measures")
    assert agg is not None
    return Agg(inner.fact, agg, None, None, Nest(item.formula, item.aggs, (), item.alias))


def _inner_position(k: Key, inner: Query) -> int:
    return next(x.position for x in inner.keys if (x.table, x.expr) == (k.table, k.expr))


def _grouping(tree: exp.Select, outputs: list[str]) -> set[int]:
    """The positions of the query's selected items its GROUP BY names."""
    group = tree.args.get("group")
    if group is None:
        return set()
    out = set()
    aliases = {e.alias.lower(): i for i, e in enumerate(tree.expressions) if isinstance(e, exp.Alias)}
    plain = {e.unalias().name.lower(): i for i, e in enumerate(tree.expressions) if isinstance(e.unalias(), exp.Column)}
    for g in group.expressions:
        if isinstance(g, exp.Literal) and not g.is_string and str(g.this).isdigit():
            out.add(int(g.this) - 1)
        elif isinstance(g, exp.Column) and (g.name.lower() in plain or g.name.lower() in aliases):
            out.add(plain.get(g.name.lower(), aliases.get(g.name.lower(), -1)))
        else:
            out.add(-1)
    return out


def _on_keys(cond: exp.Expr, by_name: dict[str, Key | Out], name: str) -> exp.Expr:
    """A condition of the query on the view's keys, as a condition on the rows: each key written as what it stands for."""
    from .parse import Key

    def put(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Column):
            return node
        k = by_name.get(node.name.lower())
        if not isinstance(k, Key):
            raise Unread(f"the condition {cond.sql('duckdb')[:60]} on {node.name}, a measure of the view {name}: a HAVING of the view (not read)")
        tree = sqlglot.parse_one(k.expr, read="duckdb")
        return tree.transform(lambda c: exp.column(c.name, table=k.table) if isinstance(c, exp.Column) else c)
    if cond.find(exp.Subquery, exp.AggFunc):
        raise Unread(f"the condition {cond.sql('duckdb')[:60]} over the view {name} (not read)")
    return cond.copy().transform(put)


def _position(node: exp.Expr, tree: exp.Select, outputs: list[str]) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string and str(node.this).isdigit():
        i = int(node.this) - 1
        return i if 0 <= i < len(tree.expressions) else None
    if isinstance(node, exp.Column) and not node.table:
        for i, e in enumerate(tree.expressions):
            if (isinstance(e, exp.Alias) and e.alias.lower() == node.name.lower()) or (isinstance(e, exp.Column) and e.name.lower() == node.name.lower()):
                return i
    text = node.sql("duckdb")
    return next((i for i, e in enumerate(tree.expressions) if e.unalias().sql("duckdb") == text), None)


def _conjuncts(tree: exp.Expr) -> list[exp.Expr]:
    while isinstance(tree, exp.Paren):
        tree = tree.this
    if isinstance(tree, exp.And):
        return _conjuncts(tree.this) + _conjuncts(tree.expression)
    return [tree]
