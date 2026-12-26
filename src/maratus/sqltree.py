"""SQL built as a tree (sqlglot expressions) instead of text: the typed layer builders call (docs/design/sql-tree.md).

Each function returns the node sqlglot's parser makes of the same SQL in DuckDB's dialect, so a statement built here
is the statement a text would parse to, and `finish` writes it for any database without printing and parsing it again.
A value from a request is a literal node (`lit`), never text spliced into SQL.

What a model writes in SQL (a measure's or a dimension's expression, a condition, a table) is text: it stands in a tree
as a `Text` leaf, printed as it is for DuckDB and parsed in place for the other databases (`tree_of`).

A data type is parsed once per name and dialect and copied after (`sql_type`): sqlglot parses a type given as text
each time it is asked (`exp.cast(x, "DOUBLE")`, `is_type("date")`), some 600 small parses for one statement.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from functools import cache, lru_cache
from typing import Any, ClassVar, Literal, TypeVar, assert_never

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import DialectType
from sqlglot.dialects.duckdb import DuckDB as _DuckDB

from .expressions import parsed

E = TypeVar("E", bound=exp.Expr)


class Text(exp.Expression):
    """A piece of DuckDB SQL that is not built as a tree: the model's own expression."""
    arg_types: ClassVar[dict[str, bool]] = {"this": True}
    _hash_raw_args: ClassVar[bool] = True      # two texts are one piece only when they are the same, letter case too ('de' is not 'DE')


class Relation(Text):
    """A relation written as text, read where FROM reads one (`relation`): a model's table (a name, a file, a query) and
    its alias."""


Piece = str | exp.Expr          # DuckDB SQL as text (what a model writes) or a tree
Value = str | int | float | bool | dt.date | None
Frame = Literal["running", "before"]      # ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW; ... AND 1 PRECEDING
How = Literal["JOIN", "LEFT", "INNER", "CROSS", "FULL"]        # JOIN ... ON, LEFT JOIN ... ON, INNER JOIN ... ON, CROSS JOIN, FULL OUTER JOIN ... ON
Compare = Literal["=", "<>", "<", "<=", ">", ">="]
_DUCKDB = _DuckDB()             # one instance: exp.func makes a new one of a name at every call
_COMPARE: dict[Compare, type[exp.Binary]] = {"=": exp.EQ, "<>": exp.NEQ, "<": exp.LT, "<=": exp.LTE, ">": exp.GT, ">=": exp.GTE}


def once(x: E) -> E:
    """The node itself for the first place it is written in, a copy for every other: a node stands in one place of a tree
    (`finish` replaces nodes through their parent), and most pieces are written once."""
    return x if x.parent is None else x.copy()


def piece(x: Piece) -> exp.Expr:
    """A piece of a statement as a node: a tree as it is (a copy when it stands in a tree already), text as a Text leaf
    (parsed only if another database needs it). Every function here takes its pieces so."""
    return Text(this=x) if isinstance(x, str) else once(x)


def fresh(x: Piece) -> exp.Expr:
    """A node of x of its own, for a piece the caller changes or writes again itself: a tree copied, text as a new Text leaf."""
    return Text(this=x) if isinstance(x, str) else x.copy()


def relation(sql: str) -> Relation:
    """A relation of FROM or a JOIN as DuckDB's text, `orders AS o`, `read_parquet('x.parquet') AS o`, `(SELECT ...) AS o`:
    printed as it is for DuckDB, parsed as FROM reads it for the others (a text piece elsewhere is read as an expression)."""
    return Relation(this=sql)


def name(n: str, quoted: bool = True) -> exp.Identifier:
    """A name of a column, a table or an alias: quoted (the engine's own names, which may hold any character) or not."""
    return exp.Identifier(this=n, quoted=quoted)


def col(n: str, table: str | None = None, quoted: bool = True) -> exp.Column:
    """A column, maybe of a table (the table's alias is the engine's own, unquoted: `s."revenue"`)."""
    return exp.Column(this=name(n, quoted), table=name(table, False) if table else None)


