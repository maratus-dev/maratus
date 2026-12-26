"""SQL Server's SQL (2022 and later; the same reaches Azure SQL and Fabric's warehouse): the statement written for DuckDB,
translated by sqlglot's T-SQL, with the rules below where T-SQL differs in more than its words.

- A comparison is not a value: in a SELECT, an argument or another comparison it is `CASE WHEN p THEN 1 WHEN NOT (p)
  THEN 0 END` as a BIT (empty when p is unknown, as a boolean is).
- Dates move by DATEADD: `x + INTERVAL ...` and a number of days added to a date (dialect_mssql_dates.py).
- PERCENTILE_CONT is a window function only: a quantile per group is computed over the rows of the group as a window
  partitioned by the group's keys, then taken by the GROUP BY (all its rows hold the same value).
- AVG of integers is an integer in T-SQL, and POWER has the type of its base (POWER(0.6, 3) is 0.2): both computed as
  FLOAT, as DuckDB does (dialect_mssql_math.py). Integer division is written with `//` and translated by sqlglot; `/`
  divides as FLOAT. No product aggregate: exp(sum(ln(x))), as on PostgreSQL.
- No WITH inside a subquery: sqlglot moves an inner statement's CTEs up to the statement's own WITH (named apart first);
  the answers of a feature table are stacked in DuckDB's SQL and translated as one statement (`stacks_finished`).
- No MATERIALIZED for a CTE; every reference to one is planned again (the database inlines it, as ClickHouse does).
"""
from __future__ import annotations

import math
import re
import sys
from collections.abc import Callable, Sequence
from typing import Any, ClassVar, Literal

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect
from sqlglot.dialects.tsql import TSQL as _TSQL

from . import sqltree as t
from .dialect import DuckDB, Name, _texts
from .dialect_dates_of_text import STYLES
from .dialect_functions import MSSQL as MSSQL_FUNCTIONS
from .dialect_functions import Short, try_cast
from .dialect_mssql_dates import _date_offsets, _dateadd, _moments, _named_functions, _texts_of
from .dialect_mssql_math import _float_avg, _float_power, _signed
from .dialect_mssql_plans import (
    _cases_joined,
    _cross_apply,
    _days_applied,
    _edges_as_windows,
    _hash_ctes,
    _marks_joined,
    _no_constant_order,
    _no_materialized,
    _percentile_window,
    _sample_joined,
    _subquery_aliases,
    _unique_order,
    _windows_outer,
)
from .dialect_mssql_zones import windows_zone
from .dialect_names import unique_ctes
from .dialect_parts_tables import MSSQL as MSSQL_PARTS
from .dialect_sketches import SQL_SERVER
from .dialect_trees import Standard
from .model import Unit
from .sqltree import Piece, recursive, sql_type
from .walks import bottom_up, find, on, rewritten

HINT = re.compile(r"'(?:[^']|'')*'|(?<=\bINNER |.\bLEFT |.\bFULL )HASH (?=JOIN\b)")       # a join hint, no text
LOWEST = -sys.float_info.max     # minus infinity, which FLOAT cannot hold: the lowest FLOAT, read back as minus infinity


class _TSQLSQL(_TSQL):
    """sqlglot's T-SQL with the statistical aggregates under T-SQL's names, the approximate distinct count, and md5 as
    text."""

    class Generator(_TSQL.Generator):  # type: ignore[misc, valid-type]  # sqlglot declares a dialect's Generator as an attribute; its dialects extend it so
        TRANSFORMS = {  # noqa: RUF012 — the way sqlglot dialects are extended
            **_TSQL.Generator.TRANSFORMS,
            exp.StrToTime: lambda self, e: (f"CONVERT(DATETIME2, {self.sql(e, 'this')}, {style})" if (style := STYLES.get(e.text("format"))) is not None
                                            else self.function_fallback_sql(e)),
            exp.TryCast: lambda self, e: try_cast("mssql", e, self.sql(e, "this"), self.sql(e, "to")),
            exp.Stddev: lambda self, e: self.func("STDEV", e.this),
            exp.StddevSamp: lambda self, e: self.func("STDEV", e.this),
            exp.StddevPop: lambda self, e: self.func("STDEVP", e.this),
            exp.Variance: lambda self, e: self.func("VAR", e.this),
            exp.VariancePop: lambda self, e: self.func("VARP", e.this),
            exp.ApproxDistinct: lambda self, e: self.func("APPROX_COUNT_DISTINCT", e.this),
            exp.ApproxQuantile: lambda self, e: f"APPROX_PERCENTILE_CONT({self.sql(e, 'quantile')}) WITHIN GROUP (ORDER BY {self.sql(e, 'this')})",
            exp.MD5: lambda self, e: _md5(self.sql(e.this.this if isinstance(e.this, exp.Cast) else e.this)),
        }
        # DuckDB's VARCHAR (a text of any length) as NVARCHAR(MAX), not VARCHAR(MAX): a VARCHAR holds only the letters of the
        # code page of the database's collation, so text cast to it loses the others ('Москва' and 'Казань' both '??????': a
        # value counted once a day, a values search)
        TYPE_MAPPING = {**_TSQL.Generator.TYPE_MAPPING, exp.DType.TEXT: "NVARCHAR(MAX)"}  # noqa: RUF012 — as TRANSFORMS

        def literal_sql(self, expression: exp.Literal) -> str:
            # a text beyond ASCII as N'...' (NVARCHAR): a plain '...' is read in the code page of the database's collation,
            # where a letter it lacks is '?' (Москва is ??????, which then matches a value ?????? and not Москва). ASCII is
            # the same in every code page: left plain, so a VARCHAR column is not converted to compare with it
            out: str = super().literal_sql(expression)
            return "N" + out if expression.is_string and not expression.this.isascii() else out

        def national_sql(self, expression: exp.National, prefix: str = "N") -> str:
            return prefix + str(super().literal_sql(exp.Literal.string(expression.name)))


