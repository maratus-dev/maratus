"""The rules of SQL Server's statement that shape its plan rather than its values (dialect_mssql.py holds the others):
SQL Server inlines every CTE and keeps a statement's joins in their written order once one join has a hint, so a join to a
CTE is a hash join (dialect_mssql_hash.py), the windows' keys come first and the days of the calendar are generated for
each row. The T-SQL forms of a statement's parts are here too: its ORDER BY, the aliases of its subqueries, CROSS APPLY."""
from __future__ import annotations

import re
from collections.abc import Sequence

import sqlglot
from sqlglot import exp

from .dialect_mssql_hash import _constant, _hash_ctes, _held_above, _pinned, _readers, _unparen
from .walks import find, on

__all__ = ["_cases_joined", "_cross_apply", "_days_applied", "_edges_as_windows", "_hash_ctes", "_marks_joined", "_no_constant_order",
           "_no_materialized", "_percentile_window", "_sample_joined", "_subquery_aliases", "_unique_order", "_unparen", "_windows_outer",
           "days_generated"]

@on(exp.Select)
def _sample_joined(node: exp.Expr) -> exp.Expr:
    """`FROM f ... WHERE ... AND f.e IN (SELECT __k FROM cte AS __s)` (a sample's cut, Builder.sample_cut) as
    `FROM (SELECT DISTINCT __k FROM cte) AS __s INNER HASH JOIN f ON f.e = __s.__k ...`: the sampled keys hashed once,
    the fact's rows probed. SQL Server ran the semi-join as a nested loop, the CTE inlined on its inner side, and
    computed the md5 of every entity again for each row of the fact (days of subscriptions by country under a sample,
    12.6 s and 2.2 M hashes on the test data; 0.03 s). The same rows: the keys once each, a row with no entity in none."""
    if not isinstance(node, exp.Select) or not isinstance(where := node.args.get("where"), exp.Where):
        return node
    src = node.args.get("from_")
    if src is None or not isinstance(src.this, exp.Table):
        return node
    parts = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
    cut = next((p for p in parts if _keys_of_sample(p, src.this.alias_or_name)), None)
    if cut is None:
        return node
    assert isinstance(cut, exp.In)
    keys = cut.args["query"].this.copy()
    keys.set("distinct", exp.Distinct())
    rest = [p for p in parts if p is not cut]
    fact = exp.Join(this=src.this.copy(), kind="INNER", on=exp.EQ(this=cut.this.copy(), expression=exp.column("__k", "__s")))
    fact.set("hint", "HASH")
    node.set("from_", exp.From(this=exp.Subquery(this=keys, alias=exp.TableAlias(this=exp.to_identifier("__s")))))
    node.set("joins", [fact, *(node.args.get("joins") or [])])
    node.set("where", exp.Where(this=exp.and_(*rest)) if rest else None)
    return node


@on(exp.Select)
def _cases_joined(node: exp.Expr) -> exp.Expr:
    """`CASE WHEN a.k IN (SELECT e FROM cte AS x) THEN ...` (the entities a trim leaves out, in an inner statement's lo,
    statement_ctes._left_out) as `CASE WHEN NOT __in0.__v IS NULL THEN ...` over `LEFT HASH JOIN (SELECT DISTINCT e AS
    __v FROM cte AS x) AS __in0 ON __in0.__v = a.k`: the trim's entities computed once and hashed. SQL Server ran the IN
    as a nested loop with the trim's CTE (a percentile of every customer's revenue) inlined on its inner side, computed
    again for each customer: orders by a dimension from a trimmed measure, 1.2 s of CPU and 0.7 M logical reads on the
    test data, and a request of three such dimensions past the statement timeout. The same values: the condition of a
    WHEN is taken only when true, and a match is true for both; no match is false or unknown for IN and false for the
    join, neither taken (an IN under OR as well: true OR x is true, and false or unknown OR x is taken only when x is
    true). DISTINCT: a key once, so that the join does not add rows."""
    if not isinstance(node, exp.Select) or node.args.get("from_") is None or node.args.get("group") or node.args.get("distinct"):
        return node
    found: dict[str, str] = {}
    for case in [c for e in node.expressions for c in find(e, exp.Case) if c.parent_select is node]:
        for when in case.args.get("ifs") or []:
            cond = _unparen(when.this)
            for part in list(cond.flatten()) if isinstance(cond, exp.Or) else [cond]:
                if (keys := _keys_of_cte(part := _unparen(part))) is None:
                    continue
                assert isinstance(part, exp.In)
                if (alias := found.get(seen := f"{keys.sql()} = {part.this.sql()}")) is None:
                    alias = found[seen] = f"__in{len(found)}"
                    root = node.root()
                    ctes = {c.alias: c.this for c in find(root, exp.CTE)}
                    held = _pinned(part.this, node, ctes) or _held_above(part.this, node, _readers(root, ctes))
                    node.append("joins", _left_hash(keys, alias, part.this, hint=not held))
                part.replace(exp.Not(this=exp.Is(this=exp.column("__v", alias), expression=exp.Null())))
    return node


