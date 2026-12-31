"""ClickHouse's SQL: the statement written for DuckDB, translated by sqlglot's `clickhouse`, with the rules below where the
translation is not exact (its `quantile` is approximate, its LEFT JOIN fills unmatched rows with defaults instead of
NULL); its division and its wide sums are in dialect_clickhouse_math.py."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import Any, ClassVar

from sqlglot import exp
from sqlglot.dialects.clickhouse import ClickHouse as _ClickHouse
from sqlglot.dialects.dialect import Dialect as _Dialect

from . import sqltree as t
from .dialect import DuckDB, Name, _texts
from .dialect_clickhouse_clock import CLOCK_RULES, WALL
from .dialect_clickhouse_math import _float_division, _wide_sums, doubles_together, empty_as_the_others, empty_of_a_column, rounded_decimals, table_sample
from .dialect_clickhouse_zones import utc_in, wall_in
from .dialect_dates_of_text import parse_format
from .dialect_functions import CLICKHOUSE as CLICKHOUSE_FUNCTIONS
from .dialect_functions import Short
from .dialect_names import unique_ctes, unique_tables
from .dialect_parts_tables import CLICKHOUSE as CLICKHOUSE_PARTS
from .dialect_sketches import CLICKHOUSE, SUMMARY
from .dialect_trees import INSTANT, SqlType
from .model import Unit
from .sqltree import Piece, sql_type
from .walks import find, on, rewritten


class _ClickHouseSQL(_ClickHouse):
    """sqlglot's ClickHouse with an exact interpolated quantile, and aggregates that are empty over no values: ClickHouse's
    avg gives nan and min, max, sum give 0 there when the column cannot hold NULL (a count, for one), the -OrNull forms give NULL
    (the others that are not empty over nothing: _empty_over_nothing)."""

    class Generator(_ClickHouse.Generator):  # type: ignore[misc, valid-type]  # sqlglot declares a dialect's Generator as an attribute; its dialects extend it so
        # a TIMESTAMP is a wall clock: a DateTime64 in UTC, as the engine reads every time here (ClickHouse.seconds_t). sqlglot's DateTime is
        # in the zone of the server: a date cast to it is midnight there, in UTC the evening before (an order counted on the wrong day where
        # a union stands it beside an event's time), it has no fraction of a second, and a day before 1970 is one of the next century.
        # A DATE is a Date32 (1900 to 2299) for the same reason: a Date holds 1970 to 2149, and 5 January 1960 became 11 June 2139 without a
        # word. Not a day written out (_plain_days)
        TYPE_MAPPING = {  # noqa: RUF012 — the way sqlglot dialects are extended
            **_ClickHouse.Generator.TYPE_MAPPING, **dict.fromkeys((exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ, exp.DType.DATETIME), "DateTime64(6, 'UTC')"),
            exp.DType.DATE: "Date32", exp.DType.TIMESTAMPTZ: "DateTime64(6)"}        # an instant with its fraction, in the server's zone as before
        TRANSFORMS = {  # noqa: RUF012 — the way sqlglot dialects are extended
            **_ClickHouse.Generator.TRANSFORMS,
            exp.PercentileCont: lambda self, e: f"quantileExactInclusiveOrNull({self.sql(e, 'expression')})({self.sql(e, 'this')})",
            exp.Avg: lambda self, e: self.func("avgOrNull", e.this),
            exp.Min: lambda self, e: self.func("minOrNull", e.this),
            exp.Max: lambda self, e: self.func("maxOrNull", e.this),
            exp.Sum: lambda self, e: self.func("sumOrNull", e.this),
            # a text by a format (DuckDB's strptime) as a wall clock: in UTC, as every time without a zone is read here; not parseDateTime, which
            # refuses a year outside 1970 to 2106 (a birth date kept as text)
            exp.StrToTime: lambda self, e: self.func("parseDateTime64", e.this, exp.Literal.string(parse_format(e.text("format"))), exp.Literal.string("UTC")),
        }


SMALLEST = exp.DType.UTINYINT          # UInt8: the type of an empty number, which has a common one with every other number

class ClickHouse(DuckDB):
    name: ClassVar[Name] = "clickhouse"
    shared_rows: ClassVar[bool] = False
    writes_once: ClassVar[bool] = False
    ordered_first: ClassVar[bool] = False
    sorted_blocks: ClassVar[bool] = False
    samples_by_key: ClassVar[bool] = True
    write: ClassVar[str | type[_Dialect]] = _ClickHouseSQL
    functions = CLICKHOUSE_FUNCTIONS
    zones_nest = False
    parts = CLICKHOUSE_PARTS
    materialize_held = False        # ClickHouse has no MATERIALIZED for a CTE
    time_travel = False      # only its Iceberg tables have snapshots (a setting per query), not the MergeTree tables read here
    stack_parts = True       # a CTE named twice is computed twice here; NULL fillers take the type of the other rows
    inlines = True           # each reference to a CTE is analysed and planned again: a CTE that reads others multiplies them
    counts_orphans = False   # ... so a part read again for its orphan count would scan the fact again
    sketches = CLICKHOUSE
    approximation = "uniq: exact up to 65 536 values, then from a sample of their hashes, about 1 % off"
    rounds = True            # as DuckDB does, without a decimal (see _round)

    def _sketch_t(self, x: Piece, ranks: list[float], k: int) -> exp.Expr:
        # one summary for every rank, as DuckDB; over no values its array holds nan, not NULL
        read = self.item_t(t.func(QUANTILES_GK, t.cast(x, "DOUBLE"), *(t.lit(r) for r in ranks)), k)
        return t.case([(t.compare(t.agg("count", t.fresh(x)), ">", t.lit(0)), read)])

    def day_sketch_t(self, x: Piece) -> exp.Expr:
        return t.func("uniqState", x)

    def merged_t(self, sketch: Piece) -> exp.Expr:
        return t.func("uniqMerge", sketch)

    def numbers(self, digits: int) -> str | None:
        # ten rows of one number each crossed with themselves (plain SQL) took ClickHouse 20-40 ms to plan for each window
        # INTEGER, as everywhere: `number` is a UInt64, which has no type in common with the Int32 of an hour beside it in a UNION (a Variant, code 44)
        return f"(SELECT CAST(number AS INTEGER) AS n FROM numbers({10 ** digits}))"

    # a recursive CTE's member runs again over the whole statement at every step (a CTE is inlined) and stops after 1000:
    # the smoothing of a series folds an array of its values (arrayFold, since 23.10), one pass
    folds = True

    def array_of(self, value: str, order: str, after: int) -> str:
        # groupArray has no order and passes over NULL: pairs (order, value) sorted, the value Nullable inside the pair
        return f"arrayMap(p -> tupleElement(p, 2), arraySort(groupArrayIf(tuple({order}, toNullable(toFloat64({value}))), {order} > {after})))"

    def fold(self, array: str, first: list[str], state: str, value: str, step: list[str]) -> str:
        # the accumulator's type is the first one's: every number Nullable(Float64)
        return f"arrayFold(({state}, {value}) -> [{', '.join(step)}], {array}, [{', '.join(f'toNullable(toFloat64({v}))' for v in first)}])"

    def maximum_t(self, x: Piece) -> exp.Expr:
        # max passes over a NaN here, as Trino's does: a NaN among the values first (x <> x only for a NaN), and the
        # OrNull form, since maxIf over no matching row gives the type's default (0, '', 1970-01-01), not an empty value
        return t.func("coalesce", t.func("maxIfOrNull", x, t.compare(t.fresh(x), "<>", t.fresh(x))), t.agg("max", t.fresh(x)))

    def comments(self, names: list[str]) -> str:
        return f"SELECT name, comment FROM system.tables WHERE database = currentDatabase() AND name IN ({_texts(names)})"

    def comment_on(self, table: str, text: str) -> str:
        return f"ALTER TABLE {table} MODIFY COMMENT {_texts([text])}"

    def sequence(self, upto: str) -> str:
        # numbers(n) is 0 .. n - 1 and takes a constant that is not Nullable (a scalar subquery is computed first)
        return f"(SELECT CAST(number + 1 AS INTEGER) AS n FROM numbers(assumeNotNull(coalesce({upto}, 0))))"

    def product_over_t(self, x: Piece, over: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
        # no product aggregate, and exp(sum(log(x))) is off in the 9th place (its exp and log are fast approximations); a
        # 1 added: the product of no values is 1, not 0
        return t.func("arrayProduct", t.func("arrayPushBack", over(t.func("groupArray", x)), t.lit(1.0)))

    def empty_t(self) -> exp.Expr:
        # a constant NULL is folded into whatever reads it: `WHERE NOT (a / nullif(NULL, 0) + b IS NULL)` then fails with
        # "Cannot convert column ... because it is non constant" (ClickHouse 26.11); materialize makes it a column. Of the
        # smallest number's type, which has a common one with every other: a double beside a count in a UNION is a Variant, which sorts nothing (code 44)
        return t.func("materialize", exp.cast(exp.Null(), exp.DataType(this=SMALLEST)))

    def null_of_t(self, type_: SqlType) -> exp.Expr:
        # the common type of Float64 and an integer, or of Int64 and a count's UInt64, is a Variant here, which cannot be
        # a GROUP BY key (code 44); an untyped NULL takes the type of the other parts' rows
        return exp.Null() if type_ in ("DOUBLE", "BIGINT") else super().null_of_t(type_)

    def seconds_t(self, later: Piece, earlier: Piece) -> exp.Expr:
        # a time of day is read as DuckDB's TIMESTAMP is, a wall clock: a DateTime64 in UTC. A date cast to a DateTime is
        # its midnight in the server's time zone, an hour or more off such a time (Europe/Budapest: a test 20 minutes
        # after midnight was on hour -1): both go to UTC first as their own clocks show them (dialect_clickhouse_clock.py), a date at its midnight
        return t.func("date_diff", t.lit("second"), t.func(WALL, earlier), t.func(WALL, later))

    # windowFunnel instead of the portable window functions and lookups by time: REES46, the users' funnel of January
    # (no breakdown, as_of 30 April 2020), 5 runs in turns while other tests ran: best 18.7 s -> 2.6 s, rows read
    # 246.7M -> 101.9M, peak memory 7.1 -> 1.6 GiB; per session 104.8 -> 5.8 s (bench/rees46/funnel_window.py)
    window_funnel = True

    def funnel_level_t(self, window_s: int, t_: Piece, conds: list[Piece]) -> exp.Expr:
        # windowFunnel(window)(timestamp, cond1, ...), in microseconds: a step a fraction of a second later is still later;
        # in UTC, as `seconds` reads a time
        micros = t.func("toUInt64", t.func("toUnixTimestamp64Micro", t.func(WALL, t_)))
        return t.func(WINDOW_FUNNEL, t.lit(window_s * 1_000_000), micros, *conds)

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        tree = rewritten(tree, _names_apart)
        # numbers last: a NULL that arithmetic reads is a column first (_ch_null_operand looks at its parent)
        tree = unique_tables(unique_ctes(rewritten(tree, table_sample)))
        for rule in (_in_of_columns, _texts_of_a_concat, _signed_numbers, _joined_on_one, _signed_places, _keys_that_can_be_empty, empty_as_the_others, empty_of_a_column, _prefix, *CLOCK_RULES, _named_columns, _columns_not_aliases, _empty_over_nothing, _window_funnel, _ch_null_operand, doubles_together, rounded_decimals, _float_division, _wide_sums):
            tree = rewritten(tree, rule)
        return tree

    def clock_t(self, day: Piece, minutes: Piece) -> exp.Expr:
        # a time without a zone is a DateTime64 in UTC here (seconds_t): a date cast to a DateTime is the midnight of the server's zone
        return t.func("addMinutes", t.func(WALL, day), minutes)

    def letters_t(self, x: Piece) -> exp.Expr:
        return t.func("toString", x)

    def units(self, n: exp.Expr, unit: Unit | Short) -> exp.Expr:
        return exp.func(f"toInterval{unit.capitalize()}", n)

    def wall_clock_t(self, ts: dt.datetime) -> exp.Expr:
        return t.cast(t.lit(ts.replace(tzinfo=None).strftime(INSTANT)), "TIMESTAMP")       # read on the clock of the column beside it

    def instant_at(self, utc: str) -> exp.Expr:
        return exp.Anonymous(this="toDateTime64", expressions=[exp.Literal.string(utc), exp.Literal.number(6), exp.Literal.string("UTC")])

    def local_time(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # every DateTime of ClickHouse is an instant; the engine's wall clock is a DateTime64 in UTC (`seconds`): the
        # instant in UTC moved by the zone's offset at that instant
        def f(name: str, *args: exp.Expr) -> exp.Expr:
            return exp.Anonymous(this=name, expressions=list(args))
        if not isinstance(zone, exp.Literal):
            return wall_in(x, zone)
        offset = f("timeZoneOffset", f("toTimeZone", x.copy(), zone))
        return f("addSeconds", f("toTimeZone", x, exp.Literal.string("UTC")), offset)

    def utc_of_local(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # the wall clock (a DateTime64 in UTC, a date at its midnight there, as `seconds` reads it) as text, read in the
        # zone: the instant, shown in UTC
        def f(name: str, *args: exp.Expr) -> exp.Expr:
            return exp.Anonymous(this=name, expressions=list(args))
        if not isinstance(zone, exp.Literal):
            return utc_in(x, zone)
        wall = f("toString", f(WALL, x))
        return f("toTimeZone", f("toDateTime64", wall, exp.Literal.number(6), zone), exp.Literal.string("UTC"))

    def _round(self, node: exp.Expr) -> exp.Expr:
        # as DuckDB computes it: x times 10^n rounded half away from zero, over 10^n. Not through a decimal: ClickHouse
        # computes a function on the rows a NULL hides too (0 / 0 there), and a NaN cast to a decimal fails the statement
        if not isinstance(node, exp.Round):
            return node
        x = rewritten(node.this.copy(), self._round, exp.Round)
        n = node.args.get("decimals")
        m = exp.Pow(this=exp.Literal.number(10), expression=n.copy()) if n is not None else exp.Literal.number(1)
        v = exp.Paren(this=exp.Mul(this=exp.Paren(this=x), expression=m))
        half = exp.Mul(this=exp.func("sign", v), expression=exp.func("floor", exp.Add(this=exp.func("abs", v.copy()), expression=exp.Literal.number(0.5))))
        return exp.Paren(this=exp.Div(this=half, expression=m.copy()))

    def texts(self, rows: list[Any]) -> list[Any]:
        """The rows its client gives, a FixedString (a code of one length) as text: the client gives its bytes, zeros at the end. Bytes that are
        no text (a hash) stay bytes."""
        def text(v: Any) -> Any:
            try:
                return v.rstrip(b"\0").decode() if isinstance(v, bytes) else v
            except UnicodeDecodeError:
                return v
        return [tuple(map(text, r)) for r in rows] if any(isinstance(v, bytes) for r in rows for v in r) else rows

    def joined_outside(self, sql: str) -> str:
        return sql + " SETTINGS join_use_nulls = 1"

    def finish(self, sql: Piece) -> str:
        # standard LEFT JOIN semantics (NULL for unmatched rows) for this statement, whatever the session says; with
        # GROUPING SETS, a key added up is NULL as in SQL, not its type's default value (0, '')
        out = super().finish(sql)
        if not self.translates:
            return out
        own = re.search(rf" SETTINGS {BY_COLUMN} = 1$", out)      # the statement's own SELECT has one already (_columns_not_aliases)
        return out + ("," if own else " SETTINGS") + " join_use_nulls = 1" + (", group_by_use_nulls = 1" if "GROUPING SETS" in out else "") + (LARGER if len(out) > LARGE else "")


# limits of the server a large statement passes: of a forecast that looks for a season, 105 000 characters, 10 000 steps of optimisation (code 572; with the
# limit raised the answer comes in 5 s); of drawn requests, 50 000 nodes (code 168). Raised in the statement, where it is large
LARGE = 40_000
LARGER = ", query_plan_max_optimizations_to_apply = 1000000, max_ast_elements = 1000000, max_expanded_ast_elements = 5000000"
BY_COLUMN = "prefer_column_name_to_alias"
WINDOW_FUNNEL = "__window_funnel"     # windowFunnel(window)(t, cond1, ...) as one function the statement's DuckDB SQL can hold
QUANTILES_GK = "__quantiles_gk"       # quantilesGK(accuracy, rank, ...)(x) likewise


@on(exp.Anonymous)
def _window_funnel(node: exp.Expr) -> exp.Expr:
    """__window_funnel(window, t, cond1, ...) -> ClickHouse's parametric aggregate windowFunnel(window)(t, cond1, ...), and
    __quantiles_gk(x, rank, ...) -> quantilesGK(SUMMARY, rank, ...)(x)."""
    if isinstance(node, exp.Anonymous) and node.name == QUANTILES_GK:
        x, *ranks = node.expressions
        return exp.ParameterizedAgg(this=exp.to_identifier("quantilesGK"), expressions=[exp.Literal.number(SUMMARY), *(r.copy() for r in ranks)], params=[x.copy()])
    if not (isinstance(node, exp.Anonymous) and node.name == WINDOW_FUNNEL):
        return node
    window, *args = node.expressions
    return exp.ParameterizedAgg(this=exp.to_identifier("windowFunnel"), expressions=[window.copy()], params=[a.copy() for a in args])


@on(exp.Select)
def _named_columns(node: exp.Expr) -> exp.Expr:
    """`SELECT a.k0 FROM a JOIN b` as `SELECT a.k0 AS k0`: where both have a k0, ClickHouse calls the column "a.k0", and the query
    around it finds no k0 (code 47, "Identifier 'e.k0' cannot be resolved from subquery with name e")."""
    if isinstance(node, exp.Select) and node.args.get("joins"):
        node.set("expressions", [exp.alias_(c, c.this.copy()) if isinstance(c, exp.Column) and c.table and isinstance(c.this, exp.Identifier) else c
                                 for c in node.expressions])
    return node


@on(exp.Select)
def _columns_not_aliases(node: exp.Expr) -> exp.Expr:
    """`SELECT max(q) AS q, sum(s - q) FROM k` as `SELECT max(q) AS q, sum(s - k.q)`: a name without its table is the column first in
    a SELECT's list, WHERE and GROUP BY, and ClickHouse takes the alias of the same SELECT for it where there is one: an aggregate
    inside an aggregate (codes 43 and 184), or without a word another number (`SELECT a + 1 AS a, a * 2 AS b`). HAVING and ORDER BY
    take the alias first in DuckDB too, and stay. Over a join nobody knows whose column it is: that SELECT gets ClickHouse's setting
    for it, which reads HAVING and ORDER BY by the column as well, so there the alias is written out."""
    from_ = node.args.get("from_") if isinstance(node, exp.Select) else None
    if from_ is None:
        return node
    aliased = {e.alias: e.this for e in node.expressions if isinstance(e, exp.Alias) and not (isinstance(e.this, exp.Column) and e.this.name == e.alias)}
    read = [c for part in (*node.expressions, node.args.get("where"), node.args.get("group")) if part is not None
            for c in _own_columns(part) if not c.table and c.name in aliased]
    if read and not node.args.get("joins"):
        for c in read if from_.this.alias_or_name else ():
            c.set("table", exp.to_identifier(from_.this.alias_or_name))
    elif read:
        for part in (node.args.get("having"), node.args.get("order")):
            for c in _own_columns(part) if part is not None else ():
                if not c.table and c.name in aliased:
                    c.replace(exp.Paren(this=aliased[c.name].copy()))
        node.set("settings", [exp.EQ(this=exp.column(BY_COLUMN), expression=exp.Literal.number(1))])
    return node


def _own_columns(node: exp.Expr) -> list[exp.Column]:
    """The columns of an expression of a SELECT, not those of the queries inside it."""
    if isinstance(node, exp.Column):
        return [node]
    if isinstance(node, exp.Query):
        return []
    return [col for v in node.args.values() for c in (v if isinstance(v, list) else [v]) if isinstance(c, exp.Expr) for col in _own_columns(c)]


# what gives the default of its argument's type (0, '', 1970-01-01, nan) where SQL gives NULL: a neighbour past the edge, an empty frame, no rows
OVER_NOTHING = (exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue, exp.First, exp.Last, exp.AnyValue, exp.ArgMax, exp.ArgMin, exp.Median,
                exp.Quantile, exp.Stddev, exp.StddevSamp, exp.StddevPop, exp.Variance, exp.VariancePop)


@on(*OVER_NOTHING)
def _empty_over_nothing(node: exp.Expr) -> exp.Expr:
    """lead(x) as lead(toNullable(x)), and its kin. ClickHouse has a NULL to give only when the argument's type holds one, and a
    number the statement writes itself, a count, or a column of a table made without Nullable does not: `coalesce(lead(i), end)`,
    where the next run of a customer's rows starts, was 0 after the last one, and a feature table of several dates lost it."""
    if isinstance(node, OVER_NOTHING) and not (isinstance(node.this, exp.Anonymous) and node.this.name == "toNullable"):
        node.set("this", exp.Anonymous(this="toNullable", expressions=[node.this.copy()]))
    return node