def _md5(x: str) -> str:
    """md5 as DuckDB's: 32 lower-case hex digits of the UTF-8 bytes of the text (a sample's hash, `hash8`). HASHBYTES
    hashes the bytes of a VARCHAR in its collation's code page: UTF-8 in a _UTF8 collation (SQL Server 2019 and later),
    from the value as NVARCHAR, which holds any text; CONVERT style 2 writes the bytes as hex without 0x."""
    text = f"CAST(CAST({x} AS NVARCHAR(MAX)) COLLATE Latin1_General_100_BIN2_UTF8 AS VARCHAR(MAX))"
    return f"LOWER(CONVERT(VARCHAR(32), HASHBYTES('MD5', {text}), 2))"


class SqlServer(DuckDB):
    name: ClassVar[Name] = "mssql"
    shared_rows: ClassVar[bool] = False
    writes_once: ClassVar[bool] = False
    ordered_first: ClassVar[bool] = False
    sorted_blocks: ClassVar[bool] = False
    walks = "path"               # a recursive step takes no DISTINCT
    write: ClassVar[str | type[_Dialect]] = _TSQLSQL
    functions = MSSQL_FUNCTIONS
    zones_nest = False
    parts = MSSQL_PARTS
    one_scan = False                # GROUPING SETS' () over no rows is no row in SQL Server (a row in SQL): totals stacked
    counts_orphans = False          # a CTE is inlined at each reference: a part read again for its orphan count scans the fact again
    time_travel = False             # temporal tables keep old rows, but of tables declared so; not a snapshot of any table
    rounds = True                   # round(x, n) as DuckDB computes it (_round)
    pads_text = True                # 'DE' = 'DE ' in every collation (ANSI padding): a note PADDED says so
    max_name = 128                  # sysname: 128 characters (bytes of UTF-8 are at least as many)
    # T-SQL has no MATERIALIZED for a CTE: SQL Server inlines every CTE, and joined by nested loops a CTE is computed
    # again for every row of the other side. Joins to a CTE on an equality are hash joins (_hash_ctes): a trim in a life
    # window (arpu@D7@no_whales by cohort month) took 43 s of CPU and 5.9 M logical reads, with them 0.09 s and 7 250.
    # A join hint keeps the joins in their written order: the windows' keys are put first (_windows_outer).
    # bench/choices.py mssql hash_ctes=false
    hash_ctes = True
    # the answer's keys (a UNION of the parts') joined to each part on IS NOT DISTINCT FROM take the hint too where no
    # select above the join filters on a value (dialect_mssql_hash._values_kept); with a `having` they do not (8622).
    # Without it, SQL Server computed a part again for each key: a nested measure (a median) and a measure of no rows by
    # cohort retail month, life bracket and hour of the account with totals and subtotals, past 120 s on the test data
    # (bench/choices.py mssql union_keys_hashed=false --only bracket)
    union_keys_hashed = True
    # a sample's cut joined from the sampled keys by a hash join (_sample_joined), not a semi-join SQL Server ran as a
    # nested loop that hashed every entity again for each row of the fact: 56 s -> 0.1 s on a request of the
    # differential test (bench/choices.py mssql sample_joined=false --only sample)
    sample_joined = True
    # the entities a trim leaves out, read in a CASE of an inner statement by entity, joined by a hash join
    # (_cases_joined), not an IN SQL Server ran as a nested loop that computed the trim again for every customer
    # (bench/choices.py mssql cases_joined=false --only "trimmed measure")
    cases_joined = True
    # a trim's edges per group of the answer's keys as windows over the scores (_edges_as_windows), not a join on IS NOT
    # DISTINCT FROM that SQL Server ran as a nested loop, computing the scores again for each row
    # (bench/choices.py mssql edges_as_windows=false --only "trimmed measure")
    edges_as_windows = True
    # a fact's last day of data (its watermark) read in a condition as a CTE joined once (_marks_joined), not a scalar
    # subquery SQL Server computed again for each row (bench/choices.py mssql marks_joined=false --only watermark)
    marks_joined = True
    # the brackets of life a spine fills as one list of VALUES under one condition (values_upto), not a SELECT per
    # bracket each with the scalar subquery of the largest one found, computed again for every key crossed with them
    values_listed = True
    # one thread per statement (OPTION (MAXDOP 1)): a statement inlines every CTE into hundreds of operators, and a
    # parallel plan asks a memory grant for each one at every degree of parallelism: 2.3 GB, over the server's limit
    # (error 8657), for a request on the test data that runs in 0.8 s on one thread. False on a server with memory to spare.
    serial = True
    materialize_small = True
    materialize_held = True
    # the bootstrap's hashes kept by a sort: 50 replicates of revenue by month on the test data, 13.5 s without it, 0.25 s with it
    sorted_once = True
    lookups_apart = True
    sketches = SQL_SERVER
    approximation = "APPROX_COUNT_DISTINCT, HyperLogLog: within 2 % of the exact count with 97 % probability"
    stacks_finished = False         # T-SQL has no WITH inside a subquery: a feature table's answers translated as one statement

    def fetch(self, cur: Any) -> list[Any]:
        # FLOAT holds no infinity: the bin below the first edge, minus infinity elsewhere, is the lowest FLOAT here (_lowest)
        rows = list(cur.fetchall())
        if not any(v == LOWEST for r in rows for v in r if isinstance(v, float)):
            return rows
        return [tuple(-math.inf if isinstance(v, float) and v == LOWEST else v for v in r) for r in rows]

    def _trunc_t(self, grain: Standard, x: Piece) -> exp.Expr:
        if grain == "week":            # DATETRUNC(WEEK, x) starts a week on the server's DATEFIRST (Sunday in English); ISO_WEEK on Monday
            return t.cast(t.func("__datetrunc_iso_week", x), "DATE")
        return super()._trunc_t(grain, x)

    def day_before_t(self, x: Piece) -> exp.Expr:
        return t.cast(t.minus(x, t.interval(1, "day")), "DATE")

    def at_minutes_t(self, day: Piece, minutes: int) -> exp.Expr:
        """DATEADD adds no minutes to a DATE (error 9810): its midnight first, as on Trino."""
        return t.plus(t.cast(day, "TIMESTAMP"), t.interval(minutes, "minute"))

    def clock_t(self, day: Piece, minutes: Piece) -> exp.Expr:
        # no product of a number and an interval: DATEADD(MINUTE, n, x)
        return t.plus(t.cast(day, "TIMESTAMP"), t.interval_expr(minutes, "minute"))

    def minutes_before_t(self, x: Piece, minutes: int) -> exp.Expr:
        """... and takes none from one (a state's `from` that is a DATE, read at a time of day): a DATETIME2 first."""
        return t.minus(t.cast(x, "TIMESTAMP"), t.interval(minutes, "minute"))

    def moment_t(self, x: Piece) -> exp.Expr:
        return t.func("__moment", x)

    def seconds_t(self, later: Piece, earlier: Piece) -> exp.Expr:
        # DATEDIFF counts in an INT: 68 years of seconds at most; DATEDIFF_BIG in a BIGINT
        return t.func("__datediff_big_second", t.cast(earlier, "TIMESTAMP"), t.cast(later, "TIMESTAMP"))

    def sequence(self, upto: str) -> str:
        # GENERATE_SERIES counts down when the stop is below the start, unless the step says 1
        return f"(SELECT CAST(value AS INTEGER) AS n FROM generate_series(1, coalesce({upto}, 0), 1))"

    def values_upto(self, values: list[int], name: str, top: str) -> str:
        # a nested measure (a median over its inner statement) by cohort month, life bracket and hour of the account:
        # the scalar subquery of each bracket, which reads the answer's rows, computed again for every pair of the
        # other keys, 33 s on the test data; 0.45 s with one (bench/choices.py mssql values_listed=false --only bracket)
        if not self.values_listed:
            return super().values_upto(values, name, top)
        return f"SELECT CAST(v.n AS INTEGER) AS {name} FROM (VALUES {', '.join(f'({a})' for a in values)}) AS v(n) WHERE v.n <= {top}"

    def numbers_to(self, n: str) -> str:
        # joined on n.n <= n, the 100 000 numbers of __n are made again at every reference (a CTE is inlined here):
        # generated for each row (CROSS APPLY), as on PostgreSQL
        return f"CROSS JOIN LATERAL (SELECT value AS n FROM generate_series(0, CAST({n} AS INTEGER), 1)) AS n"

    def numbers(self, digits: int) -> str | None:
        return f"(SELECT value AS n FROM generate_series(0, {10 ** digits - 1}, 1))"

    def product_over_t(self, x: Piece, over: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
        return t.exp_(over(t.agg("sum", t.ln(x))))          # no product aggregate (LOG and EXP in T-SQL), as on PostgreSQL

    def units(self, n: exp.Expr, unit: Unit | Short) -> exp.Expr:
        return exp.Interval(this=n, unit=exp.var(unit.upper()))

    def unhinted(self, sql: str, error: Exception) -> str | None:
        """Error 8622: a side of a hash join is held to one value deeper than _hashable follows, and the hint leaves no plan. Nothing was read; the same
        statement without the hints has a plan, if a slower one."""
        if "8622" not in str(error):
            return None
        return HINT.sub(lambda m: m[0] if m[0][0] == "'" else "", sql)

    def comments(self, names: list[str]) -> str:
        return ("SELECT o.name, CAST(p.value AS NVARCHAR(4000)) FROM sys.objects o JOIN sys.extended_properties p ON p.major_id = o.object_id "
                f"AND p.minor_id = 0 AND p.class = 1 AND p.name = 'MS_Description' WHERE o.schema_id = SCHEMA_ID() AND o.name IN "
                f"({', '.join('N' + _texts([n]) for n in names)})")       # names are NVARCHAR: N'...', whatever the collation

    def finish(self, sql: Piece) -> str:
        deep = recursive(sql)                 # before finish takes the tree over
        out = super().finish(sql)
        # a recursive CTE (the smoothing of a series, calcs_smooth.py) stops after 100 steps unless the statement says
        options = [*(["MAXDOP 1"] if self.serial else []), *(["MAXRECURSION 0"] if deep else [])]
        return out + f" OPTION ({', '.join(options)})" if options and self.translates else out

    def replace_as(self, what: Literal["VIEW", "TABLE"], name: str, sql: str, comment: str | None = None) -> list[str]:
        # no CREATE TABLE ... AS: SELECT ... INTO, in the first SELECT of the statement. A view has no order of its own
        # (T-SQL refuses ORDER BY in one) and no query hints
        tree = sqlglot.parse_one(sql, read=self.write)
        if what == "VIEW":
            tree.set("order", None)
            tree.set("options", None)
            body = f"CREATE VIEW {_bracket(name)} AS {tree.sql(dialect=self.write)}"
        else:
            first = tree
            while isinstance(first, exp.SetOperation):
                first = first.this
            assert isinstance(first, exp.Select), f"not a SELECT: {sql}"
            first.set("into", exp.Into(this=exp.to_table(_bracket(name), dialect=self.write)))
            body = tree.sql(dialect=self.write)
        out = [f"DROP {what} IF EXISTS {_bracket(name)}", body]
        return out if comment is None else [*out, self._property(what, name, comment)]

    def _property(self, what: Literal["VIEW", "TABLE"], name: str, text: str) -> str:
        """The statement that sets the description (MS_Description, where SQL Server keeps a comment) of a table or a
        view of the current schema, dropping the one it has."""
        where = f"@level0type = N'SCHEMA', @level0name = @s, @level1type = N'{what}', @level1name = N{_texts([name])}"
        return (f"DECLARE @s sysname = SCHEMA_NAME(); IF EXISTS (SELECT 1 FROM sys.extended_properties WHERE class = 1 "
                f"AND major_id = OBJECT_ID(N{_texts([name])}) AND minor_id = 0 AND name = N'MS_Description') "
                f"EXEC sp_dropextendedproperty @name = N'MS_Description', {where}; "
                f"EXEC sp_addextendedproperty @name = N'MS_Description', @value = N{_texts([text])}, {where}")

    def comment_on(self, table: str, text: str) -> str:
        return self._property("TABLE", table, text)

    def instant_at(self, utc: str) -> exp.Expr:
        return exp.Cast(this=exp.Literal.string(f"{utc} +00:00"), to=sql_type("DATETIMEOFFSET", "tsql"))

    def local_time(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # AT TIME ZONE takes the names of Windows' zones (dialect_mssql_zones.py); a DATETIMEOFFSET at the zone, then
        # without its offset: the wall clock there
        instant = exp.Cast(this=x, to=sql_type("DATETIMEOFFSET", "tsql"))
        return exp.Cast(this=exp.AtTimeZone(this=instant, zone=windows_zone(zone)), to=sql_type("DATETIME2(6)", "tsql"))

    def utc_of_local(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # AT TIME ZONE of a DATETIME2 reads its wall clock in the (Windows) zone; again at 'UTC', without the offset
        wall = exp.Cast(this=x, to=sql_type("DATETIME2(6)", "tsql"))
        instant = exp.AtTimeZone(this=wall, zone=windows_zone(zone))
        return exp.Cast(this=exp.AtTimeZone(this=instant, zone=exp.Literal.string("UTC")), to=sql_type("DATETIME2(6)", "tsql"))

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        tree = _subquery_aliases(unique_ctes(tree))        # sqlglot moves the WITH of an inner statement up to the outer one: names apart first
        tree = _hash_ctes(tree, self.union_keys_hashed) if self.hash_ctes else tree
        plans = [r for r, wanted in ((_sample_joined, self.sample_joined), (_cases_joined, self.cases_joined), (_edges_as_windows, self.edges_as_windows)) if wanted]
        tree = bottom_up(tree, [
            *plans, _moments, _no_materialized, _days_applied, _windows_outer, _cross_apply, _lowest, _dateadd, _named_functions, _texts_of,
            _float_avg, _float_power, _quantiles_as_windows, _subqueries_in_aggregates, *((_marks_joined,) if self.marks_joined else ()),
            _predicate_values, _value_conditions, _no_inner_order, _group_ordinals, _ordered_row_number, _window_nulls_last, _date_offsets, _quoted])
        return _no_constant_order(_unique_order(_order_nulls_last(tree)))

    def _round(self, node: exp.Expr) -> exp.Expr:
        # as DuckDB computes it: x times 10^n rounded half away from zero, over 10^n, in FLOAT. T-SQL's ROUND rounds the
        # exact binary value, which x times 10^n may round up to a half (DuckDB's), and an integer's type stays an integer
        if not isinstance(node, exp.Round):
            return node
        x = rewritten(node.this.copy(), self._round, exp.Round)
        n = node.args.get("decimals")
        ten = exp.cast(exp.Literal.number(10), sql_type("DOUBLE"))
        m = exp.Pow(this=ten, expression=n.copy()) if n is not None else exp.cast(exp.Literal.number(1), sql_type("DOUBLE"))
        v = exp.Paren(this=exp.Mul(this=exp.Paren(this=x), expression=m))
        half = exp.Mul(this=exp.func("sign", v), expression=exp.func("floor", exp.Add(this=exp.func("abs", v.copy()), expression=exp.Literal.number(0.5))))
        return exp.Paren(this=exp.Div(this=half, expression=m.copy()))


def _bracket(name: str) -> str:
    """A name of T-SQL in brackets, a closing bracket in it doubled."""
    return "[" + name.replace("]", "]]") + "]"


@on(exp.Select)
def _quantiles_as_windows(node: exp.Expr) -> exp.Expr:
    """A SELECT whose aggregates include PERCENTILE_CONT (sqlglot's PercentileCont, from quantile_cont), which T-SQL has
    as a window function only: each quantile is a window over the rows of the same keys, a column added to the rows
    (_computed_in_source), which the GROUP BY then takes as max()."""
    if not isinstance(node, exp.Select):
        return node
    found = [p for p in find(node, exp.PercentileCont) if p.parent_select is node and not p.find_ancestor(exp.Window)]
    if not found:
        return node
    group = node.args.get("group")
    assert not group or not any(group.args.get(k) for k in ("grouping_sets", "rollup", "cube")), "a quantile with GROUPING SETS"
    keys = [k.copy() for k in group.expressions] if group else []
    columns = []
    for j, p in enumerate(found):
        columns.append((f"__pc{j}", _percentile_window(p, keys)))
        p.replace(exp.Max(this=exp.to_identifier(f"__pc{j}")))
    return _computed_in_source(node, columns)


@on(exp.Select)
def _subqueries_in_aggregates(node: exp.Expr) -> exp.Expr:
    """An aggregate of an expression holding a subquery (sum(amount * (SELECT rate ...))), which T-SQL refuses: the
    expression is a column added to the rows (_computed_in_source), and the aggregate takes the column."""
    if not isinstance(node, exp.Select):
        return node
    found = [a for a in find(node, exp.AggFunc) if a.parent_select is node and isinstance(a.this, exp.Expr)
             and any(q.parent_select is node for q in find(a.this, exp.Subquery))]
    if not found:
        return node
    columns = []
    for j, a in enumerate(found):
        name = f"__sq{j}"
        if isinstance(a.this, exp.Distinct) and len(a.this.expressions) == 1:      # count(DISTINCT x): the word stays with the aggregate
            columns.append((name, a.this.expressions[0].copy()))
            a.this.set("expressions", [exp.to_identifier(name)])
        else:
            columns.append((name, a.this.copy()))
            a.set("this", exp.to_identifier(name))
    return _computed_in_source(node, columns)


def _computed_in_source(node: exp.Select, columns: Sequence[tuple[str, exp.Expr]]) -> exp.Select:
    """The SELECT reading its FROM (one table or subquery) as a subquery of the same alias, with its WHERE, that adds
    these columns to its rows; the columns are read as `alias.name`."""
    source = node.args.get("from_")
    assert source is not None, f"a column computed without a FROM: {node.sql('duckdb')}"
    if node.args.get("joins"):
        return _computed_in_joined(node, columns)
    table = source.this
    alias = table.alias_or_name
    inner = exp.select(exp.Column(this=exp.Star(), table=exp.to_identifier(alias))).from_(table.copy())
    if where := node.args.get("where"):
        inner.set("where", where.copy())
        node.set("where", None)
    for name, e in columns:
        inner = inner.select(exp.alias_(e, name))
    for ident in find(node, exp.Identifier):     # the bare names put in place of the computed expressions above
        if ident.name in dict(columns) and isinstance(ident.parent, exp.Expr) and not isinstance(ident.parent, (exp.Column, exp.Alias, exp.TableAlias)):
            ident.replace(exp.column(ident.name, alias))
    node.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias)))))
    return node


