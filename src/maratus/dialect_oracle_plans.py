"""The rules of Oracle's statement that shape its plan (dialect_oracle.py holds the others): the hints on CTEs and on the
windows' keys, `ROWNUM >= 1` in a CTE read more than once, and the numbers as a hierarchical query, the days of the calendar
generated for each row. Also `_inside`, which runs a rule inside the node it has made."""
from __future__ import annotations

from functools import cache

import sqlglot
from sqlglot import exp

from .dialect_mssql_plans import days_generated
from .dialect_names import reads_itself
from .sqltree import sql_type
from .walks import Rule, find, kinds_of, on, rewritten


def _unpushed(tree: exp.Expr) -> exp.Expr:
    """Every CTE read more than once (not hinted INLINE) with `ROWNUM >= 1` in its WHERE: Oracle computes such a CTE once
    into a temporary table (TEMP TABLE TRANSFORMATION) and pushes its readers' filters into the query that fills it, and
    some hard parses (Oracle AI Database 26ai Free, 23.26.4) pushed one reader's filter as if every reader had it: a
    share's part filter (`channel IN ('paid')`) into the rows its whole reads, and the share was 1.0; the rows without an
    entity (`customer_id IS NULL`) into the rows of every entity, and a month's revenue 0 (docs/design/oracle.md, Wrong
    answers). A query block that reads ROWNUM takes no filter from outside it, so the temporary table holds the CTE's
    rows as written and each reader filters them; the CTE stays computed once. No bug number found in public sources."""
    names: dict[str, int] = {}
    for tab in find(tree, exp.Table):
        if not tab.args.get("db"):
            names[tab.name] = names.get(tab.name, 0) + 1
    for cte in find(tree, exp.CTE):
        if names.get(cte.alias, 0) < 2 or reads_itself(cte):     # a recursive CTE is its two members, nothing around them
            continue
        body = cte.this
        hint = body.args.get("hint") if isinstance(body, exp.Select) else None
        if isinstance(hint, exp.Hint) and any(h.name.upper() == "INLINE" for h in hint.expressions):
            continue
        kept = exp.GTE(this=exp.Pseudocolumn(this=exp.to_identifier("ROWNUM")), expression=exp.Literal.number(1))
        if isinstance(body, exp.Select):
            body.where(kept, copy=False)
        else:       # a UNION: its rows in a view that reads ROWNUM
            cte.set("this", exp.select(exp.Star()).from_(exp.Subquery(this=body, alias=exp.TableAlias(this=exp.to_identifier("u")))).where(kept))
    return tree


@cache
def _inside(rule: Rule) -> Rule:
    """The rule on a node, then on what is inside the node it put in its place (`rewritten` does not go inside it)."""
    @on(*kinds_of(rule))
    def go(node: exp.Expr) -> exp.Expr:
        new = rule(node)
        if new is not node:
            for child in list(new.iter_expressions()):
                child.replace(rewritten(child, go))     # the new node's own: changed in place
        return new
    return go


SEQUENCE = "__oracle_sequence"    # a table of the numbers 1 .. n, in the DuckDB SQL of the statement, until _sequence writes it


@on(exp.Select)
def _days_lateral(node: exp.Expr) -> exp.Expr:
    """`FROM __n n CROSS JOIN b WHERE n.n <= e` (the days of the pieces of the calendar, Builder.segments) as the numbers
    0 .. e generated for b's row in a LATERAL subquery, as SQL Server's CROSS APPLY (dialect_mssql_plans.days_generated).
    Oracle merged the pieces' view into the statement that reads them and crossed the 100 000 numbers with every row of
    the state before the cut on n: the days of subscriptions by a dimension from a measure next to a median, 48 s on the
    test data."""
    return days_generated(node, f"SELECT s.n - 1 AS n FROM {SEQUENCE}(__upto + 1) AS s(n)")


@on(exp.CTE)
def _numbers_cte(node: exp.Expr) -> exp.Expr:
    """The statement's CTE __n of the numbers 0 .. 99 999 (states read on days), written as ten rows crossed with
    themselves five times, as the rows of a hierarchical query: Oracle estimated the crossed rows badly with statistics
    and made each subscription's days from all of them (24 s on the test data, 0.4 s without statistics)."""
    if not (isinstance(node, exp.CTE) and node.alias == "__n"):
        return node
    node.set("this", sqlglot.parse_one(f"SELECT s.n - 1 AS n FROM {SEQUENCE}(100000) AS s(n)", read="duckdb"))
    return node


@on(exp.Table)
def _sequence(node: exp.Expr) -> exp.Expr:
    """__oracle_sequence(n) AS s(n) -> (SELECT LEVEL AS n FROM DUAL WHERE LEVEL <= n CONNECT BY LEVEL <= n): the numbers
    1 .. n, none when n is empty or below 1 (a hierarchical query gives its first row whatever CONNECT BY says: WHERE
    takes it away)."""
    if not (isinstance(node, exp.Table) and isinstance(node.this, exp.Anonymous) and node.this.name == SEQUENCE):
        return node
    upto = node.this.expressions[0]
    level = exp.Pseudocolumn(this=exp.to_identifier("LEVEL"))
    inner = exp.select(exp.cast(level, sql_type("INT")).as_("n")).from_("DUAL").where(exp.LTE(this=level.copy(), expression=upto.copy()))
    inner.set("connect", exp.Connect(connect=exp.LTE(this=level.copy(), expression=upto.copy())))
    return exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(node.alias or "s")))


@on(exp.Subquery)
def _keys_apart(node: exp.Expr) -> exp.Expr:
    """The calendar keys a window reads, `(SELECT DISTINCT g.k1 AS k1 FROM g) w` (Builder.window_keys), with the hint
    NO_MERGE: Oracle merged the view into the window's join (the rows of a fact crossed with the keys, a GROUP BY per
    key and entity) and computed the answer's rows, g, again for each row of the fact: windows of a fiscal quarter by
    day with subtotals past 600 s on the test data."""
    if not (isinstance(node, exp.Subquery) and node.alias == "w" and isinstance(s := node.this, exp.Select) and s.args.get("distinct")
            and not s.args.get("joins") and not s.args.get("where") and s.args.get("hint") is None
            and isinstance(f := s.args.get("from_"), exp.From) and isinstance(t := f.this, exp.Table) and t.alias_or_name == "g"):
        return node
    s.set("hint", exp.Hint(expressions=[exp.var("NO_MERGE")]))
    return node


@on(exp.CTE)
def _materialized(node: exp.Expr) -> exp.Expr:
    """A CTE written MATERIALIZED (NOT MATERIALIZED) as Oracle's hint MATERIALIZE (INLINE) in its SELECT: Oracle has no
    such keyword."""
    if not (isinstance(node, exp.CTE) and node.args.get("materialized") is not None):
        return node
    hint = "MATERIALIZE" if node.args["materialized"] else "INLINE"
    node.set("materialized", None)
    if isinstance(node.this, exp.Select):
        node.this.set("hint", exp.Hint(expressions=[exp.var(hint)]))
    return node
