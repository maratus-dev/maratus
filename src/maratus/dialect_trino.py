"""Trino (the engine of Amazon Athena and Starburst): the statement translated by sqlglot, with the rules below where
Trino reads it otherwise than DuckDB. Trino types strictly: a date plus a number of days, a NULL among the arguments of
least, a percentile_cont are what it has not or reads differently (docs/design/other-databases.md)."""
from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar, TypeGuard

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect
from sqlglot.dialects.trino import Trino as _TrinoBase

from . import sqltree as t
from .dialect import DuckDB, Name, _texts
from .dialect_factored import _factored
from .dialect_functions import TRINO as TRINO_FUNCTIONS
from .dialect_functions import try_cast
from .dialect_parts_tables import TRINO as TRINO_PARTS
from .dialect_sketches import TRINO
from .dialect_zones import utc_by_offsets
from .sqltree import Piece, sql_type
from .walks import find, on, rewritten


def _quantile(x: str, q: str) -> str:
    """An exact interpolated quantile (PERCENTILE_CONT) as an aggregate: Trino has only approx_percentile. The values
    without NULL sorted into one array (bound once, as the argument of a lambda), then read as DuckDB's quantile_cont
    reads them: the value at q * (n - 1) from 0, between the two values around it, lo * (1 - f) + hi * f as DuckDB
    weighs them; the value itself at a whole position (an infinity stays one: lo + f * (hi - lo) of minus infinity alone
    is NaN). Empty over no values."""
    pos = f"{q} * (cardinality(__a) - 1)"
    at = "element_at(__a, CAST({}({}) AS BIGINT) + 1)"
    lo, hi = at.format("floor", pos), at.format("ceiling", pos)
    f = f"({pos} - floor({pos}))"
    value = f"IF({f} = 0, {lo}, {lo} * (1 - {f}) + {hi} * {f})"
    return (f"element_at(transform(ARRAY[array_sort(filter(array_agg({x}), __v -> __v IS NOT NULL))], "
            f"__a -> IF(cardinality(__a) = 0, NULL, {value})), 1)")


class _TrinoSQL(_TrinoBase):
    """sqlglot's Trino with an exact interpolated quantile."""

    class Generator(_TrinoBase.Generator):  # type: ignore[misc, valid-type]  # sqlglot declares a dialect's Generator as an attribute; its dialects extend it so
        TRANSFORMS = {  # noqa: RUF012 — the way sqlglot dialects are extended
            **_TrinoBase.Generator.TRANSFORMS,
            exp.TryCast: lambda self, e: try_cast("trino", e, self.sql(e, "this"), self.sql(e, "to")),
            exp.PercentileCont: lambda self, e: _quantile(self.sql(e, "this"), self.sql(e, "expression")),
        }

        def datatype_sql(self, expression: exp.DataType) -> str:
            """A time to the microsecond, as DuckDB's: Trino's TIMESTAMP without a precision is one of milliseconds, and a cast to it rounds:
            23:59:59.999999 became the next day."""
            if expression.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ, exp.DType.TIMESTAMPTZ) and not expression.expressions:
                return "TIMESTAMP(6) WITH TIME ZONE" if expression.is_type(exp.DType.TIMESTAMPTZ) else "TIMESTAMP(6)"
            return str(super().datatype_sql(expression))