def _computed_in_joined(node: exp.Select, columns: Sequence[tuple[str, exp.Expr]]) -> exp.Select:
    """As _computed_in_source, for a FROM with joins: the joined rows, with their WHERE, are a subquery `__s` that has
    every column the SELECT reads (each under a name of its own: the tables may have names alike) and these columns."""
    clauses = ("from_", "joins", "where")
    names: dict[tuple[str, str], str] = {}
    reads = [c for k, v in node.args.items() if k not in clauses for x in (v if isinstance(v, list) else [v]) if isinstance(x, exp.Expr)
             for c in find(x, exp.Column) if c.parent_select is node and not isinstance(c.this, exp.Star)]
    for e in node.expressions:          # a column read as it is keeps its name in the answer
        if isinstance(e, exp.Column):
            e.replace(exp.alias_(e.copy(), e.name))
    inner = exp.select(*(exp.alias_(exp.column(n, t or None), names.setdefault((t, n), f"__v{len(names)}"))
                         for t, n in dict.fromkeys((c.table, c.name) for c in reads))).from_(node.args["from_"].this.copy())
    inner.set("joins", [j.copy() for j in node.args["joins"]])
    if where := node.args.get("where"):
        inner.set("where", where.copy())
    for name, e in columns:
        inner = inner.select(exp.alias_(e, name))
    for c in [c for k, v in node.args.items() if k not in clauses for x in (v if isinstance(v, list) else [v]) if isinstance(x, exp.Expr)
              for c in find(x, exp.Column) if c.parent_select is node and not isinstance(c.this, exp.Star)]:
        c.replace(exp.column(names[(c.table, c.name)], "__s"))
    for ident in find(node, exp.Identifier):
        if ident.name in dict(columns) and isinstance(ident.parent, exp.Expr) and not isinstance(ident.parent, (exp.Column, exp.Alias, exp.TableAlias)):
            ident.replace(exp.column(ident.name, "__s"))
    for k in clauses:
        node.set(k, None)
    node.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier("__s")))))
    return node