def star(table: str | None = None) -> exp.Expr:
    """`*`, or `t.*`."""
    return exp.Column(this=exp.Star(), table=name(table, False)) if table else exp.Star()


def lit(value: Value) -> exp.Expr:
    """A value of a request as a literal node: text, a number, true or false, a date, or NULL."""
    match value:
        case None:
            return exp.Null()
        case bool():
            return exp.Boolean(this=value)
        case int() | float():
            return exp.Literal.number(value)
        case str():
            return exp.Literal.string(value)
        case dt.date():
            return exp.Cast(this=exp.Literal.string(value.isoformat()), to=sql_type("DATE"))


def alias(x: Piece, as_: str, quoted: bool = True) -> exp.Alias:
    """`x AS "name"`."""
    return exp.Alias(this=piece(x), alias=name(as_, quoted))


def cast(x: Piece, type_: str, dialect: DialectType = "duckdb") -> exp.Cast:
    """`CAST(x AS type)`, the type written in the dialect (DuckDB's by default: its TIMESTAMP is one without a zone,
    VARCHAR its TEXT, as its parser reads them)."""
    return exp.Cast(this=piece(x), to=sql_type(type_, dialect))


def paren(x: Piece) -> exp.Paren:
    return exp.Paren(this=piece(x))


def not_(x: Piece) -> exp.Not:
    return exp.Not(this=piece(x))


def and_(*xs: Piece) -> exp.Expr:
    """x AND y AND ..., left to right as the parser reads it (no parentheses added)."""
    return _chain(exp.And, xs)


def or_(*xs: Piece) -> exp.Expr:
    return _chain(exp.Or, xs)


def compare(a: Piece, op: Compare, b: Piece) -> exp.Expr:
    return _COMPARE[op](this=piece(a), expression=piece(b))


def is_null(x: Piece) -> exp.Is:
    """x IS NULL (NOT of it: x IS NOT NULL, as the parser reads it)."""
    return exp.Is(this=piece(x), expression=exp.Null())


def plus(a: Piece, b: Piece) -> exp.Add:
    return exp.Add(this=piece(a), expression=piece(b))


def minus(a: Piece, b: Piece) -> exp.Sub:
    return exp.Sub(this=piece(a), expression=piece(b))


def times(a: Piece, b: Piece) -> exp.Mul | exp.Div:
    """a * b as its text is read: b = x / y without parentheses is (a * x) / y, so a rule finds the operands a parser would."""
    right = piece(b)
    if not isinstance(right, (exp.Mul, exp.Div)):
        return exp.Mul(this=piece(a), expression=right)
    if right is b:           # changed below: a copy, the caller may write b again
        right = right.copy()
    first = right
    while isinstance(first.this, (exp.Mul, exp.Div)):
        first = first.this
    first.set("this", exp.Mul(this=piece(a), expression=first.this.pop()))
    return right


def div(a: Piece, b: Piece) -> exp.Div:
    """a / b as DuckDB reads it: a division of floats (an integer by an integer too, DuckDB's `/`), not guarded against
    zero. sqlglot writes it for each database as such a division; a caller that may divide by 0 writes nullif itself."""
    return exp.Div(this=piece(a), expression=piece(b), typed=False, safe=False)


def neg(x: Piece) -> exp.Neg:
    return exp.Neg(this=piece(x))


def power(a: Piece, b: Piece) -> exp.Pow:
    return exp.Pow(this=piece(a), expression=piece(b))


def exp_(x: Piece) -> exp.Exp:
    """e to the power x (`exp`: the name of sqlglot's module here)."""
    return exp.Exp(this=piece(x))


def ln(x: Piece) -> exp.Ln:
    return exp.Ln(this=piece(x))


def sqrt(x: Piece) -> exp.Sqrt:
    return exp.Sqrt(this=piece(x))


def concat(*xs: Piece) -> exp.Expr:
    """x || y || ..., text joined (empty when one is), left to right as the parser reads it."""
    out = piece(xs[0])
    for x in xs[1:]:
        out = exp.DPipe(this=out, expression=piece(x), safe=True)
    return out