class Trino(DuckDB):
    name: ClassVar[Name] = "trino"
    shared_rows: ClassVar[bool] = False
    writes_once: ClassVar[bool] = False
    ordered_first: ClassVar[bool] = False
    sorted_blocks: ClassVar[bool] = False
    write: ClassVar[str | type[_Dialect]] = _TrinoSQL
    functions = TRINO_FUNCTIONS
    zones_nest = False
    parts = TRINO_PARTS
    materialize_held = False        # Trino has no MATERIALIZED for a CTE: each reference is planned in place
    counts_orphans = False          # ... so a part read again for its orphan count would scan the fact again (orphans.py)
    # every reference to a CTE is planned and computed again (as on ClickHouse), and a statement may have at most 150
    # stages (query.max-stage-count): parts stacked and grouped, windows that read no CTE they need not
    stack_parts = True
    inlines = True
    time_travel = False             # only its Iceberg and Delta tables have versions (FOR VERSION AS OF), not every catalog's
    sketches = TRINO
    approximation = "approx_distinct, HyperLogLog: about 2.3 % off (its standard error)"
    # a long SELECT's repeated expressions computed once, in inline views around its source (_factored), as on Oracle:
    # a cohort's retail month by a step of life, 118 000 characters, failed: the code Trino generates for the filter on
    # the step passed its compiler's limit (QUERY_EXCEEDED_COMPILER_LIMIT, "the join condition may be too complex");
    # 30 000 characters, planned in 1.6 s instead of 5.6 s
    # (bench/choices.py trino factored=false --only retail)
    factored: ClassVar[bool] = True

    # a recursive CTE is unrolled into the plan, 10 steps by default (max_recursion_depth): the smoothing of a series
    # folds an array of its values with reduce, and a hierarchy's levels are gathered into one (hierarchy.py)
    folds = True
    walks = "array"

    def day_sketch_t(self, x: Piece) -> exp.Expr:
        return t.func("approx_set", t.cast(x, "VARCHAR"))       # of a number or a text only: a date as its text

    def merged_t(self, sketch: Piece) -> exp.Expr:
        return t.func("coalesce", t.func("cardinality", t.func("merge", sketch)), t.lit(0))

    def fold(self, array: str, first: list[str], state: str, value: str, step: list[str]) -> str:
        return f"reduce({array}, [{', '.join(first)}], ({state}, {value}) -> [{', '.join(step)}], {state} -> {state})"

    def maximum_t(self, x: Piece) -> exp.Expr:
        # Trino's max passes over a NaN (its min too, as DuckDB's does): a NaN among the values is the maximum, as in
        # DuckDB and PostgreSQL. `x <> x` holds for a NaN only, of any type (a date, a text: never), so no type is needed
        return t.func("coalesce", t.agg("max", x, where=t.compare(t.fresh(x), "<>", t.fresh(x))), t.agg("max", t.fresh(x)))

    def at_minutes_t(self, day: Piece, minutes: int) -> exp.Expr:
        """Trino adds no hours or minutes to a DATE ("Cannot add hour, minutes or seconds to a date"): its midnight first."""
        return t.plus(t.cast(day, "TIMESTAMP"), t.interval(minutes, "minute"))

    def day_before_t(self, x: Piece) -> exp.Expr:
        # a date minus a number is no date in Trino: an interval of days
        return self.shift_t(x, -1, "day")

    def sequence(self, upto: str) -> str:
        # sequence(1, 0) counts down in Trino; a sequence holds at most 10 000 numbers, as many as MAX_SPINE
        return f"(SELECT CAST(s.n AS INTEGER) AS n FROM UNNEST(sequence(1, greatest(coalesce({upto}, 0), 1))) AS s(n) WHERE s.n <= coalesce({upto}, 0))"

    def product_over_t(self, x: Piece, over: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
        return t.exp_(over(t.agg("sum", t.ln(x))))          # no product aggregate, as on PostgreSQL

    def comments(self, names: list[str]) -> str:
        return (f"SELECT table_name, comment FROM system.metadata.table_comments WHERE catalog_name = current_catalog "
                f"AND schema_name = current_schema AND table_name IN ({_texts(names)})")

    def instant_at(self, utc: str) -> exp.Expr:
        return exp.Cast(this=exp.Literal.string(f"{utc} UTC"), to=sql_type("TIMESTAMP(6) WITH TIME ZONE", "trino"))

    def local_time(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # AT TIME ZONE keeps the instant and names the zone; the cast to a timestamp without one keeps its wall clock.
        # Six places of the second: Trino's TIMESTAMP without a precision has three
        instant = exp.Cast(this=x, to=sql_type("TIMESTAMP(6) WITH TIME ZONE", "trino"))
        return exp.Cast(this=_at_zone(instant, zone), to=sql_type("TIMESTAMP(6)", "trino"))

    def utc_instant(self, x: exp.Expr) -> exp.Expr:
        return exp.Anonymous(this="with_timezone", expressions=[x, exp.Literal.string("UTC")])

    def utc_of_local(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # with_timezone of the wall clock takes the earlier of a time the clocks repeat (Java's rule): from the zone's
        # offsets, read by conversions from UTC only, as DuckDB and PostgreSQL read it (dialect_zones)
        ts = sql_type("TIMESTAMP(6)", "trino")

        def wall_of_utc(t: exp.Expr) -> exp.Expr:
            instant = exp.Anonymous(this="with_timezone", expressions=[exp.Cast(this=t, to=ts.copy()), exp.Literal.string("UTC")])
            return exp.Cast(this=_at_zone(instant, zone), to=ts.copy())
        return utc_by_offsets(x, wall_of_utc, ts)

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        tree = _known_dates(tree)
        for rule in (_date_days, _interval_of, _ignore_nulls, _iso_weekday, _avg_double):
            tree = rewritten(tree, rule)
        return _factored(tree) if self.factored else tree


@on(exp.Cast, exp.Coalesce, exp.Least, exp.Greatest, exp.Add, exp.Sub)
def _date_days(node: exp.Expr) -> exp.Expr:
    """A date plus or minus a number of days, and a date minus a date, as DuckDB has them, in Trino's SQL, which adds
    only intervals to a date: date_add('day', n, d) and date_diff('day', a, b). Only where the sum is known to be a
    date: inside CAST(... AS DATE) (the engine's own days, and a model's `from`, `to`, `last_day` and `latest_end`, which it casts;
    a time plus a number is no date in DuckDB either), next to a date in coalesce, least or greatest, or a date
    literal or a cast to DATE plus or minus a number (a model's `{as_of} - 20`). Elsewhere a column plus a number is
    left as it is: the dialect does not know the column's type (on Trino a model writes `+ to_days(n)`)."""
    if isinstance(node, exp.Cast) and node.to.is_type(exp.DType.DATE):
        return type(node)(this=_as_date(node.this), to=node.to.copy())       # TRY_CAST stays one: CAST stops at a text that is no date
    if isinstance(node, (exp.Coalesce, exp.Least, exp.Greatest)) and any(_is_date(a) for a in _args(node)):
        out = node.copy()
        out.set("this", _as_date(node.this))
        out.set("expressions", [_as_date(a) for a in node.expressions])
        return out
    if isinstance(node, exp.Sub) and not _interval(node) and (_is_date(node.expression) or _is_date(node.this) and isinstance(_bare(node.expression), exp.Column)):
        return exp.DateDiff(this=_down(node.this), expression=_down(node.expression), unit=exp.var("DAY"))       # the days between: a difference of two dates is an interval here
    if isinstance(node, (exp.Add, exp.Sub)) and _is_date(node.this) and not _interval(node) and _is_number(node.expression):
        return _as_date(node)
    return node


def _known_dates(tree: exp.Expr) -> exp.Expr:
    """A sum of a column and days the statement casts to a date somewhere (a model's `to: started_on + 30`) is a date
    wherever else it is written (`started_on + 30 IS NULL`, compared with a day), and so is one named as a column the
    statement casts to a date (a `latest_end` projected as `__capv`, cast where it is read): DuckDB adds a number only to a date."""
    known: set[str] = set()
    names: set[str] = set()
    for cast in find(tree, exp.Cast):
        if cast.to.is_type(exp.DType.DATE):
            _date_sums(cast.this, known)
            if isinstance(column := _bare(cast.this), exp.Column):
                names.add(column.name)
    if not known and not names:
        return tree

    def swap(node: exp.Expr) -> exp.Expr:
        if isinstance(node, (exp.Add, exp.Sub)) and node.sql() in known:
            return _as_date(node)
        if isinstance(node, exp.Alias) and node.alias in names and _is_sum(_bare(node.this)):
            return exp.Alias(this=_as_date(node.this), alias=node.args["alias"].copy())
        return node
    return rewritten(tree, swap, exp.Add, exp.Sub, exp.Alias)


def _is_sum(node: exp.Expr) -> TypeGuard[exp.Add | exp.Sub]:
    """A date written as DuckDB adds days to it: a sum or a difference with a number of days, no interval."""
    return isinstance(node, (exp.Add, exp.Sub)) and not _interval(node) and _is_number(node.expression)


def _date_sums(node: exp.Expr, known: set[str]) -> None:
    bare = _bare(node)
    if _is_sum(bare):
        known.add(bare.sql())
        _date_sums(bare.this, known)
    elif isinstance(bare, (exp.Coalesce, exp.Least, exp.Greatest)):
        for a in _args(bare):
            _date_sums(a, known)


def _as_date(node: exp.Expr) -> exp.Expr:
    """An expression whose value is a date, with every sum of a date and days in it written as date_add."""
    bare = _bare(node)
    if isinstance(bare, (exp.Add, exp.Sub)) and not _interval(bare) and not (isinstance(bare, exp.Sub) and _is_date(bare.expression)):
        days = _down(bare.expression)
        return exp.DateAdd(this=_as_date(bare.this), expression=days if isinstance(bare, exp.Add) else exp.Neg(this=exp.Paren(this=days)),
                           unit=exp.var("DAY"))
    if isinstance(bare, (exp.Coalesce, exp.Least, exp.Greatest)):
        out = bare.copy()
        out.set("this", _as_date(bare.this))
        out.set("expressions", [_as_date(a) for a in bare.expressions])
        return out
    return _down(node)


def _args(node: exp.Expr) -> list[exp.Expr]:
    return [node.this, *node.expressions]


def _down(node: exp.Expr) -> exp.Expr:
    """A copy of a node with the rule applied inside it (transform does not visit inside a node it replaced)."""
    return rewritten(node.copy(), _date_days)


def _interval(node: exp.Add | exp.Sub) -> bool:
    """One side is an interval, or a number of them (`n * INTERVAL '1' MONTH`, as to_months(n) is written): no days to add."""
    sides = [_bare(side) for side in (node.this, node.expression)]
    return any(isinstance(x, exp.Interval) or isinstance(x, exp.Mul) and isinstance(_bare(x.expression), exp.Interval) for x in sides)


def _is_date(node: exp.Expr) -> bool:
    node = _bare(node)
    return isinstance(node, exp.Cast) and node.to.is_type(exp.DType.DATE)


def _is_number(node: exp.Expr) -> bool:
    """A whole number of days the statement writes: a literal, or arithmetic and integer casts over literals."""
    node = _bare(node)
    if isinstance(node, exp.Literal):
        return not node.is_string
    if isinstance(node, exp.Neg):
        return _is_number(node.this)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
        return _is_number(node.this) and _is_number(node.expression)
    return isinstance(node, exp.Cast) and node.to.is_type(*exp.DataType.INTEGER_TYPES)


def _bare(node: exp.Expr) -> exp.Expr:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


@on(exp.Avg)
def _avg_double(node: exp.Expr) -> exp.Expr:
    """avg as a DOUBLE, as DuckDB and ClickHouse give it: Trino keeps a decimal's scale, so the average of
    `CASE WHEN ... THEN 1.0 ELSE 0 END` (a DECIMAL(2, 1)) is 0.5 where DuckDB says 0.4942."""
    if not isinstance(node, exp.Avg) or isinstance(node.this, exp.Cast) and node.this.to.is_type(exp.DType.DOUBLE):
        return node
    return exp.Avg(this=exp.cast(rewritten(node.this.copy(), _avg_double), sql_type("DOUBLE")))


@on(exp.Interval)
def _interval_of(node: exp.Expr) -> exp.Expr:
    """DuckDB's INTERVAL (n) MONTH, a number of units given by an expression, as n times an interval of one unit."""
    if not isinstance(node, exp.Interval) or isinstance(node.this, exp.Literal) or node.this is None:
        return node
    unit = node.args.get("unit")
    one = exp.Interval(this=exp.Literal.string("1"), unit=unit.copy() if unit is not None else exp.var("DAY"))
    return exp.Paren(this=exp.Mul(this=exp.Paren(this=rewritten(_bare(node.this).copy(), _interval_of)), expression=one))


@on(exp.Least, exp.Greatest)
def _ignore_nulls(node: exp.Expr) -> exp.Expr:
    """least and greatest over the values that are not NULL, as in DuckDB and PostgreSQL: Trino's are NULL when one is."""
    if not isinstance(node, (exp.Least, exp.Greatest)):
        return node
    args = [node.this, *node.expressions]
    if len(args) < 2:
        return node
    pick = "array_min" if isinstance(node, exp.Least) else "array_max"
    values = exp.Array(expressions=[rewritten(a.copy(), _ignore_nulls) for a in args])
    kept = exp.Anonymous(this="filter", expressions=[values, exp.Lambda(this=exp.column("__v").is_(exp.null()).not_(),
                                                                        expressions=[exp.to_identifier("__v")])])
    return exp.Anonymous(this=pick, expressions=[kept])


@on(exp.TimeToStr)
def _iso_weekday(node: exp.Expr) -> exp.Expr:
    """strftime's %u (ISO day of the week, Monday 1), which Trino's date_format does not take: the text around it
    formatted, the day as a number between."""
    if not (isinstance(node, exp.TimeToStr) and isinstance(f := node.args.get("format"), exp.Literal) and "%u" in f.this):
        return node
    parts: list[exp.Expr] = []
    for i, text in enumerate(f.this.split("%u")):
        if i:
            parts.append(exp.cast(exp.DayOfWeekIso(this=node.this.copy()), sql_type("VARCHAR")))
        if text:
            parts.append(exp.TimeToStr(this=node.this.copy(), format=exp.Literal.string(text)))
    out = parts[0]
    for part in parts[1:]:
        out = exp.DPipe(this=out, expression=part)
    return exp.Paren(this=out)


def _at_zone(instant: exp.Expr, zone: exp.Expr) -> exp.Expr:
    """The instant with the zone named: AT TIME ZONE takes a literal only, at_timezone() any value."""
    if isinstance(zone, exp.Literal):
        return exp.AtTimeZone(this=instant, zone=zone.copy())
    return exp.Anonymous(this="at_timezone", expressions=[instant, zone.copy()])