BOOLEAN_CONTEXT = (exp.Where, exp.Having, exp.If, exp.And, exp.Or, exp.Not, exp.Join, exp.Qualify, exp.Paren)


@on(exp.Predicate, exp.Escape, exp.Boolean, exp.And, exp.Or, exp.Not)
def _predicate_values(node: exp.Expr) -> exp.Expr:
    """A comparison (or a boolean literal) where a value stands, as a BIT: CASE WHEN p THEN 1 WHEN NOT (p) THEN 0 END."""
    if not isinstance(node, (exp.Predicate, exp.Escape, exp.Boolean, exp.And, exp.Or, exp.Not)) or _in_boolean_context(node):
        return node
    if isinstance(node, exp.Boolean):
        return exp.cast(exp.Literal.number(1 if node.this else 0), sql_type("BIT"))
    if (signed := _signed(node)) is not None:
        return exp.cast(signed, sql_type("BIT"))
    p = node.copy()
    case = exp.Case(ifs=[exp.If(this=p, true=exp.Literal.number(1)), exp.If(this=exp.Not(this=exp.Paren(this=p.copy())), true=exp.Literal.number(0))])
    return exp.cast(case, sql_type("BIT"))


def _value_conditions(node: exp.Expr) -> exp.Expr:
    """A value where a condition stands (a BIT column, coalesce(a = b, false) OR ...) as `x = 1`."""
    if isinstance(node, (exp.Predicate, exp.Escape, exp.Boolean, exp.And, exp.Or, exp.Not, exp.Paren, exp.Exists)) or not _in_boolean_context(node):
        return node
    return exp.EQ(this=node.copy(), expression=exp.Literal.number(1))