def interval(n: int, unit: str) -> exp.Interval:
    """INTERVAL 'n unit' as DuckDB reads it (n as text, the unit a keyword)."""
    return exp.Interval(this=exp.Literal.string(str(n)), unit=exp.var(unit.upper()))


def one_of(x: Piece, values: Sequence[Piece]) -> exp.In:
    """x IN (values)."""
    return exp.In(this=piece(x), expressions=[piece(v) for v in values])


def not_distinct(a: Piece, b: Piece) -> exp.NullSafeEQ:
    """a IS NOT DISTINCT FROM b (equal, or both empty). A builder writes the dialect's `same_t`, which may write it otherwise."""
    return exp.NullSafeEQ(this=piece(a), expression=piece(b))


def agg(fn: str, x: Piece | None = None, where: Piece | None = None, distinct: bool = False) -> exp.Expr:
    """An aggregate: fn(x), fn(DISTINCT x), count(*) (no x), and with `where` only over the rows it holds: fn(x) FILTER
    (WHERE ...), which sqlglot writes as each database allows (a CASE or an IIF inside the aggregate where there is no
    FILTER)."""
    arg: exp.Expr = exp.Star() if x is None else exp.Distinct(expressions=[piece(x)]) if distinct else piece(x)
    out = exp.func(fn, arg, dialect=_DUCKDB, copy=False)
    return out if where is None else exp.Filter(this=out, expression=exp.Where(this=piece(where)))


def func(fn: str, *args: Piece) -> exp.Expr:
    """A function call, as the class sqlglot knows it by (max -> Max, coalesce -> Coalesce) or an anonymous one."""
    return exp.func(fn, *(piece(a) for a in args), dialect=_DUCKDB, copy=False)


def case(when_then: Sequence[tuple[Piece, Piece]], else_: Piece | None = None) -> exp.Case:
    """CASE WHEN c THEN v ... [ELSE e] END."""
    return exp.Case(ifs=[exp.If(this=piece(c), true=piece(v)) for c, v in when_then], default=piece(else_) if else_ is not None else None)


def ordered(x: Piece, desc: bool | None = None, nulls_last: bool = True) -> exp.Ordered:
    """A key of ORDER BY: DESC (True), ASC written (False) or neither (None); NULLS LAST (DuckDB's default, as the parser
    reads it without NULLS) or NULLS FIRST."""
    return exp.Ordered(this=piece(x), desc=desc, nulls_first=not nulls_last)


def window(fn: Piece, partition: Sequence[Piece] = (), order: Sequence[exp.Ordered] = (), frame: Frame | None = None) -> exp.Window:
    """fn OVER (PARTITION BY ... ORDER BY ... [frame])."""
    spec = exp.WindowSpec(kind="ROWS", start="UNBOUNDED", start_side="PRECEDING", end="CURRENT ROW" if frame == "running" else lit(1)) if frame else None
    if spec is not None and frame == "before":
        spec.set("end_side", "PRECEDING")
    return exp.Window(this=piece(fn), partition_by=[piece(p) for p in partition] or None, order=exp.Order(expressions=[once(o) for o in order]) if order else None,
                      spec=spec, over="OVER")


def table(n: str, as_: str | None = None) -> exp.Table:
    """A table or a CTE of the statement by its name (the engine's own, unquoted), maybe with an alias: `rows AS q`. A
    relation in FROM or a JOIN is a node (table, subquery): a text piece there would be read as an expression."""
    return exp.Table(this=name(n, False), alias=exp.TableAlias(this=name(as_, False)) if as_ else None)


def join(rel: Piece, on: Piece | None = None, how: How = "JOIN") -> exp.Join:
    """A join of a relation (`table`, `subquery`) to the rows before it: JOIN, LEFT JOIN, INNER JOIN or FULL OUTER JOIN ... ON, CROSS JOIN."""
    out = exp.Join(this=piece(rel))
    match how:
        case "LEFT":
            out.set("side", "LEFT")
        case "INNER" | "CROSS":
            out.set("kind", how)
        case "FULL":
            out.set("side", "FULL")
            out.set("kind", "OUTER")
        case "JOIN":
            pass
        case _:
            assert_never(how)
    if on is not None:
        out.set("on", piece(on))
    return out