def _keys_of_cte(e: exp.Expr) -> exp.Select | None:
    """`column IN (SELECT e FROM cte AS x)`, a single column of a CTE with no condition: `SELECT DISTINCT e AS __v FROM
    cte AS x`. None for any other condition."""
    if not (isinstance(e, exp.In) and isinstance(e.this, exp.Column) and isinstance(q := e.args.get("query"), exp.Subquery)):
        return None
    s = q.this
    if not (isinstance(s, exp.Select) and len(s.expressions) == 1 and isinstance(s.expressions[0], exp.Column) and not s.args.get("distinct")
            and not any(s.args.get(k) for k in ("where", "joins", "group", "having", "with_", "limit"))
            and isinstance(f := s.args.get("from_"), exp.From) and isinstance(t := f.this, exp.Table) and not t.args.get("db")):
        return None
    ctes = {c.alias for c in find(e.root(), exp.CTE)}
    if t.name not in ctes:
        return None
    keys = s.copy()
    keys.set("expressions", [exp.alias_(s.expressions[0].copy(), "__v")])
    keys.set("distinct", exp.Distinct())
    return keys


def _left_hash(keys: exp.Select, alias: str, column: exp.Expr, hint: bool = True) -> exp.Join:
    """LEFT HASH JOIN (keys) AS alias ON alias.__v = column; a LEFT JOIN without the hint when the column holds one value
    (_hashable: nothing left to hash by, error 8622)."""
    j = exp.Join(this=exp.Subquery(this=keys.copy(), alias=exp.TableAlias(this=exp.to_identifier(alias))), side="LEFT",
                 on=exp.EQ(this=exp.column("__v", alias), expression=column.copy()))
    if hint:
        j.set("hint", "HASH")
    return j


@on(exp.Select)
def _edges_as_windows(node: exp.Expr) -> exp.Expr:
    """`FROM t AS a JOIN (SELECT keys, quantile(...) AS e FROM t GROUP BY keys) AS q ON a.k IS NOT DISTINCT FROM q.k ...`
    (a trim's edges per group of the answer's keys, Builder.outliers) as `FROM (SELECT a.*, PERCENTILE_CONT(...) OVER
    (PARTITION BY keys) AS e FROM t AS a) AS a`, q's columns read from a. A join on IS NOT DISTINCT FROM alone takes no
    hash hint safely (a key made one value by a filter leaves it nothing to hash, error 8622), and SQL Server ran it as a
    nested loop that computed the scores' CTE again for each row: a median of aov under a trim by a dimension from a
    measure and a channel, 3.3 s of CPU and 0.68 M logical reads on the test data, 93 times the CTE. The same values:
    each row of t is in one group (NULL keys too, by GROUP BY and PARTITION BY alike) and meets that group's row of q
    only."""
    if not isinstance(node, exp.Select) or not isinstance(src := node.args.get("from_"), exp.From) or not isinstance(t := src.this, exp.Table):
        return node
    joins = node.args.get("joins") or []
    if len(joins) != 1 or joins[0].args.get("side") or joins[0].args.get("kind") not in (None, "", "INNER") or not isinstance(q := joins[0].this, exp.Subquery):
        return node
    a, per = t.alias_or_name, q.this
    if not (isinstance(per, exp.Select) and isinstance(f := per.args.get("from_"), exp.From) and isinstance(f.this, exp.Table) and f.this.name == t.name
            and not f.this.args.get("db") and not t.args.get("db") and isinstance(group := per.args.get("group"), exp.Group)
            and not any(per.args.get(k) for k in ("where", "joins", "having", "distinct", "with_"))
            and not any(group.args.get(k) for k in ("grouping_sets", "rollup", "cube"))):
        return node
    keys = [k.name for k in group.expressions if isinstance(k, exp.Column)]
    if len(keys) != len(group.expressions) or _same_keys(joins[0].args.get("on"), a, q.alias) != set(keys):
        return node
    edges = [e for e in per.expressions if not (isinstance(e, exp.Column) and e.name in keys)]
    if not edges or not all(isinstance(e, exp.Alias) and isinstance(e.this, exp.PercentileCont) and not any(c.table for c in find(e, exp.Column))
                            for e in edges):
        return node
    part = [exp.column(k, a) for k in keys]
    rows = exp.select(exp.Column(this=exp.Star(), table=exp.to_identifier(a)),
                      *(exp.alias_(_percentile_window(e.this, part), e.alias) for e in edges)).from_(t.copy())
    node.set("joins", None)
    node.set("from_", exp.From(this=exp.Subquery(this=rows, alias=exp.TableAlias(this=exp.to_identifier(a)))))
    for c in [c for c in find(node, exp.Column) if c.table == q.alias and c.find_ancestor(exp.Select) is node]:
        c.set("table", exp.to_identifier(a))
    return node