def _in_boolean_context(node: exp.Expr) -> bool:
    parent = node.parent
    while isinstance(parent, exp.Paren):
        node, parent = parent, parent.parent
    if parent is None:
        return False
    if isinstance(parent, exp.If):          # a condition of CASE WHEN; a value compared in a simple CASE x WHEN v
        return node is parent.this and not (isinstance(parent.parent, exp.Case) and parent.parent.this is not None)
    if isinstance(parent, exp.Join):
        return node is parent.args.get("on")
    return isinstance(parent, BOOLEAN_CONTEXT) or isinstance(parent, exp.Escape) and node is parent.this      # x LIKE p ESCAPE '!'


@on(exp.Query)
def _no_inner_order(node: exp.Expr) -> exp.Expr:
    """No ORDER BY in a subquery or a CTE without TOP (T-SQL refuses it; an inner statement has no order of its own)."""
    if isinstance(node, exp.Query) and node.parent is not None and node.args.get("order") and not node.args.get("limit") and not node.args.get("offset"):
        node.set("order", None)
    return node


@on(exp.Window)
def _ordered_row_number(node: exp.Expr) -> exp.Expr:
    """ROW_NUMBER() OVER (...) with an ORDER BY, which T-SQL requires: of nothing, when the statement gives none."""
    if isinstance(node, exp.Window) and isinstance(node.this, exp.RowNumber) and not node.args.get("order"):
        node.set("order", exp.Order(expressions=[exp.Ordered(this=exp.Subquery(this=exp.select(exp.Null())), nulls_first=True)]))
    return node


