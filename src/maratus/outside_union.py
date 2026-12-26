"""Reading another tool's query with the extended drafts' reader for outside.py: one SELECT, or a UNION ALL of selects
over the same fact with disjoint conditions read as one select with one filter (docs/design/difference.md, "A UNION ALL of
disjoint conditions"). Also the condition-as-a-request-filter reader both modules use."""
from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from . import sqltree as t
from .drafts.exprs import Col, Unread
from .drafts.log import Entry
from .drafts.parse import Cond, Query, read_query
from .drafts.tables import Tables


def read_extended(sql: str, db: Tables, read: str, extended: bool) -> Query:
    """One query read; with `extended`, a UNION ALL of selects over one fact whose conditions are disjoint is read as
    one select with their unioned condition (one condition of the request), else refused with the reason."""
    if not extended:
        return read_query(Entry(1, sql), db, read, extended=False)
    try:
        trees = [t for t in sqlglot.parse(sql, read=read) if t is not None]
    except SqlglotError as e:
        raise Unread(f"not valid SQL ({read}): {str(e).splitlines()[0][:100]}") from e
    if len(trees) != 1:
        raise Unread("several statements in one entry" if trees else "no statement")
    tree = trees[0]
    if not isinstance(tree, (exp.Union, exp.Intersect, exp.Except)):
        return read_query(Entry(1, sql), db, read, extended=True)
    if not isinstance(tree, exp.Union):
        raise Unread(f"{tree.key.upper()}: a request's rows are those of one SELECT; only UNION ALL is read")
    if tree.args.get("distinct"):
        raise Unread("a UNION (not UNION ALL): UNION removes duplicate rows, while UNION ALL keeps every branch's rows")
    if tree.args.get("by_name"):
        raise Unread("UNION ALL BY NAME: the branches' columns are read by position")
    if tree.args.get("limit") is not None or tree.args.get("offset") is not None or tree.args.get("fetch") is not None:
        raise Unread("LIMIT (the query keeps only some of its rows): a difference compares one aggregate in every row of both sides")
    leaves = _union_leaves(tree)
    root_with = tree.args.get("with_") or tree.args.get("with")
    queries: list[Query] = []
    for leaf in leaves:
        if leaf.args.get("with_") or leaf.args.get("with"):
            raise Unread("a WITH inside a branch of a UNION ALL (not read)")
        branch = leaf.copy()
        if root_with is not None:
            branch.set("with_", root_with.copy())
        queries.append(read_query(Entry(1, branch.sql(dialect=read)), db, read, extended=True))
    return _merge_union(queries, leaves, db, root_with)


def _union_leaves(tree: exp.Expr) -> list[exp.Select]:
    """The SELECTs of a UNION ALL chain, left to right."""
    if isinstance(tree, exp.Union):
        return _union_leaves(tree.this) + _union_leaves(tree.expression)
    if isinstance(tree, exp.SetOperation):
        raise Unread(f"{tree.key.upper()}: a request's rows are those of one SELECT; only UNION ALL is read")
    if not isinstance(tree, exp.Select):
        raise Unread(f"a UNION ALL of SELECTs, not {tree.key.upper()}")
    return [tree]


def _merge_union(qs: list[Query], leaves: list[exp.Select], db: Tables, root_with: exp.With | None) -> Query:
    """One select from the branches of a UNION ALL over the same fact; its conditions are the branches' common ones
    plus one condition on the dimension the branches split by, when their conditions are disjoint lists of values."""
    first = qs[0]
    for q in qs[1:]:
        if q.fact != first.fact:
            raise Unread(f"the branches of the UNION ALL count different tables ({first.fact}, {q.fact}): a request counts one fact")
        if _shape(q) != _shape(first):
            raise Unread("the branches of the UNION ALL do not select the same rows and measures: a request has one set of them")
    for q in qs:
        if q.calcs:
            raise Unread("a window function in a branch of a UNION ALL: SQL computes it in each branch, a request's calculation over all rows")
        if q.limit is not None:
            raise Unread("LIMIT in a branch of the UNION ALL: a request has no limit in one branch")
        if tuple(q.having) != tuple(first.having):
            raise Unread("the branches of the UNION ALL have different HAVING conditions: a request has one having")
    if not first.keys:
        raise Unread("a UNION ALL without a grouping key gives one row per branch, a request one row: give a key")
    common_sqls = set.intersection(*({c.sql for c in q.conds} for q in qs))
    common: list[Cond] = []
    seen: set[str] = set()
    for c in first.conds:
        if c.sql in common_sqls and c.sql not in seen:
            common.append(c)
            seen.add(c.sql)
    specifics: list[Cond] = []
    for q in qs:
        rest = [c for c in q.conds if c.sql not in common_sqls]
        if len(rest) != 1:
            raise Unread("the branches of the UNION ALL differ by more than one condition each: a request reads one condition "
                         "combining disjoint lists of values on one dimension")
        specifics.append(rest[0])
    if any(c.bound is not None for c in specifics):
        raise Unread("the branches of the UNION ALL bound different days: a request has one period")
    pairs: list[tuple[Col, set[Any]]] = []
    for c in specifics:
        got = list(c.filter) if c.filter else [f for f in [condition_filter(c.tree)] if f is not None]
        if len(got) != 1 or not isinstance(got[0][1], list):
            raise Unread(f"the branches of the UNION ALL are not disjoint filters on one column ({c.sql[:80]}): a request reads a "
                         f"list of values on one dimension")
        pairs.append((got[0][0], set(got[0][1])))
    if any(col != pairs[0][0] for col, _ in pairs[1:]):
        raise Unread("the branches of the UNION ALL differ by conditions on different columns: a request combines disjoint values "
                     "of one dimension")
    for i, (col, values) in enumerate(pairs):
        for col2, values2 in pairs[i + 1:]:
            if values & values2:
                overlap = sorted(values & values2, key=repr)
                raise Unread(f"the branches of the UNION ALL are not disjoint: both keep {col.sql()} in ({', '.join(map(str, overlap))})")
    combined_values = sorted({v for _, vs in pairs for v in vs}, key=repr)
    combined = _combined_cond(specifics, pairs[0][0], combined_values)
    duplicates = _duplicate_keys(db, leaves, qs, root_with)
    if duplicates:
        keys = ", ".join(k.alias or k.expr for k in first.keys)
        raise Unread(f"the branches of the UNION ALL give more than one row for {duplicates:,} key{'s' if duplicates != 1 else ''} "
                     f"({keys}): one request gives one row per key")
    edges = tuple(dict.fromkeys(e for q in qs for e in q.edges))
    tables = tuple(dict.fromkeys(t for q in qs for t in q.tables))
    notes = tuple(dict.fromkeys(n for q in qs for n in q.notes))
    return Query(first.entry, first.fact, edges, first.keys, first.outs, (*common, combined), tables, (), first.having,
                 first.sort, None, notes)