def subquery(body: Piece, as_: str) -> exp.Subquery:
    """(body) alias, a query read in FROM."""
    return exp.Subquery(this=piece(body), alias=exp.TableAlias(this=name(as_, False)))


def select(columns: Sequence[Piece], from_: Piece | None = None, where: Piece | None = None, group_by: Sequence[Piece] = (),
           order_by: Sequence[exp.Ordered] = (), limit: int | None = None, joins: Sequence[exp.Join] = (), distinct: bool = False,
           having: Piece | None = None) -> exp.Select:
    """SELECT [DISTINCT] columns [FROM from_ joins] [WHERE ...] [GROUP BY ...] [HAVING ...] [ORDER BY ...] [LIMIT n]."""
    out = exp.Select(expressions=[piece(c) for c in columns])
    if distinct:
        out.set("distinct", exp.Distinct())
    if from_ is not None:
        out.set("from_", exp.From(this=piece(from_)))
    if joins:
        out.set("joins", [once(j) for j in joins])
    if where is not None:
        out.set("where", exp.Where(this=piece(where)))
    if group_by:
        out.set("group", exp.Group(expressions=[piece(g) for g in group_by]))
    if having is not None:
        out.set("having", exp.Having(this=piece(having)))
    if order_by:
        out.set("order", exp.Order(expressions=[once(o) for o in order_by]))
    if limit is not None:
        out.set("limit", exp.Limit(expression=exp.Literal.number(limit)))
    return out


def cte(n: str, body: Piece, materialized: bool | None = None) -> exp.CTE:
    """name AS (body), a common table expression; `materialized`: AS MATERIALIZED (True), AS NOT MATERIALIZED (False),
    or neither (None): the dialect's `once_t`, `held_once_t`, `computed_once_t`, `rows_once_t` say which."""
    out = exp.CTE(this=piece(body), alias=exp.TableAlias(this=name(n, False)))
    if materialized is not None:
        out.set("materialized", materialized)
    return out


def union_all(parts: Sequence[Piece]) -> exp.Expr:
    """a UNION ALL b UNION ALL c, nested to the left as the parser reads it."""
    out = piece(parts[0])
    for p in parts[1:]:
        out = exp.Union(this=out, expression=piece(p), distinct=False)
    return out


def _chain(kind: type[exp.Connector], xs: Sequence[Piece]) -> exp.Expr:
    out = piece(xs[0])
    for x in xs[1:]:
        right, rest = piece(x), []
        while isinstance(right, kind):       # x OR (y OR z) is written x OR y OR z, and read (x OR y) OR z
            rest.append(right.expression)
            right = right.this
        for y in (right, *reversed(rest)):
            out = kind(this=out, expression=once(y))     # a copy of a part of x: the caller may write x again
    return out


# ---- a statement: text for DuckDB, a tree for the others ----------------------------------------------------------

class _DuckDBPieces(_DuckDB):
    """DuckDB's SQL with Text leaves written as they are, and the names of functions sqlglot does not know as they were
    given: the engine's marks (__steady, __moment, __window_funnel) and the functions of a database whose names have a
    case (ClickHouse's materialize, toDateTime64) are read back by name when the text is parsed for another database. A name
    written without quotes gets none, a reserved word neither: quoted, another database would read it in its case."""
    NORMALIZE_FUNCTIONS = False

    class Generator(_DuckDB.Generator):  # type: ignore[misc, valid-type]  # sqlglot declares a dialect's Generator as an attribute; its dialects extend it so
        RESERVED_KEYWORDS: ClassVar[set[str]] = set()       # none quoted: `t.At` of a model stays `t.At`, a name of any case to PostgreSQL
        TRANSFORMS = {**_DuckDB.Generator.TRANSFORMS, Text: lambda self, e: e.this, Relation: lambda self, e: e.this}  # noqa: RUF012 — the way sqlglot dialects are extended