# T-SQL's reserved keywords (Microsoft's "Reserved Keywords (Transact-SQL)"), which a name must be in brackets to be
RESERVED = frozenset((
    "add", "all", "alter", "and", "any", "as", "asc", "authorization", "backup", "begin", "between", "break", "browse", "bulk", "by", "cascade", "case",
    "check", "checkpoint", "close", "clustered", "coalesce", "collate", "column", "commit", "compute", "constraint", "contains", "containstable",
    "continue", "convert", "create", "cross", "current", "current_date", "current_time", "current_timestamp", "current_user", "cursor", "database",
    "dbcc", "deallocate", "declare", "default", "delete", "deny", "desc", "disk", "distinct", "distributed", "double", "drop", "dump", "else", "end",
    "errlvl", "escape", "except", "exec", "execute", "exists", "exit", "external", "fetch", "file", "fillfactor", "for", "foreign", "freetext",
    "freetexttable", "from", "full", "function", "goto", "grant", "group", "having", "holdlock", "identity", "identity_insert", "identitycol", "if", "in",
    "index", "inner", "insert", "intersect", "into", "is", "join", "key", "kill", "left", "like", "lineno", "load", "merge", "national", "nocheck",
    "nonclustered", "not", "null", "nullif", "of", "off", "offsets", "on", "open", "opendatasource", "openquery", "openrowset", "openxml", "option", "or",
    "order", "outer", "over", "percent", "pivot", "plan", "precision", "primary", "print", "proc", "procedure", "public", "raiserror", "read", "readtext",
    "reconfigure", "references", "replication", "restore", "restrict", "return", "revert", "revoke", "right", "rollback", "rowcount", "rowguidcol",
    "rule", "save", "schema", "securityaudit", "select", "semantickeyphrasetable", "semanticsimilaritydetailstable", "semanticsimilaritytable",
    "session_user", "set", "setuser", "shutdown", "some", "statistics", "system_user", "table", "tablesample", "textsize", "then", "to", "top", "tran",
    "transaction", "trigger", "truncate", "try_convert", "tsequal", "union", "unique", "unpivot", "update", "updatetext", "use", "user", "values",
    "varying", "view", "waitfor", "when", "where", "while", "with", "within", "writetext",
))


