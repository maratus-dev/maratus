"""PostgreSQL's SQL and pg_duckdb's (PostgreSQL with DuckDB inside it): the statement written for DuckDB, translated by
sqlglot's `postgres`, with the rules below (dialect.py holds DuckDB's SQL, which these extend, and ClickHouse's)."""
from __future__ import annotations

import copy
import re
from collections.abc import Callable
from dataclasses import replace
from typing import ClassVar, Self

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect

from . import sqltree as t
from .dialect import DuckDB, Name, _texts
from .dialect_functions import PG_DUCKDB as PG_DUCKDB_FUNCTIONS
from .dialect_functions import POSTGRES as POSTGRES_FUNCTIONS
from .dialect_parts_tables import PG_DUCKDB as PG_DUCKDB_PARTS
from .dialect_parts_tables import POSTGRES as POSTGRES_PARTS
from .dialect_postgres_plans import apart, first_rows
from .dialect_sketches import PG_DUCKDB, POSTGRES
from .sqltree import Piece, sql_type
from .walks import on, rewritten


class Postgres(DuckDB):
    name: ClassVar[Name] = "postgres"
    shared_rows: ClassVar[bool] = False
    writes_once: ClassVar[bool] = False
    ordered_first: ClassVar[bool] = False
    sorted_blocks: ClassVar[bool] = False
    write: ClassVar[str | type[_Dialect]] = "postgres"
    functions = POSTGRES_FUNCTIONS
    parts = POSTGRES_PARTS
    time_travel = False             # PostgreSQL keeps no old versions of a table to read; pg_duckdb reads PostgreSQL's tables
    rounds = True
    steady_round = True     # round(x, n) is NUMERIC's only: steady() through _round, a DOUBLE (a sum of integers too)
    sketches = POSTGRES
    approximates = False            # no approximate distinct count built in: counted exactly
    numeric = "NUMERIC"             # no precision: exact at any size (read back as DuckDB's DECIMAL it would be DECIMAL(18, 3))

    # the entities a trim leaves out: read once, PostgreSQL inlines the CTE and its plan, misjudging the rows of the fact,
    # computes the quantile again for every row of the fact (a nested loop): over 30 s on the test data, 1.9 s with it
    materialize_small = True
    # NAMEDATALEN - 1: PostgreSQL cuts a longer name to its first 63 bytes, so two measures alike up to there were one
    # column ("ambiguous"); pg_duckdb's answer comes back through PostgreSQL too
    max_name = 63
    # materialize_held as on DuckDB: the shop's subscriptions scaled to 18 318 rows over six years, best of 3, distinct
    # subscribers by day 6.0 -> 4.5 s (pg_duckdb 2.75 -> 2.33 s); counts and sums by day and month, and the requests of
    # the differential test that read states, the same with and without it
    # PostgreSQL takes the rows of a fact under a condition on a computed value for 1 when they are thousands, and nests
    # loops over what it joins to them: a state in force, a dimension from a measure, the pieces of the calendar (`once`,
    # 100 000 numbers each time) were computed again for every row. Each a CTE of its own, computed once: on the test
    # data three requests of the differential test went from 46 s, over 60 s and 35 s to 0.02 s, 0.11 s and 0.05 s
    lookups_apart = True

    plans: ClassVar[bool] = True            # the statement written for PostgreSQL's planner (dialect_postgres_plans.py)

    def of_version(self, version: str | None) -> Self:
        """The dialect of this version of PostgreSQL ("15.8", "15"; None: not known, taken for the newest)."""
        if self.name != "postgres" or version is None or (m := re.match(r"(\d+)", version)) is None or int(m[1]) >= 16:
            return self
        out = copy.copy(self)
        out.functions = replace(self.functions, asks_valid=False)        # type: ignore[misc]
        return out

    def letters_t(self, x: Piece) -> exp.Expr:
        return t.cast(x, "VARCHAR")

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        tree = rewritten(rewritten(tree, _pg_weekday), _text_starts)
        return apart(first_rows(tree)) if self.plans else tree

    def comments(self, names: list[str]) -> str:
        return (f"SELECT c.relname, obj_description(c.oid, 'pg_class') FROM pg_catalog.pg_class c "
                f"WHERE c.relname IN ({_texts(names)}) AND c.relkind IN ('r', 'v', 'm', 'p', 'f') AND pg_catalog.pg_table_is_visible(c.oid)")

    # PostgreSQL joins on IS NOT DISTINCT FROM only by a nested loop, every row of one side against every row of the
    # other: the answer's keys joined to each part's (3 090 sellers of a marketplace: 15 M comparisons, 3.5-5.7 s -> 1.6-2.5 s)
    hash_same = True

    def numbers_to(self, n: str) -> str:
        # joined on n.n <= n, PostgreSQL reads all 100 000 numbers of __n for every row (a nested loop; no index on a
        # CTE): count_distinct over days by month, test data, 26 s; generated for each row, 0.1 s
        return f"CROSS JOIN LATERAL generate_series(0, {n}) AS n(n)"

    def sequence(self, upto: str) -> str:
        return f"(SELECT CAST(s.n AS INTEGER) AS n FROM generate_series(1, {upto}) AS s(n))"

    def product_over_t(self, x: Piece, over: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
        return t.exp_(over(t.agg("sum", t.ln(x))))          # no product aggregate; its ln and exp are the C library's, off by a few units in the last place


MAX_DIGITS = 38       # of a DECIMAL in DuckDB


class PgDuckDB(Postgres):
    """PostgreSQL with the pg_duckdb extension: the same statement, executed by DuckDB inside PostgreSQL."""
    name: ClassVar[Name] = "pg_duckdb"
    functions = PG_DUCKDB_FUNCTIONS
    parts = PG_DUCKDB_PARTS
    numeric = "NUMERIC(38, 18)"     # DuckDB runs it and reads a numeric without precision as DECIMAL(18, 3): 20 digits and 18 places
    setting = "duckdb.force_execution"

    def numeric_for(self, places: exp.Expr | None) -> str:
        # DuckDB makes a DECIMAL of a double by x * 10^scale in doubles: with 18 places 11557.5 is 11557.4999999999996 and rounds to 11557 (half of all
        # halves above ten thousand did). Nine places more than asked: exact for halves up to billions, and finer than what is rounded
        n = int(places.name) if isinstance(places, exp.Literal) and places.name.isdigit() else 0 if places is None else 9
        return f"NUMERIC(38, {min(n + 9, 18)})"
    # DuckDB plans these joins well (0.09-0.19 s before and after on the requests above); and pg_duckdb 1.2.2 fails
    # ("Invalid Filter: (__internal_tablefilter_selectivity_optional(#0) OR ...)") when a MATERIALIZED CTE is read in
    # two places under filters, as a dimension from a measure in a request with totals
    lookups_apart = False
    plans = False
    sketches = PG_DUCKDB
    approximates = True             # DuckDB's approx_count_distinct, which pg_duckdb declares in PostgreSQL

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        # PostgreSQL's parts of dates first (pg_duckdb parses the statement as PostgreSQL does); sqlglot writes DuckDB's
        # approx_count_distinct as APPROX_DISTINCT for PostgreSQL, a function it has not
        tree = rewritten(super()._prepare(rewritten(rewritten(tree, _no_div), _duckdb_names)), _approx_distinct)
        return _limit_outside(rewritten(rewritten(tree, _in_apart), _below_zero))

    hash_same = False               # DuckDB hashes IS NOT DISTINCT FROM

    def numbers_to(self, n: str) -> str:
        # DuckDB's generate_series gives BIGINT and DuckDB adds only an INTEGER to a DATE: `date + n.n` failed to plan,
        # and pg_duckdb ran the statement on PostgreSQL instead (every count over days), or failed where only DuckDB
        # can run it (approx_count_distinct; until 10 Dec 2026). A cast to INTEGER does not help: PostgreSQL drops it
        # (its generate_series of integers is INTEGER already). DuckDB's join on the numbers of __n, which are INTEGER.
        return DuckDB.numbers_to(self, n)

    def plus_t(self, x: Piece, days: Piece) -> exp.Expr:
        # the same for a number of days that is a difference of dates (PostgreSQL's INTEGER, DuckDB's BIGINT): the cast
        # to INTEGER is dropped by PostgreSQL, a cast through BIGINT is not (a shift by retail years)
        return t.cast(t.plus(x, t.cast(t.cast(days, "BIGINT"), "INTEGER")), "DATE")


def _limit_outside(tree: exp.Expr) -> exp.Expr:
    """Each `WITH ... SELECT ... [ORDER BY k] LIMIT n` of the statement (the whole statement, or the breakdown under its
    total rows) as `SELECT * FROM (WITH ... SELECT ... [ORDER BY k]) AS __t [ORDER BY k] LIMIT n`.

    DuckDB copies a CTE that is read in two places into each reader when a LIMIT is on the query it serves (its
    optimizer cte_inlining: `ContainsLimit` of the query side), and the copy of pg_duckdb's scan of a PostgreSQL table
    looks its function up by name, which pg_duckdb 1.2.2 does not register: "Table Function with name
    pgduckdb_postgres_scan does not exist", and pg_duckdb ran the statement on PostgreSQL or failed (the first window
    of aov with `limit: 1`; any request with `limit` whose statement reads a CTE twice). With the LIMIT outside the
    WITH, the CTEs are planned as without it. The ORDER BY moves outside with the LIMIT, by the answer's names: a key
    that is a column of the answer by its name (the engine orders by the answer's names) or one of its expressions is
    that column; any other (the rows behind a cell, ordered by their entity, which they may not show) is carried out as
    a column `__o<i>` of the inner select, which the outer one does not list."""
    return rewritten(tree, _limit_out)


@on(exp.Select)
def _limit_out(node: exp.Expr) -> exp.Expr:
    if not isinstance(node, exp.Select) or node.args.get("limit") is None or node.args.get("with_") is None or node.args.get("offset") is not None:
        return node
    names = [e.alias_or_name for e in node.expressions]
    order = node.args.get("order")
    if not all(names) or len(set(names)) < len(names) or "*" in names or not (order is None or isinstance(order, exp.Order)):
        return node
    inner = node.copy()
    inner.set("limit", None)
    inner.set("order", None)
    keys: list[exp.Ordered] = []
    hidden = False
    for i, k in enumerate(order.expressions if order is not None else []):
        if not isinstance(k, exp.Ordered):
            return node
        if (name := _outside(k.this, node, names)) is None:
            if node.args.get("distinct") is not None:      # a column more would change the rows DISTINCT keeps
                return node
            name, hidden = f"__o{i}", True
            inner.select(exp.alias_(k.this.copy(), name, quoted=True), copy=False)
        key = k.copy()
        key.set("this", exp.column(name, quoted=True))
        keys.append(key)
    listed: list[exp.Expr] = [exp.column(n, quoted=True) for n in names] if hidden else [exp.Star()]
    outer = exp.select(*listed).from_(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier("__t"))))
    if keys:
        outer.set("order", exp.Order(expressions=keys))
    outer.set("limit", node.args["limit"].copy())
    return outer


