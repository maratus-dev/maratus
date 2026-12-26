"""SQL differences between databases.

The compiler writes one statement in DuckDB's SQL, using the helpers below for everything that is not plain standard SQL.
For another database the statement is translated by sqlglot, with a few rules of our own where sqlglot's translation is
not exact (ClickHouse's `quantile` is approximate; its LEFT JOIN fills unmatched rows with defaults instead of NULL).
This module holds DuckDB's dialect: what a database does well or wrongly, and how a statement is finished; the pieces of
SQL it writes are its base's (dialect_trees.py). The others are in modules of their own (dialect_postgres.py,
dialect_clickhouse.py, dialect_mssql.py, dialect_trino.py, dialect_oracle.py), imported at the end.
"""
from __future__ import annotations

import copy
import re
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, ClassVar, Literal, Self

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect

from .dialect_dates_of_text import parsed_once
from .dialect_functions import SHORT, Functions, Short, functions_written
from .dialect_names import short_name, short_names
from .dialect_parts import PartTable, parts_written
from .dialect_sketches import DUCKDB, Sketches
from .dialect_trees import STEADY, STEADY_PLACES, Trees
from .model import PLAIN, Calendar, Retail, Unit
from .model.zones import LOCAL
from .model.zones import UTC as UTC_ZONE
from .sqltree import Piece, duckdb_text, sql_type, text_around, tree_of
from .walks import find, rewritten