def _same_keys(on: exp.Expr | None, a: str, q: str) -> set[str] | None:
    """The names k of an ON made of `a.k IS NOT DISTINCT FROM q.k` only, joined by AND; None for any other ON."""
    parts = list(on.flatten()) if isinstance(on, exp.And) else [on] if on is not None else []
    names = set()
    for p in map(_unparen, parts):
        if not (isinstance(p, exp.NullSafeEQ) and isinstance(p.this, exp.Column) and isinstance(p.expression, exp.Column)
                and p.this.name == p.expression.name and {p.this.table, p.expression.table} == {a, q}):
            return None
        names.add(p.this.name)
    return names or None


def _percentile_window(p: exp.PercentileCont, keys: Sequence[exp.Expr]) -> exp.Window:
    """quantile_cont(x, f) as T-SQL's window PERCENTILE_CONT(f) WITHIN GROUP (ORDER BY x) OVER (PARTITION BY keys)."""
    order = exp.Order(expressions=[exp.Ordered(this=p.this.copy(), nulls_first=True)])
    return exp.Window(this=exp.WithinGroup(this=exp.PercentileCont(this=p.expression.copy()), expression=order), partition_by=list(keys))


def _keys_of_sample(e: exp.Expr, table: str) -> bool:
    """`table.column IN (SELECT __k FROM x AS __s)`: a sample's cut on a column of the FROM's table."""
    if not (isinstance(e, exp.In) and isinstance(e.this, exp.Column) and e.this.table == table and isinstance(q := e.args.get("query"), exp.Subquery)):
        return False
    s = q.this
    return (isinstance(s, exp.Select) and [c.sql() for c in s.expressions] == ["__k"] and not s.args.get("where") and not s.args.get("joins")
            and isinstance(f := s.args.get("from_"), exp.From) and isinstance(f.this, exp.Table) and f.this.alias == "__s")


@on(exp.Select)
def _marks_joined(node: exp.Expr) -> exp.Expr:
    """`... WHERE d <= LEAST(as_of, (SELECT __wm FROM wm_f))` (a fact's last day of data read in a condition,
    Builder.known) as `... CROSS JOIN wm_f AS __wk0 WHERE d <= LEAST(as_of, __wk0.__wm)`: the day computed once and
    joined, as the fact's own rows are cut (Builder.facts). SQL Server inlines the CTE and computed the maximum of the
    fact's dates again for each row the condition was read on: a life window and a window by retail week and cohort
    week on the model with watermarks, over 30 s (0.5 s without the watermarks). The same rows: the CTE is an aggregate
    without GROUP BY, one row always (an empty table's day NULL, as the subquery's). The day is read first (`FROM wm_f
    AS __wk0 CROSS JOIN rows ...`), so that each join's ON can read it, and so is the one that cuts a fact's rows
    (`CROSS JOIN wm_f AS __w`, written last): with a join hint the joins keep their written order, and SQL Server cut
    the rows after every lookup had been joined to them, and read the day as the inner side of a nested loop, the
    fact's table scanned again for each row. A subquery in the projection of a SELECT that groups stays (its column is
    not grouped)."""
    if not isinstance(node, exp.Select) or node.args.get("from_") is None or any(isinstance(e, exp.Star) for e in node.expressions):
        return node        # SELECT * would read the day's column too
    reads = [(q, name) for q in find(node, exp.Subquery) if q.parent_select is node and (name := _mark_read(q)) is not None]
    joins = node.args.get("joins") or []
    crossed = [j for j in joins if j.args.get("kind") == "CROSS" and not j.args.get("on") and isinstance(j.this, exp.Table)]
    if not reads and not crossed:
        return node        # the statement's CTEs are looked up only for a select that may read one (a walk of the whole tree)
    marks = _marks(node)
    grouped = bool(node.args.get("group")) or any(a.parent_select is node for e in node.expressions for a in find(e, exp.AggFunc))
    found: dict[str, str] = {}
    for q, name in reads:
        if name not in marks or _in_source(q, node) or (grouped and _in_projection(q, node)):
            continue
        alias = found.setdefault(name, f"__wk{len(found)}")
        q.replace(exp.column("__wm", alias))
    joined = [j for j in crossed if j.this.name in marks]
    if not found and not joined:
        return node
    first = [exp.Table(this=exp.to_identifier(name), alias=exp.TableAlias(this=exp.to_identifier(alias))) for name, alias in found.items()]
    first += [j.this.copy() for j in joined]
    rest = [exp.Join(this=node.args["from_"].this.copy(), kind="CROSS"), *(j for j in joins if j not in joined)]
    node.set("from_", exp.From(this=first[0]))
    node.set("joins", [*(exp.Join(this=m, kind="CROSS") for m in first[1:]), *rest])
    return node


