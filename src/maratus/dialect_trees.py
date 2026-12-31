"""The pieces of SQL a dialect writes, as trees (docs/design/sql-tree.md): each `<name>_t` builds the tree sqlglot's
parser makes of the piece's DuckDB SQL, for this database (a subclass overrides it where its SQL differs).
`tests/test_dialect_trees.py` holds each to that SQL in every dialect.

Two kinds:

- expressions (a date's period, a shift, an equality where empty equals empty, an aggregate) are built node by node
  from sqltree.py's functions;
- shapes, a whole subquery or a join of the database's own functions (`sequence`, `numbers_to`, `values_upto`, a fold
  of an array): the SQL of the method without the `_t`, written with holes for its pieces, parsed once per text
  (`shaped`) and filled with them. Each database writes such a shape its own way, and a caller only puts it in a FROM
  or a JOIN.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, ClassVar, Literal, assert_never

from sqlglot import exp

from . import sqltree as t
from .dialect_days_bounds import Bound, bound_of, least_of
from .dialect_sketches import MIN_VALUES, Sketches
from .expressions import parsed
from .model import Calendar, Retail, Unit
from .model.zones import UTC as UTC_ZONE
from .sqltree import Piece

if TYPE_CHECKING:
    from sqlglot.dialects.dialect import Dialect as _Dialect

Standard = Literal["day", "week", "month", "quarter", "year"]     # the periods every database truncates to (date_trunc)
SqlType = Literal["DOUBLE", "BIGINT", "INTEGER", "DATE", "TIMESTAMP", "VARCHAR"]   # the type of an empty key (null_of)

STEADY_PLACES = 6        # decimal places of a value that may come from adding floats, read in two places (steady, trims' scores)
STEADY = "__steady"      # steady()'s mark in DuckDB's SQL, written as the database's round by finish
INSTANT = "%Y-%m-%d %H:%M:%S"   # an instant's wall clock in UTC in instant()'s literal
HOLE = "__hole"          # a hole of a shape's text (`shaped`): __hole0, __hole1, ...


def holes(n: int) -> list[str]:
    """The names of n holes, to write a shape's text with (`shaped`)."""
    return [f"{HOLE}{i}" for i in range(n)]


def shaped(sql: str, *pieces: Piece) -> exp.Expr:
    """The tree of a shape's DuckDB text written with holes (`holes(len(pieces))`), each hole filled with its piece (a
    hole written twice gets a copy). The text is parsed once per process; a piece is never printed or parsed here."""
    out = _shape(sql).copy()
    seen: set[int] = set()
    for c in list(out.find_all(exp.Column)):
        if c.table or not (m := _HOLE.fullmatch(c.name)):
            continue
        i = int(m.group(1))
        piece = t.piece(pieces[i]) if i not in seen else t.fresh(pieces[i])
        if c is out:        # the text is one hole (`where: "{big}"`): the root has no parent to replace it in
            out = piece
        else:
            c.replace(piece)
        seen.add(i)
    return out


def shaped_join(sql: str, *pieces: Piece) -> exp.Join:
    """A JOIN clause's text with holes (`shaped`), as the Join node a SELECT takes (`Select.join`)."""
    select = shaped(f"SELECT * FROM {HOLE}_from {sql}", *pieces)
    joins = select.args.get("joins") or []
    assert len(joins) == 1, f"not one join: {sql}"
    out: exp.Join = joins[0].pop()
    return out


def query_of(tree: exp.Expr) -> exp.Expr:
    """The query of a shape written in parentheses, `(SELECT ...)`, without them: a caller puts it in FROM with an alias
    (sqltree.subquery) or names it (sqltree.cte)."""
    if isinstance(tree, exp.Subquery) and not tree.alias:
        inner: exp.Expr = tree.this
        return inner.pop()
    return tree


_HOLE = re.compile(re.escape(HOLE) + r"(\d+)")


@lru_cache(maxsize=1024)
def _shape(sql: str) -> exp.Expr:
    return parsed(sql)


def _names(x: exp.Expr) -> bool:
    """Whether x is a CASE that gives texts it writes, or nothing."""
    if not isinstance(x, exp.Case):
        return False
    given = [w.args["true"] for w in x.args["ifs"]] + ([x.args["default"]] if x.args.get("default") is not None else [])
    return all(isinstance(v, exp.Null) or isinstance(v, exp.Literal) and v.is_string for v in given)