@on(exp.Cast)
def _ch_null_operand(node: exp.Expr) -> exp.Expr:
    """A constant NULL that arithmetic reads, as a column: ClickHouse 26.11 folds `NULL + x` to a constant in the plan's
    header while the rows have a column, and a WHERE (or HAVING) over it fails: "Cannot convert column ... because it is
    non constant in source stream but must be constant in result" (code 44). A measure that cannot be computed in a
    request (a cohort too young for its life window) is such a NULL inside a formula."""
    if not (isinstance(node, exp.Cast) and isinstance(node.this, exp.Null)):
        return node
    parent = node.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if isinstance(parent, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Nullif)):
        # an empty number is of the smallest number's type (empty_t): `count - NULL` is then a whole number, as in the rows it stands under
        return exp.Anonymous(this="materialize", expressions=[exp.cast(exp.Null(), exp.DataType(this=SMALLEST)) if node.to.is_type(exp.DType.DOUBLE) else node.copy()])
    return node


@on(exp.In)
def _in_of_columns(node: exp.Expr) -> exp.Expr:
    """`x IN (1, y)` as `x = 1 OR x = y`: ClickHouse before 26 takes a list of constants only (code 1; a model's own SQL writes such a list)."""
    if not isinstance(node, exp.In) or not any(find(e, exp.Column) for e in node.expressions):
        return node
    return exp.paren(exp.or_(*(exp.EQ(this=node.this.copy(), expression=e.copy()) for e in node.expressions), copy=False), copy=False)