def _shape(q: Query) -> tuple[Any, ...]:
    """What the branches of a UNION ALL must share: their keys and their measure items, by position."""
    return (tuple((k.position, k.table, k.expr, k.column, k.grain) for k in q.keys),
            tuple((o.position, o.formula, o.aggs, o.shown, o.lives) for o in q.outs),
            tuple((c.position, c.formula, c.windows) for c in q.calcs))


def _combined_cond(specifics: list[Cond], col: Col, values: list[Any]) -> Cond:
    """The branches' disjoint conditions as one: their `OR`, and a filter of `col` over every value."""
    tree: exp.Expr = specifics[0].tree.copy() if len(specifics) == 1 else exp.or_(*(c.tree.copy() for c in specifics))
    sql = " OR ".join(f"({c.sql})" for c in specifics)
    columns = tuple(sorted({c for x in specifics for c in x.columns}))
    return Cond(sql, tree, columns, None, ((col, values),))


def _duplicate_keys(db: Tables, leaves: list[exp.Select], qs: list[Query], root_with: exp.With | None) -> int:
    """How many keys the branches of a UNION ALL give more than one row for: the union of their rows is then not one
    request's row per key (the conditions are disjoint, the keys are not). Counted in the data, from the branches' own
    select trees."""
    n = len(qs[0].keys)
    picks: list[exp.Select] = []
    for leaf, q in zip(leaves, qs, strict=True):
        branch = leaf.copy()
        branch.set("expressions", [branch.expressions[k.position].copy() for k in q.keys])
        for arg in ("order", "limit", "offset", "fetch", "qualify", "with_", "with"):
            branch.set(arg, None)
        picks.append(branch)
    names = [f"__k{i}" for i in range(n)]
    union = exp.Subquery(this=t.union_all(picks), alias=exp.TableAlias(this=t.name("u"), columns=[t.name(name) for name in names]))
    grouped = t.select([t.col(name) for name in names], union, group_by=[t.lit(i + 1) for i in range(n)],
                       having=t.compare(t.agg("count"), ">", t.lit(1)))
    outer: exp.Expr = t.select([t.agg("count")], t.subquery(grouped, "d"))
    if root_with is not None:
        outer = t.with_(outer, *(c.copy() for c in root_with.expressions))
    sql = outer.sql(dialect="duckdb")
    try:
        row = db.con.execute(sql).fetchone()
    except Exception as e:  # the branches' own SQL could not be run: the keys are not checked
        raise Unread(f"the branches of the UNION ALL cannot be checked for the same keys: {str(e).splitlines()[0][:100]}") from e
    return int(row[0]) if row else 0


def condition_filter(tree: exp.Expr) -> tuple[Col, Any] | None:
    """A condition on one column as a filter of a request: (the column, what it allows); None for any other. SQL's `<>`
    and NOT IN drop the empty values, a filter's `not` keeps them: `empty: false` says so."""
    negated = isinstance(tree, exp.Not)
    inner = tree.this if negated else tree
    column = inner.this if isinstance(inner.this, exp.Column) else None
    if column is None:
        return None
    c = Col(column.table, column.name)
    try:
        match inner:
            case exp.Is() if isinstance(inner.expression, exp.Null):
                return c, {"empty": not negated}
            case exp.In() if not inner.args.get("query"):
                values = [_literal(v) for v in inner.expressions]
                return c, ({"not": values, "empty": False} if negated else values)
            case _ if negated:
                return None
            case exp.EQ():
                return c, [_literal(inner.expression)]
            case exp.NEQ():
                return c, {"not": [_literal(inner.expression)], "empty": False}
            case exp.GT():
                return c, {"gt": _literal(inner.expression)}
            case exp.LT():
                return c, {"lt": _literal(inner.expression)}
            case exp.GTE():
                return c, {"between": [_literal(inner.expression), None]}
            case exp.LTE():
                return c, {"between": [None, _literal(inner.expression)]}
            case exp.Between():
                return c, {"between": [_literal(inner.args["low"]), _literal(inner.args["high"])]}
            case exp.Like():
                text = _literal(inner.expression)
                if isinstance(text, str) and text.endswith("%") and not any(ch in text[:-1] for ch in "%_"):
                    return c, {"starts_with": text[:-1]}
    except Unread:
        return None
    return None


def _literal(node: exp.Expr) -> Any:
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.this
        text = str(node.this)
        return int(text) if text.lstrip("-").isdigit() else float(text)
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string:
        return -_literal(node.this)
    raise Unread("a value that is not a literal")