def _outside(key: exp.Expr, select: exp.Select, names: list[str]) -> str | None:
    """The answer's column an ORDER BY key of `select` names: its name, or the same expression as one of its columns."""
    if isinstance(key, exp.Column) and not key.table and key.name in names:
        return key.name
    return next((n for e, n in zip(select.expressions, names) if (e.this if isinstance(e, exp.Alias) else e) == key), None)


@on(exp.IntDiv)
def _no_div(node: exp.Expr) -> exp.Expr:
    """a // b without div(), which DuckDB has not; empty where b is 0."""
    if not isinstance(node, exp.IntDiv):
        return node
    a, b = rewritten(node.this.copy(), _no_div), rewritten(node.expression.copy(), _no_div)
    b = b if isinstance(b.unnest(), exp.Literal) else exp.Nullif(this=b, expression=exp.Literal.number(0))
    whole = exp.Div(this=exp.cast(exp.paren(a), sql_type("DOUBLE")), expression=b if isinstance(b, (exp.Literal, exp.Nullif)) else exp.paren(b))
    return exp.cast(exp.Anonymous(this="TRUNC", expressions=[whole]), sql_type("BIGINT"))


@on(exp.ApproxDistinct)
def _approx_distinct(node: exp.Expr) -> exp.Expr:
    return exp.Anonymous(this="approx_count_distinct", expressions=[node.this]) if isinstance(node, exp.ApproxDistinct) else node