@on(exp.Select)
def _signed_numbers(node: exp.Expr) -> exp.Expr:
    """The numbers 0 .. 99,999 made of digits crossed (builder/sql.py, count_to_t) as an INTEGER: 0 is a UInt8 and the sum a UInt64, which before 26.9 joins no signed
    number (code 386)."""
    if isinstance(node, exp.Select) and len(node.expressions) == 1 and isinstance(made := node.expressions[0], exp.Alias) and made.alias == "n" and isinstance(made.this, (exp.Add, exp.Mul)):
        read = list(made.this.find_all(exp.Column))
        if read and all(c.name == "n" for c in read):
            made.set("this", exp.cast(made.this, sql_type("INTEGER")))
    return node


@on(exp.Join)
def _joined_on_one(node: exp.Expr) -> exp.Expr:
    """A probe's join on the constant both sides have (`p.__probe_j = n.__probe_j`, probe.py) as ON TRUE: 26.8 finds no key in an equality of two constants (code 403)."""
    if isinstance(node, exp.Join) and isinstance(held := node.args.get("on"), exp.EQ) and all(isinstance(x, exp.Column) and x.name == "__probe_j" for x in (held.this, held.expression)):
        node.set("on", exp.true())
    return node


@on(exp.Alias)
def _signed_places(node: exp.Expr) -> exp.Expr:
    """The place of a row among its peers (`__p`, peers.py) as a signed number: a running sum of ones is a UInt64, and it is joined to a place counted from another."""
    if isinstance(node, exp.Alias) and node.alias == "__p" and isinstance(node.this, exp.Window):
        node.set("this", exp.cast(node.this, sql_type("BIGINT")))
    return node