def duckdb_text(sql: Piece, copy: bool = True) -> str:
    """The statement in DuckDB's SQL: text as it is, a tree printed (its Text leaves as they are). `copy`: sqlglot changes
    the tree it prints, so it prints a copy, unless the caller is done with the tree."""
    return sql if isinstance(sql, str) else sql.sql(dialect=_DuckDBPieces, copy=copy)


def print_ctes(ctes: Sequence[exp.CTE]) -> None:
    """The bodies of CTEs that two DuckDB statements share (an answer and its probe) printed in place, once for both, before
    the second statement copies them."""
    for c in ctes:
        c.set("this", Text(this=duckdb_text(c.this, copy=False)))


def ctes_of(sql: exp.Expr) -> list[exp.CTE]:
    """The CTEs of a statement's own WITH."""
    with_ = sql.args.get("with_")
    return with_.expressions if isinstance(with_, exp.With) else []


@cache
def _pieces_of(write: DialectType) -> Any:
    """The dialect `write` with Text leaves written as they are, a SELECT as it is built: a dialect's rewriting of a whole
    SELECT (Trino's of UNNEST) reads the queries in its FROM, which are text here."""
    base: Any = type(sqlglot.Dialect.get_or_raise(write))

    class Pieces(base):  # type: ignore[misc]
        NORMALIZE_FUNCTIONS = False

        class Generator(base.Generator):  # type: ignore[misc]
            TRANSFORMS = {  # noqa: RUF012 — as _DuckDBPieces
                **base.Generator.TRANSFORMS, Text: lambda self, e: e.this, Relation: lambda self, e: e.this,
                exp.Select: lambda self, e: self.select_sql(e),
            }

    return Pieces


def text_around(sql: Piece, write: DialectType) -> str:
    """A statement written around finished statements of the database `write`: its Text leaves (they are in that
    database's SQL already) as they are, the rest printed in its dialect (its DOUBLE: DOUBLE PRECISION on PostgreSQL,
    Nullable(Float64) on ClickHouse)."""
    return duckdb_text(sql) if write == "duckdb" or isinstance(sql, str) else str(sql.sql(dialect=_pieces_of(write)))


def tree_of(sql: Piece) -> exp.Expr:
    """The statement as a tree of its own: text parsed, a tree's Text leaves parsed in place (each piece once)."""
    if isinstance(sql, str):
        return sqlglot.parse_one(sql, read="duckdb")
    if isinstance(sql, Text):
        return _leaf(sql)
    for t in list(sql.find_all(Text)):
        t.replace(_leaf(t))
    return sql


def _leaf(t: Text) -> exp.Expr:
    return _parsed_leaf(t.this, isinstance(t, Relation)).copy()


@lru_cache(maxsize=4096)
def _parsed_leaf(text: str, relation_: bool) -> exp.Expr:
    """What the model writes, parsed once per process (a statement holds the same expression many times, every request of
    the model again): never handed out, a statement gets a copy."""
    if relation_:
        rel: exp.Expr = sqlglot.parse_one(f"SELECT * FROM {text}", read="duckdb").args["from_"].this
        return rel.pop()
    return parsed(text)


def texts(sql: Piece) -> str:
    """The text of a statement that is still text: all of it, or a tree's Text leaves (a search for what only the text
    builders write, such as repeated.joined's joins by a key)."""
    return sql if isinstance(sql, str) else "\n".join(n.this for n in sql.walk() if isinstance(n, Text))


def recursive(sql: Piece) -> bool:
    """Whether the statement holds a recursive CTE (WITH RECURSIVE), in text or in a tree."""
    if isinstance(sql, str):
        return "WITH RECURSIVE" in sql
    return any(isinstance(n, exp.With) and n.args.get("recursive") or isinstance(n, Text) and "WITH RECURSIVE" in n.this for n in sql.walk())


@cache
def _parsed_type(type_: str, dialect: DialectType) -> exp.DataType:
    return exp.DataType.build(type_, dialect=dialect)