@on(exp.Identifier)
def _quoted(node: exp.Expr) -> exp.Expr:
    """A name T-SQL reserves (a model's column called plan, key or user) in brackets."""
    if isinstance(node, exp.Identifier) and not node.quoted and node.name.lower() in RESERVED:
        node.set("quoted", True)
    return node


def _order_nulls_last(tree: exp.Expr) -> exp.Expr:
    """The statement's ascending ORDER BY with empty values last, as DuckDB orders: first by whether the value is empty,
    in a subquery of one value. Written plainly (sqlglot's CASE WHEN x IS NULL ...), T-SQL refuses it as a constant
    (error 408) where x is a NULL of no type the plan folds in (a fact without an entity, read row by row)."""
    if not (isinstance(tree, exp.Select) and (order := tree.args.get("order"))) or tree.args.get("group") or tree.args.get("distinct"):
        return tree
    named = {p.alias: p.this for p in tree.expressions if isinstance(p, exp.Alias)}
    keys: list[exp.Expr] = []
    for o in order.expressions:
        x = o.this
        value = named.get(x.name, x) if isinstance(x, exp.Column) and not x.table else x
        if o.args.get("desc") or o.args.get("nulls_first") or not isinstance(x, exp.Column) or value.find(exp.AggFunc, exp.Window):
            keys.append(o)
            continue
        empty = exp.Case(ifs=[exp.If(this=exp.Is(this=value.copy(), expression=exp.Null()), true=exp.Literal.number(1))], default=exp.Literal.number(0))
        keys += [exp.Ordered(this=exp.Subquery(this=exp.select(empty)), nulls_first=True), exp.Ordered(this=x.copy(), nulls_first=True)]
    tree.set("order", exp.Order(expressions=keys))
    return tree