@on(exp.Select)
def _keys_that_can_be_empty(node: exp.Expr) -> exp.Expr:
    """The keys of GROUPING SETS read from a subquery that makes each Nullable: before 26.8 `group_by_use_nulls` left a key that cannot hold NULL at its type's
    default in the total row ('' for no department), or GROUPING() did not find it (code 36)."""
    group, source = node.args.get("group"), node.args.get("from_")
    if not isinstance(node, exp.Select) or group is None or not find(group, exp.GroupingSets) or source is None or node.args.get("joins") or not isinstance(source.this, (exp.Table, exp.Subquery)):
        return node
    name = source.this.alias_or_name
    keys = {c.name: c for c in group.find_all(exp.Column) if c.table in ("", name)}
    if not keys or not name:
        return node
    empty = [exp.alias_(exp.Anonymous(this="toNullable", expressions=[exp.column(c.this.copy())]), c.this.copy()) for c in keys.values()]
    inner = exp.select(exp.Star(replace=empty)).from_(source.this.copy(), copy=False)
    source.set("this", exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(name))))
    return node


@on(exp.Concat)
def _texts_of_a_concat(node: exp.Expr) -> exp.Expr:
    """The parts of a concat as texts: an empty one is written coalesce(x, ''), and ClickHouse before 26 has no common type of a number and a text (code 386)."""
    if not isinstance(node, exp.Concat):
        return node
    node.set("expressions", [exp.cast(e, sql_type("VARCHAR")) if isinstance(e.unnest(), exp.Column) else e for e in node.expressions])
    return node