def sql_type(type_: str, dialect: DialectType = None) -> exp.DataType:
    """The data type written `type_` in the dialect, a new node each time (the parsed one kept, never handed out)."""
    return _parsed_type(type_, dialect).copy()


Bound = int | Literal["UNBOUNDED", "CURRENT ROW"]          # a bound of a window's frame: a number of rows, or its edge
Side = Literal["PRECEDING", "FOLLOWING"]
Span = tuple[Bound, Side | None, Bound | None, Side | None]     # a frame: start, its side, end and its side (an end None: ROWS UNBOUNDED PRECEDING)
RUNNING: Span = ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)     # the rows up to this one
REST: Span = ("CURRENT ROW", None, "UNBOUNDED", "FOLLOWING")          # this row and those after it


def between(x: Piece, low: Piece, high: Piece) -> exp.Between:
    """x BETWEEN low AND high."""
    return exp.Between(this=piece(x), low=piece(low), high=piece(high))


def mod(a: Piece, b: Piece) -> exp.Mod:
    """a % b, as DuckDB reads it (not guarded against a zero divisor)."""
    return exp.Mod(this=piece(a), expression=piece(b), safe=False)


def framed(fn: Piece, partition: Sequence[Piece] = (), order: Sequence[exp.Ordered] = (), frame: Span | None = None,
           kind: Literal["ROWS", "RANGE"] = "ROWS") -> exp.Window:
    """fn OVER (PARTITION BY ... ORDER BY ... ROWS BETWEEN a AND b): `window` with any frame of ROWS or RANGE (`frame`: the
    parser's bounds, e.g. (7, "PRECEDING", 1, "PRECEDING"), RUNNING, REST, and ("UNBOUNDED", "PRECEDING", None, None) for
    ROWS UNBOUNDED PRECEDING)."""
    def bound(v: Bound | None) -> exp.Expr | str | None:
        return exp.Literal.number(v) if isinstance(v, int) else v

    out = window(fn, partition, order)
    if frame is not None:
        start, start_side, end, end_side = frame
        given = {"start": bound(start), "start_side": start_side, "end": bound(end), "end_side": end_side}
        out.set("spec", exp.WindowSpec(kind=kind, **{k: v for k, v in given.items() if v is not None}))
    return out


def named_cte(n: str, columns: Sequence[str], body: Piece, materialized: bool | None = None) -> exp.CTE:
    """name(c1, c2, ...) AS (body), a CTE with its columns named (a recursive CTE's)."""
    out = exp.CTE(this=piece(body), alias=exp.TableAlias(this=name(n, False), columns=[name(c, False) for c in columns]))
    if materialized is not None:
        out.set("materialized", materialized)
    return out


def in_query(x: Piece, query: Piece) -> exp.In:
    """x IN (query): a subquery in IN, as DuckDB reads it."""
    return exp.In(this=piece(x), query=exp.Subquery(this=piece(query)))


def union(parts: Sequence[Piece]) -> exp.Expr:
    """a UNION b UNION c, nested to the left as the parser reads it."""
    out = piece(parts[0])
    for p in parts[1:]:
        out = exp.Union(this=out, expression=piece(p), distinct=True)
    return out


def intersect(a: Piece, b: Piece) -> exp.Intersect:
    """a INTERSECT b: the rows both have, each once."""
    return exp.Intersect(this=piece(a), expression=piece(b), distinct=True)


def qcol(n: str, table: str | None = None) -> exp.Column:
    """A column quoted (the engine's names), optionally of a quoted table: `"s"."x"`."""
    return exp.Column(this=name(n), table=name(table) if table else None)


def qtable(n: str) -> exp.Table:
    """A table or CTE by its quoted name: `"__ne"`."""
    return exp.Table(this=name(n))


def qsubquery(body: Piece, as_: str) -> exp.Subquery:
    """(body) "alias", a query read in FROM under a quoted alias."""
    return exp.Subquery(this=piece(body), alias=exp.TableAlias(this=name(as_)))


def qcte(n: str, body: Piece) -> exp.CTE:
    """name AS (body) with the name quoted (`"__ne"`)."""
    return exp.CTE(this=piece(body), alias=exp.TableAlias(this=name(n)))