def _marks(node: exp.Expr) -> set[str]:
    """The names of the statement's CTEs of a fact's last day of data: `SELECT ... AS __wm FROM t`, one row."""
    return {c.alias for c in find(node.root(), exp.CTE) if isinstance(s := c.this, exp.Select) and [e.alias_or_name for e in s.expressions] == ["__wm"]
            and not s.args.get("group")}


def _mark_read(q: exp.Subquery) -> str | None:
    """The table's name of `(SELECT __wm FROM wm_f [AS a])`, the read of a fact's last day of data if wm_f is one of
    _marks; None for any other subquery."""
    s = q.this
    if not (isinstance(s, exp.Select) and len(s.expressions) == 1 and isinstance(c := s.expressions[0], exp.Column) and c.name == "__wm"
            and not any(s.args.get(k) for k in ("where", "joins", "group", "having", "with_", "limit", "distinct"))
            and isinstance(f := s.args.get("from_"), exp.From) and isinstance(t := f.this, exp.Table) and not t.args.get("db")):
        return None
    return t.name


def _in_source(e: exp.Expr, select: exp.Select) -> bool:
    """Whether the expression is in a source of the select's FROM or of a join (a table function's argument, a
    subquery): read there, a column of a table joined before it is not in scope (T-SQL: only in APPLY)."""
    while e.parent is not None and e.parent is not select:
        if isinstance(e.parent, exp.Join) and e.arg_key == "this":
            return True
        e = e.parent
    return e.arg_key == "from_"


def _in_projection(e: exp.Expr, select: exp.Select) -> bool:
    """Whether the expression is in one of the select's projections (not in its WHERE, a join's ON, GROUP BY...)."""
    while e.parent is not None and e.parent is not select:
        e = e.parent
    return e.arg_key == "expressions"


@on(exp.CTE)
def _no_materialized(node: exp.Expr) -> exp.Expr:
    """A CTE without MATERIALIZED / NOT MATERIALIZED, which T-SQL does not have."""
    if isinstance(node, exp.CTE) and node.args.get("materialized") is not None:
        node.set("materialized", None)
    return node


@on(exp.Select)
def _days_applied(node: exp.Expr) -> exp.Expr:
    """`FROM __n n CROSS JOIN b WHERE n.n <= e` (the days of the pieces of the calendar, Builder.segments) as the numbers
    0 .. e generated for b's row (CROSS APPLY GENERATE_SERIES). SQL Server inlines the CTE of the pieces and computes it
    again for every row it is joined to, by a condition no hash join takes: 100 000 numbers each time (a test's states
    by segment and month 15 s to over 60 s), now the days of the period."""
    return days_generated(node, "SELECT value AS n FROM generate_series(0, CAST(__upto AS INTEGER), 1)")


def days_generated(node: exp.Expr, numbers: str) -> exp.Expr:
    """`FROM __n n CROSS JOIN b WHERE n.n <= e` as `FROM b CROSS JOIN LATERAL (numbers) AS n`, `numbers` a SELECT (DuckDB's
    SQL) of the numbers 0 .. __upto in a column n, __upto put in place of e. The rows are the same: b's with each n of
    0 .. e (none when e is below 0 or empty)."""
    if not isinstance(node, exp.Select) or not isinstance(where := node.args.get("where"), exp.Where):
        return node
    src, joins = node.args.get("from_"), node.args.get("joins") or []
    if not (src is not None and isinstance(src.this, exp.Table) and re.fullmatch(r"__n(_\d+)?", src.this.name.lower()) and len(joins) == 1
            and joins[0].args.get("kind") == "CROSS" and not joins[0].args.get("on") and isinstance(joins[0].this, exp.Subquery)):
        return node
    n = src.this.alias_or_name
    parts = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
    bound = next((p for p in parts if isinstance(p, exp.LTE) and isinstance(p.this, exp.Column) and p.this.table == n and p.this.name == "n"
                  and not any(c.table == n for c in find(p.expression, exp.Column))), None)
    if bound is None:
        return node
    lateral = sqlglot.parse_one(f"SELECT * FROM x CROSS JOIN LATERAL ({numbers}) AS {n}", read="duckdb").args["joins"][0]
    next(c for c in find(lateral, exp.Column) if c.name == "__upto").replace(bound.expression.copy())
    rest = [p for p in parts if p is not bound]
    node.set("from_", exp.From(this=joins[0].this.copy()))
    node.set("joins", [lateral])
    node.set("where", exp.Where(this=exp.and_(*rest)) if rest else None)
    return node