@on(exp.StartsWith)
def _prefix(node: exp.Expr) -> exp.Expr:
    """starts_with(x, 'co') as x LIKE 'co%', its own % and _ escaped: startsWith refuses an Enum (a status, code 43), LIKE reads one,
    and the index of a text by its prefix as startsWith does."""
    if isinstance(node, exp.StartsWith) and isinstance(p := node.expression, exp.Literal) and p.is_string:
        return exp.Like(this=node.this, expression=exp.Literal.string(re.sub(r"([\\%_])", r"\\\1", p.this) + "%"))
    return node


@on(exp.Select)
def _names_apart(node: exp.Expr) -> exp.Expr:
    """`SELECT t.*, f.v FROM t LEFT JOIN (SELECT k AS k, ...) AS f`: a name both sides have is `t.k` in the columns of `t.*` here, and the statement around finds no
    `k` ("Unknown expression identifier": a fact whose rows count others by their own columns, `pairs`). The joined subquery's names are made its own."""
    if not isinstance(node, exp.Select) or not node.args.get("joins"):
        return node
    starred = {e.table for e in node.expressions if isinstance(e, exp.Column) and isinstance(e.this, exp.Star)}
    if not starred:
        return node
    for join in node.args["joins"]:
        sub = join.this
        if not (isinstance(sub, exp.Subquery) and isinstance(sub.this, exp.Select)) or sub.alias in starred:
            continue
        names = {e.alias_or_name: f"__{sub.alias}_{e.alias_or_name}" for e in sub.this.expressions if e.alias_or_name and not e.alias_or_name.startswith("__")}
        for e in list(sub.this.expressions):
            if e.alias_or_name in names:
                e.replace(exp.alias_(e.this if isinstance(e, exp.Alias) else e.copy(), names[e.alias_or_name]))
        for c in find(node, exp.Column):
            if c.table == sub.alias and c.name in names and c.parent_select is node:
                if c.parent is node:                # shown by the select under its own name
                    c.replace(exp.alias_(exp.column(names[c.name], sub.alias), c.name))
                else:
                    c.set("this", exp.to_identifier(names[c.name]))
    return node