Name = Literal["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]


class DuckDB(Trees):
    """DuckDB's SQL, which the compiler writes; the base of the other dialects. A dialect's choices are the typed class
    attributes below (what the database does well or wrongly), its differences in SQL are the methods; a method that writes
    a piece of a statement as a tree is `<name>_t` (dialect_trees.py)."""
    name: ClassVar[Name] = "duckdb"
    write: ClassVar[str | type[_Dialect]] = "duckdb"     # the sqlglot dialect the statement is translated to

    functions: ClassVar[Functions | None] = None         # DuckDB's functions it has not or reads otherwise; None: DuckDB's own
    parts: ClassVar[PartTable | None] = None             # the parts of dates in this database's SQL; None: DuckDB's own

    cal: Calendar = PLAIN       # the model's calendar: the first day of a week, the fiscal year, the retail calendar (with_calendar)

    def with_calendar(self, cal: Calendar) -> Self:
        """The same dialect for a model with this calendar: its weeks, fiscal and retail periods in trunc and shift."""
        if cal == self.cal:
            return self
        out = copy.copy(self)
        out.cal = cal
        return out

    def _retail(self) -> Retail:
        assert self.cal.retail is not None, "a retail period of a model without a retail calendar"
        return self.cal.retail

    materialize_small: ClassVar[bool] = False   # a small CTE that must be computed once is MATERIALIZED (`once_t`), not inlined where it is read
    # an inner statement (the groups of a nested measure) reads the CTE `small` of the answer's statement; false: it writes its own
    outer_small: ClassVar[bool] = True
    # the inner statement of min_group reads the answer's CTEs of fact rows (statement_ctes.SharedRows): DuckDB 2.0.1
    # computed a breakdown wrong from two copies of a fact's rows that differ in their columns; the others keep their copies
    shared_rows: ClassVar[bool] = True
    # equal CTEs of the statement and its inner statements are written once (written_once.py): DuckDB computes such a CTE once.
    # ClickHouse and Trino compute one at each reading as before; the others are not measured
    writes_once: ClassVar[bool] = True
    # a table of groups takes a first or last value by first(value ORDER BY ...), a row a group, not by a window that sorts them all
    ordered_first: ClassVar[bool] = True
    # the CTE of an interval fact's rows read as states is MATERIALIZED (`held_once_t`): their ends are computed once per row.
    # Inlined, DuckDB pushes a condition on them down to the rows and computes them again there, on every row the bounds
    # of `period` keep (slower for a stock's average by month)
    materialize_held: ClassVar[bool] = True
    # the bootstrap's units numbered in the order of their hashes, the number read by the join to the replicates: a
    # database that evaluates a column where it is read (SQL Server's deferred Compute Scalar) computes the hashes in
    # the sort, once per unit, not again in each aggregate of each replicate (builder/bootstrap.py)
    sorted_once: ClassVar[bool] = False
    # a quantile of each replicate of the bootstrap from one sort of the rows cut into blocks (builder/blocks.py), not a sort per
    # replicate. Measured on DuckDB alone (docs/design/noise.md, step 30): the others keep the sort until they are measured
    sorted_blocks: ClassVar[bool] = True
    lookups_apart: ClassVar[bool] = False       # a subquery joined to rows by its key (a state in force, a dimension from a measure) as a CTE: see Builder.lookup
    # how the CTE of a fact's rows (not read as states) is written: "free" leaves it to the database (DuckDB and PostgreSQL
    # compute one read in several places once), "inline" makes it NOT MATERIALIZED, each reader computes it again with
    # its own conditions pushed into the scan (measured: see docs/design/other-databases.md)
    fact_rows: ClassVar[Literal["free", "inline"]] = "free"
    hash_same: ClassVar[bool] = False           # `same_t` written as two equalities a hash join can take, not IS NOT DISTINCT FROM
    setting: ClassVar[str | None] = None        # a setting turned on for each statement only (pg_duckdb's), then put back

    def numbers_to(self, n: str) -> str:
        """A join that gives each row before it the numbers 0 .. n (an expression over that row) as n.n; none when n is
        empty or negative. Here from the CTE __n of the statement (up to 99 999)."""
        return f"JOIN __n n ON n.n <= {n}"

    def numbers_of_each(self, n: str) -> str:
        """numbers_to for a snapshot, which spreads millions of rows over their days: DuckDB makes each row's numbers
        itself (its inequality join with __n took 21 s for a month of a million intervals, this 0.4 s); the other
        databases read them as numbers_to does."""
        if self.name != "duckdb":
            return self.numbers_to(n)
        return f"CROSS JOIN LATERAL (SELECT CAST(unnest(range(0, {n} + 1)) AS INTEGER) AS n) n"

    def sequence(self, upto: str) -> str:
        """A subquery of the whole numbers 1 .. upto in a column n (INTEGER); upto is an expression of one value (a
        scalar subquery), no rows when it is empty or below 1."""
        return f"(SELECT CAST(range AS INTEGER) AS n FROM range(1, coalesce({upto}, 0) + 1))"

    def values_upto(self, values: list[int], name: str, top: str) -> str:
        """SELECT of the numbers `values` that are at most `top` (an expression of one value, a scalar subquery), each as
        an INTEGER in the column `name`: the brackets of life a spine fills (Builder.steps_upto)."""
        return " UNION ALL ".join(f"SELECT CAST({a} AS INTEGER) AS {name} WHERE {a} <= {top}" for a in values)

    def numbers(self, digits: int) -> str | None:
        """A subquery of the numbers 0 .. 10^digits - 1 in a column n made by the database, or None: written in plain SQL."""
        return None

    # a recursion over the rows of a series (calcs_smooth.py) is a fold over an array of its values here, not a
    # recursive CTE: False on the databases whose recursive CTE runs it (DuckDB's runs a recursion step as a join)
    folds: ClassVar[bool] = False

    # how a hierarchy of any depth is walked (hierarchy.py). By a recursive CTE: with "distinct" rows in each step, or,
    # where a step takes no DISTINCT, with the "path" of nodes met; or in an "array". A plain walk doubles its rows at
    # every turn of a circle that holds a node with two parents: 2^50 of them in 100 steps
    walks: ClassVar[Literal["distinct", "path", "array"]] = "distinct"

    def array_of(self, value: str, order: str, after: int) -> str:
        """An aggregate: the values (DOUBLE, empty ones kept) of the rows whose `order` is above `after`, in its order;
        an empty array over none."""
        return f"coalesce(array_agg(CAST({value} AS DOUBLE) ORDER BY {order}) FILTER (WHERE {order} > {after}), CAST([] AS DOUBLE[]))"

    def fold(self, array: str, first: list[str], state: str, value: str, step: list[str]) -> str:
        """The state after folding the array into it, from `first`: `step` the next state's numbers as SQL over `state`
        (an array of them, read with item) and `value`, the next element."""
        return f"list_reduce({array}, lambda {state}, {value}: [{', '.join(step)}], [{', '.join(first)}])"

    sketches: ClassVar[Sketches] = DUCKDB       # which sketches the database has and how far each may be off
    # the database has an approximate distinct count (HyperLogLog): DuckDB's approx_count_distinct, ClickHouse's uniq
    # (sqlglot writes it so), pg_duckdb's approx_count_distinct; PostgreSQL has none built in (the hll extension is not
    # assumed), so a request that asks for one is counted exactly there, with a note
    approximates: bool = True
    exactly: str = ""                           # why it is not used where the database has one (of_version)
    # a table may have a sampling key of its own (ClickHouse's SAMPLE BY): a sampled request reads its granules only
    samples_by_key: ClassVar[bool] = False
    # the database compares text with its trailing spaces cut (ANSI padding: SQL Server in every collation), so a filter
    # on 'DE ' keeps 'DE' too: the answer says so (a note, the comparison left to the database)
    pads_text: ClassVar[bool] = False
    approximation: ClassVar[str] = "approx_count_distinct, HyperLogLog: a few percent off, more on small counts"

    stack_parts: ClassVar[bool] = False         # True: parts are stacked and grouped instead of joined on their keys
    inlines: ClassVar[bool] = False             # True: every reference to a CTE is planned again (the windows read no CTE they need not)
    counts_orphans: ClassVar[bool] = True       # a part's CTE read again for its orphan count computes nothing again (orphans.py)
    time_travel: ClassVar[bool] = True          # a table can be read as of a snapshot (a DuckLake catalog)
    one_scan: ClassVar[bool] = True             # total rows by GROUPING SETS with () (the grand total of no rows is a row)
    # the answers of a feature table's dates stacked as this database's statements, each a subquery (features.py); False:
    # stacked in DuckDB's SQL and translated as one statement (T-SQL has no WITH inside a subquery)
    stacks_finished: ClassVar[bool] = True
    truncs_apart: bool = False                  # DuckDB before 2.0 (of_version): its optimizer simplifies a comparison with date_trunc wrongly
    translates: bool = True                     # finish translates the statement; False: DuckDB's SQL, a part of a larger one (as_part)

    def as_part(self) -> Self:
        """The same dialect, its statements left in DuckDB's SQL: parts of a statement finished as a whole (stacks_finished)."""
        out = copy.copy(self)
        out.translates = False
        return out

    def of_version(self, version: str | None) -> Self:
        """The dialect of this version of DuckDB ("1.5.6", "v1.4.5"; None: not known, taken for the newest)."""
        if self.name != "duckdb" or version is None or (m := re.match(r"v?(\d+)\.", version)) is None or int(m[1]) >= 2:
            return self
        out = copy.copy(self)
        out.truncs_apart = True
        out.approximates, out.exactly = False, "DuckDB before 2.0 estimates a distinct count a tenth off, up to a half"     # 2.0: a few percent
        return out

    def inside(self) -> Self:
        """The dialect of the statements another one is written around (`around`): finished in this database's SQL, or
        parts in DuckDB's SQL where the whole is translated once (stacks_finished)."""
        return self if self.stacks_finished else self.as_part()

    def around(self, sql: Piece) -> str:
        """A statement written around the statements of `inside` (they are its text pieces), in this database's SQL."""
        return text_around(sql, self.write) if self.stacks_finished else self.finish(sql)

    def named(self, name: str) -> str:
        """The name a statement finished by this dialect gives a column it defines as `name` (cut when longer than
        max_name, as finish() cuts it): what the text written around finished statements reads it by."""
        if self.write == "duckdb" or not self.translates or not self.max_name:
            return name
        return short_name(name, self.max_name)

    def joined_outside(self, sql: str) -> str:
        """A statement written in this database's SQL around finished statements (a spine's answers joined to its
        entities): as it is; ClickHouse's LEFT JOIN made standard (NULL for an unmatched row, not 0 or '')."""
        return sql

    def at_version(self, table: str, snapshot: int) -> str:
        """The table as of a snapshot: DuckLake's `AT (VERSION => n)`, in a subquery so that it takes an alias as a table does."""
        return f"(SELECT * FROM {table} AT (VERSION => {int(snapshot)}))"

    # a funnel's furthest step per key by the database's own aggregate (funnel_level) when no key of the answer comes
    # from the start row: ClickHouse's windowFunnel, see ClickHouse
    window_funnel: ClassVar[bool] = False

    def funnel_level_t(self, window_s: int, t_: Piece, conds: list[Piece]) -> exp.Expr:
        """The furthest step of a key's rows, an aggregate: conds[0] a start, the rows of conds[1], conds[2], ... at or
        after one another, the last within window_s seconds of the start (where window_funnel)."""
        raise NotImplementedError(f"{self.name} has no aggregate of a funnel")

    rounds: ClassVar[bool] = False              # round(x, n) rewritten (_round): DuckDB rounds a half away from zero, so do the others
    steady_round: ClassVar[bool] = False        # steady(): through _round (a DOUBLE) rather than the database's own round (PostgreSQL)
    max_name: ClassVar[int | None] = None       # the longest identifier in bytes; a longer name the statement defines is shortened
    numeric: ClassVar[str] = "NUMERIC"          # the exact type _round goes through

    def comments(self, names: list[str]) -> str:
        """(name, comment) of the tables and views of these names where a plain name is read from (the current schema):
        one query for the days the rollups were built as of, instead of one per rollup."""
        where = f"database_name = current_database() AND schema_name = current_schema() AND {{}} IN ({_texts(names)})"
        return (f"SELECT table_name, comment FROM duckdb_tables() WHERE {where.format('table_name')} "
                f"UNION ALL SELECT view_name, comment FROM duckdb_views() WHERE {where.format('view_name')}")

    def comment_on(self, table: str, text: str) -> str:
        """The statement that sets a table's comment."""
        return f"COMMENT ON TABLE {table} IS {_texts([text])}"

    def unhinted(self, sql: str, error: Exception) -> str | None:
        """The statement to run in place of one the database made no plan for because of a hint written in it; None: the error stands."""
        return None

    def fetch(self, cur: Any) -> list[Any]:
        """The rows of a DB-API cursor that has run a statement, as the engine gives them: values this database cannot
        hold or reads in another type written back (SqlServer's lowest FLOAT, Oracle's DATE)."""
        return list(cur.fetchall())

    def texts(self, rows: list[Any]) -> list[Any]:
        """The rows as the database's client gives them, with a text as text (ClickHouse's FixedString comes as bytes)."""
        return rows

    def replace_as(self, what: Literal["VIEW", "TABLE"], name: str, sql: str, comment: str | None = None) -> list[str]:
        """The statements that re-create a view or a table of a statement in this database's SQL, with a comment."""
        out = [f'DROP {what} IF EXISTS "{name}"', f'CREATE {what} "{name}" AS {sql}']
        return out if comment is None else [*out, f'COMMENT ON {what} "{name}" IS {_texts([comment])}']

    def finish(self, sql: Piece) -> str:
        """The statement in this database's SQL, from DuckDB's as text or as a tree (sqltree.py), which it then owns."""
        with _deep():
            if self.write == "duckdb" or not self.translates:
                if self.truncs_apart and self.translates and not (isinstance(sql, str) and "date_trunc" not in sql.lower()):
                    sql = rewritten(tree_of(sql), _trunc_apart, exp.TimestampTrunc, exp.DateTrunc)
                text = duckdb_text(sql, copy=False)
                return parsed_once(text) if self.write == "duckdb" and self.translates else text
            # the statement parsed for this call, or the tree given (text pieces parsed in place, the rest never printed
            # and parsed again): every pass changes it in place (a copy per pass was a third of the time)
            tree = tree_of(sql)
            tree = tree if self.functions is None else functions_written(tree, self.functions, self.write)
            tree = tree if self.parts is None else parts_written(tree, self.parts, self.write)
            tree = rewritten(tree, self._times, exp.ToDays, exp.Anonymous, exp.Cast)
            tree = rewritten(tree, self._round, exp.Round) if self.rounds else tree
            tree = self._prepare(rewritten(tree, self._steady, exp.Anonymous))
            return (short_names(tree, self.max_name) if self.max_name else tree).sql(dialect=self.write, copy=False)

    def _times(self, node: exp.Expr) -> exp.Expr:
        """_interval, _utc, _local, _instant and _zones in one walk, as five walks one after the other write it: a node one rule
        replaces gets the others over the whole of it (the earlier ones would have seen its parts first; none of them
        matches a node another one writes, nor depends on what they did inside)."""
        rules = (self._interval, self._utc, self._local, self._instant, self._zones)
        for i, rule in enumerate(rules):
            out = rule(node)
            if out is not node:
                for other in rules[:i] + rules[i + 1:]:
                    out = rewritten(out, other, exp.ToDays, exp.Anonymous, exp.Cast)
                return out
        return node

    def _steady(self, node: exp.Expr) -> exp.Expr:
        """steady()'s mark as the database's round(x, STEADY_PLACES)."""
        if not (isinstance(node, exp.Anonymous) and node.name.lower() == STEADY and len(node.expressions) == 1):
            return node
        out = exp.Round(this=rewritten(node.expressions[0].copy(), self._steady, exp.Anonymous), decimals=exp.Literal.number(STEADY_PLACES))
        return self._round(out) if self.steady_round else out

    def _interval(self, node: exp.Expr) -> exp.Expr:
        """DuckDB's to_years(n), to_months(n), to_weeks(n), to_days(n) (in a model's SQL: `granted + to_months(duration)`),
        which sqlglot leaves as they are and the others do not have, as n units in this database's SQL."""
        name = "to_days" if isinstance(node, exp.ToDays) else node.name.lower() if isinstance(node, exp.Anonymous) else ""
        args = [node.this] if isinstance(node, exp.ToDays) else node.expressions
        if name not in INTERVAL_UNITS or len(args) != 1:
            return node
        return self.units(rewritten(args[0].copy(), self._interval, exp.ToDays, exp.Anonymous), INTERVAL_UNITS[name])

    def _local(self, node: exp.Expr) -> exp.Expr:
        """CAST(timezone('Z', CAST(x AS TIMESTAMPTZ)) AS TIMESTAMP), the engine's instant x as its wall-clock time in the
        zone Z (model/zones.py: local_time), in this database's SQL (local_time); Z a text, or SQL over the row (model/row_zones.py)."""
        if not (isinstance(node, exp.Cast) and node.to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ) and isinstance(at := node.this, exp.Anonymous)
                and at.name.lower() == LOCAL and len(at.expressions) == 2):
            return node
        zone, x = at.expressions
        if not (isinstance(x, exp.Cast) and x.to.is_type(exp.DType.TIMESTAMPTZ)):
            return node
        return self.local_time(x.this.copy(), zone.copy())

    def _utc(self, node: exp.Expr) -> exp.Expr:
        """utc_clock()'s SQL, CAST(timezone('UTC', timezone('Z', CAST(x AS TIMESTAMP))) AS TIMESTAMP), in this database's
        SQL (utc_of_local)."""
        if not (isinstance(node, exp.Cast) and node.to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ) and isinstance(utc := node.this, exp.Anonymous)
                and utc.name.lower() == LOCAL and len(utc.expressions) == 2 and isinstance(at := utc.expressions[1], exp.Anonymous)
                and at.name.lower() == LOCAL and len(at.expressions) == 2):
            return node
        (u, zone), x = (utc.expressions[0], at.expressions[0]), at.expressions[1]
        if not (isinstance(u, exp.Literal) and u.is_string and u.this == UTC_ZONE and isinstance(x, exp.Cast) and x.to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ)):
            return node
        return self.utc_of_local(x.this.copy(), zone.copy())

    zones_nest: ClassVar[bool] = True           # timezone(zone, x) takes a clock or an instant and gives the other, as DuckDB's

    def _zones(self, node: exp.Expr) -> exp.Expr:
        """timezone('B', timezone('A', x) + to_minutes(n)) of a model's SQL, the clock in B of a time on the clock in A, some time later: through the clock in UTC."""
        if self.zones_nest or not (isinstance(node, exp.Anonymous) and node.name.lower() == LOCAL and len(node.expressions) == 2):
            return node
        zone, x = node.expressions
        utc = self._in_utc(x)
        return node if utc is None else self.local_time(self.utc_instant(exp.cast(utc, sql_type("TIMESTAMP"))), zone.copy())

    def _in_utc(self, x: exp.Expr) -> exp.Expr | None:
        """The clock in UTC of an instant written timezone(zone, a clock), moved by intervals or not; None for anything else."""
        x = x.unnest()
        if isinstance(x, (exp.Add, exp.Sub)):
            return None if (of := self._in_utc(x.this)) is None else type(x)(this=exp.paren(of), expression=x.expression.copy())
        if not (isinstance(x, exp.Anonymous) and x.name.lower() == LOCAL and len(x.expressions) == 2) or self._in_utc(x.expressions[1]) is not None:
            return None
        return self.utc_of_local(exp.cast(x.expressions[1].copy(), sql_type("TIMESTAMP")), x.expressions[0].copy())

    def utc_instant(self, x: exp.Expr) -> exp.Expr:
        """The instant of a clock in UTC, for local_time."""
        return x

    def utc_of_local(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        """The wall-clock time x in the zone as the wall clock in UTC of the instant it names there, a timestamp without a
        zone. PostgreSQL has DuckDB's timezone(zone, x) of a timestamp (the instant) and timezone('UTC', instant)."""
        def tz(z: exp.Expr, v: exp.Expr) -> exp.Expr:
            return exp.Anonymous(this="timezone", expressions=[z, v])
        return exp.cast(tz(exp.Literal.string(UTC_ZONE), tz(zone, exp.cast(x, sql_type("TIMESTAMP")))), sql_type("TIMESTAMP"))

    def _instant(self, node: exp.Expr) -> exp.Expr:
        """instant()'s literal, TIMESTAMPTZ 'YYYY-MM-DD HH:MM:SS+00', in this database's SQL (instant_at)."""
        if not (isinstance(node, exp.Cast) and node.to.is_type(exp.DType.TIMESTAMPTZ) and isinstance(node.this, exp.Literal) and node.this.is_string
                and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\+00", node.this.this)):
            return node
        return self.instant_at(node.this.this[:-3])

    def instant_at(self, utc: str) -> exp.Expr:
        """The instant of the wall clock `utc` (YYYY-MM-DD HH:MM:SS) in UTC, a TIMESTAMP WITH TIME ZONE literal."""
        return exp.cast(exp.Literal.string(f"{utc}+00"), sql_type("TIMESTAMPTZ"))

    def local_time(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        """The instant x (a TIMESTAMP WITH TIME ZONE, a column) as the wall-clock time in the zone (an IANA name: a text, or a value of the row), a
        timestamp without a zone. PostgreSQL has DuckDB's timezone(zone, x)."""
        return exp.cast(exp.Anonymous(this="timezone", expressions=[zone, exp.cast(x, sql_type("TIMESTAMPTZ"))]), sql_type("TIMESTAMP"))

    def units(self, n: exp.Expr, unit: Unit | Short) -> exp.Expr:
        """n (an expression) units as an interval: n times an interval of one unit."""
        return exp.Paren(this=exp.Mul(this=exp.Paren(this=n), expression=exp.Interval(this=exp.Literal.string("1"), unit=exp.var(unit.upper()))))

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        """The tree before it is written in this database's SQL."""
        return tree

    def numeric_for(self, places: exp.Expr | None) -> str:
        """The exact type a double is rounded to `places` in (None: to a whole number)."""
        return self.numeric

    def _round(self, node: exp.Expr) -> exp.Expr:
        """round(x, n) as DuckDB has it: through an exact type and back to a double. PostgreSQL rounds to n places only a
        numeric, and rounds a half of a double to even; ClickHouse rounds a half of a float to even (2.5 -> 2), of a decimal
        away from zero, as DuckDB does."""
        if not isinstance(node, exp.Round):
            return node
        x = rewritten(node.this.copy(), self._round, exp.Round)   # the walk does not visit inside a node it replaced: round(round(a, 9) * 3, 5)
        n = node.args.get("decimals")
        exact = exp.Cast(this=x, to=sql_type(self.numeric_for(n), self.write))
        return exp.cast(exp.Round(this=exact, decimals=n.copy() if n is not None else None), sql_type("DOUBLE"))


def _trunc_apart(node: exp.Expr) -> exp.Expr:
    """date_trunc(unit, x) as coalesce(date_trunc(unit, x), x), the same value: DuckDB 1.4 and 1.5 turn a comparison of it with a day into one of x with the
    start or the end of a period, and wrongly (tests/test_duckdb_versions.py): in 1.4 `date_trunc('month', day) <= DATE '2026-04-28'` took 1 May too, in 1.5
    `date_trunc('week', day) <> DATE '2026-04-28'` a row without a day. Everywhere, not in a comparison alone: a filter around a subquery is put on the
    expression inside it. Not one whose value goes straight into another date_trunc (a retail month's): only that one's is compared."""
    around = node.parent
    written = isinstance(around, exp.Coalesce) and node.arg_key == "this" and around.expressions == [node.this]
    while isinstance(around, (exp.Cast, exp.Paren, exp.Add, exp.Sub)):
        around = around.parent
    if written or isinstance(around, (exp.TimestampTrunc, exp.DateTrunc)) or not find(node.this, exp.Column):      # the last: of a day written out, a constant
        return node
    node.set("this", rewritten(node.this, _trunc_apart, exp.TimestampTrunc, exp.DateTrunc))
    out: exp.Expr = exp.Coalesce(this=node.copy(), expressions=[node.this.copy()])
    return out


@contextmanager
def _deep() -> Iterator[None]:
    """Room for sqlglot's recursive parser and generator: a retail calendar's period nests some 50 expressions deep (the
    end of a retail month is the start of the month after the start), past Python's default limit of 1000 frames. Python
    3.11 and later call a Python function without the C stack, so the higher limit costs only memory."""
    global _DEEP_USERS, _DEEP_LIMIT
    with _DEEP_LOCK:                 # threads: the limit is the process's; the last one out puts it back
        if _DEEP_USERS == 0:
            _DEEP_LIMIT = sys.getrecursionlimit()
            sys.setrecursionlimit(max(_DEEP_LIMIT, 20_000))
        _DEEP_USERS += 1
    try:
        yield
    finally:
        with _DEEP_LOCK:
            _DEEP_USERS -= 1
            if _DEEP_USERS == 0:
                sys.setrecursionlimit(_DEEP_LIMIT)


_DEEP_LOCK = threading.Lock()
_DEEP_USERS, _DEEP_LIMIT = 0, 1000

INTERVAL_UNITS: dict[str, Unit | Short] = {"to_years": "year", "to_months": "month", "to_weeks": "week", "to_days": "day", **SHORT}


def _texts(values: list[str]) -> str:
    """Text literals, a quote doubled (the names of tables, a comment: from the model and the caller, not from a request)."""
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values)


from .dialect_clickhouse import ClickHouse  # the other databases, a module each: they extend DuckDB above, so they are imported after it
from .dialect_mssql import SqlServer
from .dialect_oracle import Oracle
from .dialect_postgres import PgDuckDB, Postgres
from .dialect_trino import Trino

DIALECTS: dict[str, type[DuckDB]] = {d.name: d for d in (DuckDB, Postgres, PgDuckDB, ClickHouse, SqlServer, Trino, Oracle)}
DialectLike = str | DuckDB | None          # what a caller passes: a name, an instance, or None for DuckDB


def dialect(value: DialectLike = None) -> DuckDB:
    """A dialect from its name, an instance, or None for DuckDB."""
    if value is None:
        return DuckDB()
    if isinstance(value, str):
        if value not in DIALECTS:
            raise ValueError(f"unknown dialect {value!r}: one of {', '.join(DIALECTS)}")
        return DIALECTS[value]()
    return value