@on(exp.In)
def _in_apart(node: exp.Expr) -> exp.Expr:
    """`x IN (a, b)` as `(x = a OR x = b)`, the same with an empty x or value: pg_duckdb 1.2.2 fails ("Invalid Filter:
    __internal_tablefilter_optional ...") when a CTE read twice is filtered by IN lists in both readers."""
    if not isinstance(node, exp.In) or not node.expressions:
        return node
    return exp.paren(exp.or_(*(exp.EQ(this=node.this.copy(), expression=v.copy()) for v in node.expressions), copy=False), copy=False)


@on(exp.Neg)
def _below_zero(node: exp.Expr) -> exp.Expr:
    """-1.64485 as CAST(-1.64485 AS NUMERIC(6, 5)), the type DuckDB gives the literal: PostgreSQL makes one constant of the sign and
    the number and hands it on as '-1.64485'::numeric, which DuckDB reads as a DECIMAL(18, 3): -1.645, and -0.00012 is 0. With an
    exponent, or more digits than a DECIMAL has, a DOUBLE as in DuckDB."""
    x = node.this.unnest() if isinstance(node, exp.Neg) else None
    if not isinstance(x, exp.Literal) or x.is_string or x.this.isdigit():
        return node
    whole, _, places = x.this.partition(".")
    digits = len(whole.lstrip("0")) + len(places)
    if not (whole + places).isdigit() or digits > MAX_DIGITS:
        return exp.cast(exp.Literal.string(f"-{x.this}"), sql_type("DOUBLE"))
    return exp.cast(exp.Neg(this=x.copy()), f"DECIMAL({max(digits, 1)}, {len(places)})")