@on(exp.Cast)
def _lowest(node: exp.Expr) -> exp.Expr:
    """CAST('-Infinity' AS DOUBLE) (the bin below the first edge) as the lowest FLOAT, which `fetch` gives back as minus
    infinity; T-SQL's FLOAT holds no infinity ("Error converting data type varchar to float")."""
    if isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal) and node.this.is_string and node.this.this.lower() in ("-infinity", "-inf"):
        return exp.cast(exp.Literal.number(repr(LOWEST)), sql_type("DOUBLE"))
    return node


@on(exp.Window)
def _window_nulls_last(node: exp.Expr) -> exp.Expr:
    """An ascending order of a window with empty values last, as DuckDB orders: first by whether the value is empty.
    T-SQL puts them first and has no NULLS LAST; sqlglot writes this order for a query's ORDER BY but not for a
    window of an aggregate (a running sum). In a subquery of one value, as the statement's ORDER BY: written plainly, T-SQL
    folds it where the column is a constant NULL (the only row is the total of a measure with no link) and refuses the
    whole number as an index of the order (error 5308; until 10 Dec 2026)."""
    if not (isinstance(node, exp.Window) and (order := node.args.get("order"))):
        return node
    keys: list[exp.Expr] = []
    for o in order.expressions:
        if isinstance(o, exp.Ordered) and not o.args.get("desc") and not o.args.get("nulls_first") and not isinstance(o.this, (exp.Literal, exp.Subquery)):
            empty = exp.Case(ifs=[exp.If(this=exp.Is(this=o.this.copy(), expression=exp.Null()), true=exp.Literal.number(1))], default=exp.Literal.number(0))
            keys += [exp.Ordered(this=exp.Subquery(this=exp.select(empty)), nulls_first=True), exp.Ordered(this=o.this.copy(), nulls_first=True)]
        else:
            keys.append(o.copy())
    node.set("order", exp.Order(expressions=keys))
    return node


@on(exp.Select)
def _group_ordinals(node: exp.Expr) -> exp.Expr:
    """GROUP BY 1 (a hand-written control's SQL) as the expression of that column: T-SQL groups by expressions only."""
    if isinstance(node, exp.Select) and (group := node.args.get("group")):
        for k in group.expressions:
            if isinstance(k, exp.Literal) and not k.is_string and k.this.isdigit() and 0 < int(k.this) <= len(node.expressions):
                column = node.expressions[int(k.this) - 1]
                k.replace((column.this if isinstance(column, exp.Alias) else column).copy())
    return node