class Trees:
    """The pieces of SQL a dialect writes (see the module's docstring); mixed into DuckDB, overridden by the other dialects."""
    if TYPE_CHECKING:       # DuckDB's attributes and its shapes' texts that the methods read
        cal: Calendar
        write: ClassVar[str | type[_Dialect]]
        hash_same: ClassVar[bool]
        name: ClassVar[str]
        sketches: ClassVar[Sketches]
        approximates: bool
        materialize_small: ClassVar[bool]
        materialize_held: ClassVar[bool]
        fact_rows: ClassVar[Literal["free", "inline"]]

        def _retail(self) -> Retail: ...
        def numbers_to(self, n: str) -> str: ...
        def numbers_of_each(self, n: str) -> str: ...
        def sequence(self, upto: str) -> str: ...
        def values_upto(self, values: list[int], name: str, top: str) -> str: ...
        def numbers(self, digits: int) -> str | None: ...
        def array_of(self, value: str, order: str, after: int) -> str: ...
        def fold(self, array: str, first: list[str], state: str, value: str, step: list[str]) -> str: ...

    # ---- literals of dates and moments
    def date_t(self, d: dt.date) -> exp.Expr:
        return t.lit(d)

    def as_date_t(self, x: Piece) -> exp.Expr:
        return t.cast(x, "DATE")

    def instant_t(self, ts: dt.datetime) -> exp.Expr:
        """An instant (in UTC, to the second) as DuckDB's literal of a TIMESTAMP WITH TIME ZONE; each database writes it
        its own way (instant_at)."""
        return t.cast(t.lit(f"{ts.astimezone(dt.UTC).strftime(INSTANT)}+00"), "TIMESTAMPTZ")

    def wall_clock_t(self, ts: dt.datetime) -> exp.Expr:
        """A time without a zone (to the second) as a TIMESTAMP literal, compared with a column of such times: PostgreSQL,
        Trino and SQL Server cast the text, Oracle reads it with its format (dialect_oracle_dates._dates, not the session's NLS
        format); ClickHouse holds such a column as a DateTime64 in UTC, so the literal is one too (not the server's zone)."""
        return t.cast(t.lit(f"{ts.replace(tzinfo=None).strftime(INSTANT)}.{ts.microsecond:06d}"), "TIMESTAMP")     # all six places: Oracle's format has them

    # ---- periods of the calendar
    def trunc_t(self, grain: Unit, x: Piece) -> exp.Expr:
        """The first day of the period of x: a week from the calendar's first day, a fiscal quarter or year, a retail
        week, month, quarter or year (dates.py's _start in SQL)."""
        match grain:
            case "day" | "month" | "quarter" | "year":
                return self._trunc_t(grain, x)
            case "week":
                return self._week_t(x, self.cal.week_start)
            case "fiscal_quarter" | "fiscal_year":
                k = (self.cal.fiscal_start or 1) - 1
                inner = self._trunc_t("quarter" if grain == "fiscal_quarter" else "year", self.shift_t(x, -k, "month") if k else x)
                return self.shift_t(inner, k, "month") if k else inner
            case "retail_week" | "retail_month" | "retail_quarter" | "retail_year":
                r = self._retail()
                if grain == "retail_week":
                    return self._week_t(x, r.week_start)
                year = self._year_from_t(self._nominal_t(x, r), r)
                if grain == "retail_year":
                    return year
                weeks = self.days_t(self._week_t(t.fresh(x), r.week_start), year.copy())          # 7 times the week of the year (from 0)
                if grain == "retail_quarter":
                    third = t.func("least", t.cast(t.func("floor", t.div(t.cast(weeks, "DOUBLE"), t.lit(91))), "INTEGER"), t.lit(3))
                    return self.plus_t(year, t.times(t.lit(91), third))
                # the first week of the month that holds each week of the year, two digits each, read at the week: x is
                # written three times (comparisons with the week would copy it and the year once more each, and a key
                # read inside another, the last day of a cohort's month, multiplies the copies)
                table = "".join(f"{max(s for s in r.starts if s <= w):02d}" for w in range(53))
                at = t.cast(t.plus(t.div(t.times(weeks, t.lit(2)), t.lit(7)), t.lit(1)), "INTEGER")
                return self.plus_t(year, t.times(t.lit(7), t.cast(t.func("substr", t.lit(table), at, t.lit(2)), "INTEGER")))
            case _:
                assert_never(grain)

    def _trunc_t(self, grain: Standard, x: Piece) -> exp.Expr:
        return t.cast(t.func("date_trunc", t.lit(grain), x), "DATE")

    def _week_t(self, x: Piece, first: int, before: int = 0, after: int = 0) -> exp.Expr:
        """The first day of the week of x + `before` days, weeks starting on `first` (0 Monday … 6 Sunday), plus `after`
        days: a Monday week of the day moved. The days are added in one step each, so the SQL nests no deeper than it must."""
        lead = (7 - first) % 7
        return self._days_t(self._trunc_t("week", self._days_t(x, before + lead)), after - lead)

    def _days_t(self, x: Piece, n: int) -> exp.Expr:
        return self.shift_t(x, n, "day") if n else t.piece(x)

    def _nominal_t(self, x: Piece, r: Retail) -> exp.Expr:
        """The first day of the month after the retail year's end month that names x's retail year (dates._nominal):
        the year that starts in the month after `year_end`, holding the day 6 (3 with `nearest`) after x's week starts."""
        k = r.year_end % 12                    # months the nominal first day comes after January
        near = self._week_t(x, r.week_start, after=6 - (3 if r.year_ends == "nearest" else 0))
        year = self._trunc_t("year", self.shift_t(near, -k, "month") if k else near)
        return self.shift_t(year, k, "month") if k else year

    def _year_from_t(self, nominal: Piece, r: Retail, after: int = 0) -> exp.Expr:
        """The first day of the retail year a nominal first day names: the first day of the week holding it (`last`),
        or of the one nearest it (`nearest`); plus `after` days."""
        return self._week_t(nominal, r.week_start, before=3 if r.year_ends == "nearest" else 0, after=after)

    def period_last_t(self, start: Piece, grain: Unit) -> exp.Expr:
        """The last day of the period of the grain that starts on `start`."""
        longest = {"retail_month": 42, "retail_quarter": 98, "retail_year": 371}.get(grain)
        if longest:                            # a retail period is 4 to 6 weeks (13 or 14, 52 or 53): this far is in the next one
            return self.shift_t(self.trunc_t(grain, self.shift_t(start, longest, "day")), -1, "day")
        return self.shift_t(self.shift_t(start, 1, grain), -1, "day")

    # ---- arithmetic of dates and moments
    def plus_t(self, x: Piece, days: Piece) -> exp.Expr:
        """The date x plus a whole number of days given as an expression."""
        return t.cast(t.plus(x, t.cast(days, "INTEGER")), "DATE")

    def days_t(self, later: Piece, earlier: Piece) -> exp.Expr:
        return t.func("date_diff", t.lit("day"), earlier, later)

    def seconds_t(self, later: Piece, earlier: Piece) -> exp.Expr:
        """Whole seconds from one moment to another (a date is its midnight)."""
        return t.func("date_diff", t.lit("second"), t.cast(earlier, "TIMESTAMP"), t.cast(later, "TIMESTAMP"))

    def utc_clock_t(self, x: Piece, zone: str) -> exp.Expr:
        """The wall-clock time x in the zone (a timestamp without a zone, a date at its midnight) as the wall clock in UTC
        of the instant it names there: `seconds` between two such clocks is elapsed time (SEMANTICS section 15). Written
        in DuckDB's SQL, which each database writes its own way (utc_of_local)."""
        if zone == UTC_ZONE:
            return t.piece(x)
        return t.cast(t.func("timezone", t.lit(UTC_ZONE), t.func("timezone", t.lit(zone), t.cast(x, "TIMESTAMP"))), "TIMESTAMP")

    def minutes_before_t(self, x: Piece, minutes: int) -> exp.Expr:
        """The moment `minutes` before the date or the moment x (the days a state holds at a time of day)."""
        return t.minus(t.paren(x), t.interval(minutes, "minute"))

    def moment_t(self, x: Piece) -> exp.Expr:
        """A model's SQL of a date or a moment (an interval fact's `to`, its `latest_end`), where a whole number added is days
        (`started_on + 30`): as it is here; SqlServer marks it, T-SQL adds days to a date only with DATEADD."""
        return t.piece(x)

    def day_before_t(self, x: Piece) -> exp.Expr:
        """The day before the date x: a number of days taken from a date (DuckDB, PostgreSQL and ClickHouse), cheaper than
        an interval, which goes through a timestamp."""
        return t.minus(x, t.lit(1))

    def at_minutes_t(self, day: Piece, minutes: int) -> exp.Expr:
        """The moment `minutes` after the midnight that starts the date `day` (a state read at a time of day)."""
        return t.plus(day, t.interval(minutes, "minute"))

    def clock_t(self, day: Piece, minutes: Piece) -> exp.Expr:
        """The moment `minutes` (a whole number, an expression) after the midnight that starts the date `day`, on the clock on
        the wall: the value of a key by hours or minutes, on the rows and in the rows `fill` adds alike (one type)."""
        return t.plus(t.cast(day, "TIMESTAMP"), t.times(t.paren(minutes), t.interval(1, "minute")))

    def shift_t(self, x: Piece, n: int, unit: Unit) -> exp.Expr:
        """The date moved by n units (day, week, month, quarter, year); a month end stays in its month (Jan 31 + 1 month = Feb 28).
        A fiscal quarter or year is 3 or 12 months, a retail week 7 days; by retail years, the same day of the year n
        years away (its last day where that year is shorter). Retail months and quarters are refused before (resolve)."""
        days = {"day": 1, "week": 7, "retail_week": 7}.get(unit)
        if days:
            return t.cast(t.plus(x, t.interval(n * days, "day")), "DATE")
        if unit == "retail_year":
            r = self._retail()
            nominal = self._nominal_t(x, r)
            year, there, last = (self._year_from_t(nominal, r), self._year_from_t(self.shift_t(nominal.copy(), 12 * n, "month"), r),
                                 self._year_from_t(self.shift_t(nominal.copy(), 12 * (n + 1), "month"), r, after=-1))
            return t.func("least", self.plus_t(there, self.days_t(t.fresh(x), year)), last)
        months = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}.get(unit)
        assert months, f"a shift by {unit}s is not written in SQL"
        return t.cast(t.plus(x, t.interval(n * months, "month")), "DATE")

    # ---- comparisons
    def same_t(self, a: Piece, b: Piece, keyed: bool = False) -> exp.Expr:
        """Equality where NULL equals NULL: IS NOT DISTINCT FROM, or with `hash_same` the values as text (an empty one
        as '') equal and both empty or neither, two equalities a hash join can take. `keyed`: the join has a plain
        equality to hash on already (the entity), so the keys are only checked on the pairs it finds, not cast to text."""
        if self.hash_same and not keyed:
            texts = t.compare(t.func("coalesce", t.cast(a, "TEXT"), t.lit("")), "=", t.func("coalesce", t.cast(b, "TEXT"), t.lit("")))
            return t.and_(texts, t.compare(t.paren(t.is_null(t.fresh(a))), "=", t.paren(t.is_null(t.fresh(b)))))
        return t.not_distinct(a, b)

    def one_of_t(self, x: Piece, values: Sequence[Piece]) -> exp.Expr:
        """x equals one of the values (SQL literals); NULL is never one of them. DuckDB writes a short list as an equality for each value, and computes x
        again for each: a CASE that names groups of rows is looked for in a list of names instead."""
        if self.name == "duckdb" and len(values) > 1 and all(isinstance(v, exp.Literal) and v.is_string for v in values) and _names(t.tree_of(t.fresh(x)).unnest()):
            return t.func("list_contains", exp.Array(expressions=[t.fresh(v) for v in values]), x)
        return t.one_of(x, values)

    def letters_t(self, x: Piece) -> exp.Expr:
        """A column of texts as the functions of letters read it (contains, ends_with, lower): an enum of PostgreSQL or ClickHouse is none to them."""
        return t.piece(x)

    # ---- values and aggregates
    def empty_t(self) -> exp.Expr:
        """The value of a measure that cannot be computed (no link to a dimension of the request)."""
        return t.cast(exp.Null(), "DOUBLE")

    def null_of_t(self, type_: SqlType) -> exp.Expr:
        """An empty value of a type, for a key of a part with no rows that is stacked with other parts' keys."""
        return t.cast(exp.Null(), type_)

    def quantile_t(self, x: Piece, q: float) -> exp.Expr:
        """Interpolated quantile as an aggregate (PERCENTILE_CONT, Excel's PERCENTILE.INC), of DOUBLE on every database:
        DuckDB rounds a DECIMAL's to the column's scale, PostgreSQL's percentile_cont takes double precision only,
        ClickHouse's interpolated quantiles return Float64 (and take no Decimal); decided."""
        return t.func("quantile_cont", t.cast(x, "DOUBLE"), t.lit(q))

    def sketch_quantile_t(self, x: Piece, q: float, end: Literal["low", "high"] | None = None) -> exp.Expr:
        """The quantile q of x read from a sketch, as an aggregate; `end`: the value at the low or the high end of the
        sketch's rank error, empty in a group of fewer than MIN_VALUES values (dialect_sketches.py)."""
        eps = self.sketches.rank_error(q)
        ranks = [q] if eps is None else [max(0.0, round(q - eps, 6)), q, min(1.0, round(q + eps, 6))]
        read = self._sketch_t(x, ranks, 1 if end is None and len(ranks) > 1 else 0 if end != "high" else 2)
        return read if end is None else t.case([(t.compare(t.agg("count", t.fresh(x)), ">=", t.lit(MIN_VALUES)), read)])

    def _sketch_t(self, x: Piece, ranks: list[float], k: int) -> exp.Expr:
        """The k-th of the quantiles `ranks` of x: DuckDB reads one digest for all of them (the same call three times is
        computed once), 14 s where three digests took 27 (docs/design/sketches.md)."""
        if self.write != "duckdb":
            return t.func("approx_quantile", t.cast(x, "DOUBLE"), t.lit(ranks[k]))
        return self.item_t(t.func("approx_quantile", t.cast(x, "DOUBLE"), exp.Array(expressions=[t.lit(r) for r in ranks])), k)

    def day_sketch_t(self, x: Piece) -> exp.Expr:
        """A sketch of the distinct values x of a group of rows, to be added up with others (`sketches.merges`)."""
        raise NotImplementedError(f"{self.name}: no sketch of distinct values that can be added up")

    def merged_t(self, sketch: Piece) -> exp.Expr:
        """The number of distinct values of the groups whose sketches (day_sketch_t) are added up; 0 over none."""
        raise NotImplementedError(f"{self.name}: no sketch of distinct values that can be added up")

    def hash8_t(self, x: Piece) -> exp.Expr:
        """The hash that puts an entity in a sample (`sample`): the first 8 hex digits of the md5 of its key as text, in
        lower case, the same on every database (sqlglot writes md5 as each has it; SQL Server's and Oracle's: their
        dialects' generators) and in Python (hashlib)."""
        return t.func("substr", t.func("md5", t.cast(x, "VARCHAR")), t.lit(1), t.lit(8))

    def maximum_t(self, x: Piece) -> exp.Expr:
        """The largest value, as DuckDB orders numbers: a NaN above every number (PostgreSQL's order too), so the maximum
        of values with a NaN is NaN; the minimum passes over a NaN unless every value is one (README, Databases)."""
        return t.agg("max", x)

    def count_distinct_t(self, x: Piece, approximate: bool = False) -> exp.Expr:
        """The number of distinct values; `approximate`: approximated where the database can."""
        return t.func("approx_count_distinct", x) if approximate and self.approximates else t.agg("count", x, distinct=True)

    def item_t(self, array: Piece, i: int) -> exp.Expr:
        """The i-th element of an array (from 0): DuckDB's `a[i + 1]`, which sqlglot keeps from 0."""
        return exp.Bracket(this=t.piece(array), expressions=[t.lit(i)])

    def steady_t(self, v: Piece) -> exp.Expr:
        """The value v (SQL) rounded to STEADY_PLACES, in its own type: a value that may come from adding floats, read in
        two places of a statement (a dimension from a measure). DuckDB's round keeps an integer an integer; the other
        databases' own round does the same (written by _steady after _round, which goes through a DOUBLE), but for
        PostgreSQL's, which rounds to n places a NUMERIC only (`steady_round`)."""
        return t.func("round", v, t.lit(STEADY_PLACES)) if self.write == "duckdb" else t.func(STEADY, v)

    # ---- how a CTE is kept (sqltree.cte's `materialized`)
    @property
    def once_t(self) -> bool | None:
        """How a small CTE that must be computed once is kept."""
        return True if self.materialize_small else None

    def day_bound_t(self, x: Piece, op: Bound, day: dt.date) -> exp.Expr:
        """`x >= day` or `x < day` of a date. DuckDB is asked of what a date made from text is made from (dialect_days_bounds.py)."""
        if self.name == "duckdb":
            x, day = bound_of(x, day)
        return t.compare(x, op, self.date_t(day))

    def bound_or_none_t(self, x: Piece, op: Bound, day: dt.date) -> exp.Expr:
        """day_bound_t, true of an empty date too: a row without a date is after no day. DuckDB computes an expression again at each place it
        stands (a month parsed from text on 26 million rows: 0.5 s each), so one that is not a column stands once there."""
        if self.name != "duckdb" or isinstance(t.tree_of(t.fresh(x)), exp.Column):
            return t.paren(t.or_(t.is_null(x), t.compare(t.fresh(x), op, self.date_t(day))))
        x, day = bound_of(x, day)
        inside = day if op == ">=" else day - dt.timedelta(days=1)
        return t.compare(t.func("coalesce", x, self.date_t(inside)), op, self.date_t(day))

    def first_day_t(self, x: Piece) -> exp.Expr:
        """The earliest of the dates x."""
        return least_of(x) if self.name == "duckdb" else t.func("min", x)

    @property
    def held_once_t(self) -> bool | None:
        """How the CTE of an interval fact's rows read as states is kept."""
        return True if self.materialize_held else None

    @property
    def computed_once_t(self) -> bool | None:
        """How a CTE of columns costly to compute and read several times is kept (the bootstrap's hashes and weights): computed
        once where the database can keep a CTE (MATERIALIZED; PostgreSQL inlines a CTE read once, and a subquery's
        expressions go into every place that reads them: 25 s for 20 replicates of 2 000 orders, the weight computed
        again for each of them)."""
        return self.held_once_t

    @property
    def rows_once_t(self) -> bool | None:
        """How the CTE of a fact's rows not read as states is kept."""
        match self.fact_rows:
            case "free":
                return None
            case "inline":
                return False
            case _:
                assert_never(self.fact_rows)

    # ---- shapes: the database's own subqueries and joins, from their text with holes
    def numbers_to_t(self, n: Piece) -> exp.Join:
        return shaped_join(self.numbers_to(*holes(1)), n)

    def numbers_of_each_t(self, n: Piece) -> exp.Join:
        return shaped_join(self.numbers_of_each(*holes(1)), n)

    def sequence_t(self, upto: Piece) -> exp.Expr:
        """The query of the numbers 1 .. upto (sequence's subquery without its parentheses)."""
        return query_of(shaped(self.sequence(*holes(1)), upto))

    def values_upto_t(self, values: list[int], name: str, top: Piece) -> exp.Expr:
        return shaped(self.values_upto(values, name, *holes(1)), top)

    def numbers_t(self, digits: int) -> exp.Expr | None:
        sql = self.numbers(digits)
        return None if sql is None else query_of(shaped(sql))

    def product_over_t(self, x: Piece, over: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
        """The product of the non-empty values of x (positive numbers) over a window; empty or 1 over none (survival.py
        reads it through coalesce). `over` puts an aggregate over the window (sqltree.window, or a frame of the caller's own)."""
        return over(t.func("product", x))

    def array_of_t(self, value: Piece, order: Piece, after: int) -> exp.Expr:
        v, o = holes(2)
        return shaped(self.array_of(v, o, after), value, order)

    def fold_t(self, array: Piece, first: Sequence[Piece], state: str, value: str, step: Sequence[Piece]) -> exp.Expr:
        a, *numbers = holes(1 + len(first) + len(step))
        return shaped(self.fold(a, numbers[:len(first)], state, value, numbers[len(first):]), array, *first, *step)