@on(exp.TimeToStr)
def _duckdb_names(node: exp.Expr) -> exp.Expr:
    """strftime as DuckDB's strftime, which pg_duckdb declares in PostgreSQL: PostgreSQL's
    TO_CHAR is no function of DuckDB, which failed to plan the statement, and pg_duckdb ran it on PostgreSQL instead
    (its notice; the test backend fails on it)."""
    if isinstance(node, exp.TimeToStr) and isinstance(f := node.args.get("format"), exp.Literal):
        return exp.Anonymous(this="strftime", expressions=[node.this, f.copy()])
    return node


@on(exp.StartsWith)
def _text_starts(node: exp.Expr) -> exp.Expr:
    """starts_with() of a text: PostgreSQL has none of an enum (a status), whose values are read as texts."""
    if isinstance(node, exp.StartsWith) and not isinstance(node.this.unnest(), (exp.Cast, exp.Literal)):
        return exp.StartsWith(this=exp.cast(node.this, sql_type("VARCHAR")), expression=node.expression)
    return node


@on(exp.TimeToStr)
def _pg_weekday(node: exp.Expr) -> exp.Expr:
    """strftime's %u (ISO day of the week, Monday 1) is written ID: sqlglot writes D, Sunday 1."""
    if isinstance(node, exp.TimeToStr) and isinstance(f := node.args.get("format"), exp.Literal) and "%u" in f.this:
        return exp.TimeToStr(this=node.this, format=exp.Literal.string(f.this.replace("%u", "ID")))
    return node