@on(exp.Select)
def _windows_outer(node: exp.Expr) -> exp.Expr:
    """`FROM r CROSS JOIN (the windows' keys) w` (Builder.window_keys) as `FROM w CROSS JOIN r`. A join hint (_hash_ctes)
    keeps every join of the statement in its written order, and the right side of a nested loop is computed again for
    each row of the left: the keys, read from the answer's rows that read every part, for each row of the fact (a test's
    five windowed measures by month and country, over 60 s), now the fact's rows for each key."""
    if not isinstance(node, exp.Select) or any(isinstance(e, exp.Star) for e in node.expressions):
        return node
    src, joins = node.args.get("from_"), node.args.get("joins") or []
    if src is None or len(joins) != 1 or joins[0].args.get("kind") != "CROSS" or joins[0].args.get("on") or joins[0].args.get("side"):
        return node
    w = joins[0].this
    if not (isinstance(w, exp.Subquery) and w.alias == "w"):
        return node
    node.set("from_", exp.From(this=w.copy()))
    node.set("joins", [exp.Join(this=src.this.copy(), kind="CROSS")])
    return node


def _unique_order(tree: exp.Expr) -> exp.Expr:
    """Each key once in an ORDER BY (T-SQL refuses a column named twice, error 169; a key again orders nothing more)."""
    for order in find(tree, exp.Order):
        if len(order.expressions) < 2:
            continue
        seen: set[exp.Expr] = set()
        keys = []
        for k in order.expressions:
            x = k.this if isinstance(k, exp.Ordered) else k
            if x not in seen:
                seen.add(x)
                keys.append(k)
        if len(keys) < len(order.expressions):
            order.set("expressions", keys)
    return tree


def _no_constant_order(tree: exp.Expr) -> exp.Expr:
    """A key of a select's ORDER BY that is a constant, or the name of a column of the select that is one, left out: it
    orders nothing, and T-SQL refuses it (error 408). A measure that cannot be computed is CAST(NULL AS FLOAT) (`sort`
    by arppu@last(1, fiscal_quarter) with `limit` and totals, 12 Dec 2026): sqlglot writes its NULLS LAST with the
    column's expression, a constant."""
    for select in find(tree, exp.Select):
        if not isinstance(order := select.args.get("order"), exp.Order):
            continue
        named = {p.alias: p.this for p in select.expressions if isinstance(p, exp.Alias)}
        keys = [k for k in order.expressions if not _constant_key(k, named)]
        if len(keys) < len(order.expressions):
            select.set("order", exp.Order(expressions=keys) if keys else None)
    return tree


def _constant_key(key: exp.Expr, named: dict[str, exp.Expr]) -> bool:
    """True when an ORDER BY key is a constant, or names a column of the select (`named`: alias -> expression) that is one."""
    x = _unparen(key.this if isinstance(key, exp.Ordered) else key)
    return _constant(named.get(x.name, x) if isinstance(x, exp.Column) and not x.table else x)


def _subquery_aliases(tree: exp.Expr) -> exp.Expr:
    """A name for each subquery read in a FROM or a JOIN without one (`FROM (SELECT ...) WHERE`), which T-SQL needs."""
    for n, q in enumerate([q for q in find(tree, exp.Subquery) if not q.alias and isinstance(q.parent, (exp.From, exp.Join))]):
        q.set("alias", exp.TableAlias(this=exp.to_identifier(f"__q{n}")))
    return tree


@on(exp.Join)
def _cross_apply(node: exp.Expr) -> exp.Expr:
    """CROSS JOIN LATERAL (numbers_to) as T-SQL's CROSS APPLY."""
    if isinstance(node, exp.Join) and isinstance(node.this, exp.Lateral) and node.args.get("kind") == "CROSS":
        node.set("kind", None)
        node.this.set("cross_apply", True)
    return node