def with_(body: Piece, *ctes: exp.CTE, recursive: bool = False) -> exp.Expr:
    """body with these CTEs before it (WITH ... body), as it is without any."""
    inner = piece(body)
    if ctes:
        inner.set("with_", exp.With(expressions=[once(c) for c in ctes], recursive=recursive or None))
    return inner


def scalar(body: Piece) -> exp.Subquery:
    """(body) without an alias: a scalar subquery in an expression, or a query read in FROM."""
    return exp.Subquery(this=piece(body))


def interval_expr(x: Piece, unit: str) -> exp.Interval:
    """INTERVAL (x) unit, x an expression of a number: the parser keeps its parentheses."""
    return exp.Interval(this=paren(x), unit=exp.var(unit.upper()))


def case_of(base: Piece, when_then: Sequence[tuple[Piece, Piece]], else_: Piece | None = None) -> exp.Case:
    """CASE base WHEN c THEN v ... [ELSE e] END (a simple case, as sqlglot parses it)."""
    return exp.Case(this=piece(base), ifs=[exp.If(this=piece(c), true=piece(v)) for c, v in when_then],
                    default=piece(else_) if else_ is not None else None)


# words a column cannot be named by without quotes on one of the databases or another
RESERVED = frozenset([
    "all", "and", "any", "as", "asc", "between", "both", "by", "case", "cast", "check", "column", "constraint", "create", "cross", "current",
    "default", "delete", "desc", "distinct", "drop", "else", "end", "except", "exists", "false", "fetch", "for", "foreign", "from", "full", "grant",
    "group", "having", "in", "inner", "insert", "intersect", "into", "is", "join", "leading", "left", "like", "limit", "natural", "not", "null",
    "offset", "on", "or", "order", "outer", "primary", "references", "right", "select", "set", "some", "table", "then", "to", "trailing", "true",
    "union", "unique", "update", "user", "using", "values", "when", "where", "window", "with"])


def is_plain(n: str) -> bool:
    """Whether a name stands in SQL without quotes: a word of latin letters, digits and _, not one of SQL's own."""
    return n.isascii() and n.replace("_", "a").isalnum() and not n[0].isdigit() and n.lower() not in RESERVED


def column(n: str, table: str | None = None) -> exp.Column:
    """A column the builders write in text: quoted when written `"..."` (the engine's own names, `"__d_country"`), plain
    otherwise (`k0`), but for a name of the database that is no plain word (`Net Amount`, `select`); of `table` (unquoted, the builder's alias) when given."""
    quoted = len(n) > 1 and n[0] == n[-1] == '"'
    return col(n[1:-1] if quoted else n, table, quoted=quoted or not is_plain(n))


def aliased(x: Piece, n: str) -> exp.Alias:
    """`x AS n` with n written as the builders write it in text: plain (`k0`) or quoted (`"__d_country"`), as `column` reads it."""
    quoted = len(n) > 1 and n[0] == n[-1] == '"'
    return alias(x, n[1:-1] if quoted else n, quoted=quoted or not is_plain(n))


def extract(part: str, x: Piece) -> exp.Extract:
    """EXTRACT(part FROM x): part a keyword as written (`MONTH`)."""
    return exp.Extract(this=exp.Var(this=part), expression=piece(x))


def columns_in(x: exp.Expr) -> list[exp.Column]:
    """The columns a piece reads."""
    return list(x.find_all(exp.Column))


def grouping_sets(columns: Sequence[str], table_: str, levels: Sequence[Sequence[int]]) -> exp.GroupingSets:
    """A key of GROUP BY: GROUPING SETS ((r.k0, r.k1), (r.k0), ()): the `columns` of `table_` kept by each level (their positions)."""
    def level(js: Sequence[int]) -> exp.Expr:
        cs = [col(columns[j], table_, quoted=False) for j in js]
        return exp.Paren(this=cs[0]) if len(cs) == 1 else exp.Tuple(expressions=cs)
    return exp.GroupingSets(expressions=[level(js) for js in levels])
