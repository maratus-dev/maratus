"""Oracle Database (23ai and later) as a dialect: the statement in DuckDB's SQL, translated by sqlglot, with rules of our own
where sqlglot's Oracle is not exact or Oracle differs in meaning. The design note is docs/design/oracle.md.

What differs, and the rule for each:
- An empty string is NULL in Oracle: a key '' in the data is the empty key. A request cannot filter on '' on any
  database (allowed.py refuses it), so nothing of a request is changed.
- DATE holds a time of day: a cast to DATE truncates to the day (TRUNC), as DuckDB's does, and the client reads a DATE
  column back as a date (`fetch`).
- No IS NOT DISTINCT FROM (26ai has not either): DECODE(a, b, 1, 0) = 1, where two NULLs are equal.
- Names without quotes turn upper case, and a name may not start with `_` nor be a reserved word. DuckDB reads every
  name case aside: a plain name is written without quotes (`orders` reads ORDERS, the engine's quoted "c0" is c0), a
  reserved word quoted in upper case (`level` -> "LEVEL"), any other name quoted as it is (`__n`, `arpu@D7`).
- ROUND of a BINARY_DOUBLE rounds a half to even: through NUMBER, which rounds it away from zero as DuckDB does.
- A date plus months: ADD_MONTHS keeps a month's last day a last day (28 Feb + 1 month = 31 Mar), DuckDB keeps the day
  (28 Mar); INTERVAL fails on a day the month has not. Both are written as the earlier of ADD_MONTHS and the first of
  the month plus the days.
- GROUP BY 1 is refused unless a session setting says otherwise: the expression itself.
- BOOLEAN exists from 23ai (this dialect uses it in conditions as SQL does); a condition cast to a number is TO_NUMBER of it.
- Oracle's hard parse grows faster than the statement: what changes nothing is left out (`_shorter`), and a long
  SELECT's repeated expressions are computed once, in inline views around its source (`_factored`).
- GROUPING SETS ((k), ()) gives no totals row over no rows: total rows are a statement per level (`one_scan`).
- No product aggregate: exp(sum(ln(x))), as on PostgreSQL; a feature table's answers are translated as one statement
  (`stacks_finished`).
- An inner statement that reads a CTE of the statement around it (the rows a nested measure's windows end on) is refused
  when it names a CTE of its own as that statement does (ORA-32034), and when the CTE it reads is itself read from a
  statement with a WITH (ORA-32036, "unsupported case for inlining of query name in WITH clause"; a MATERIALIZE hint
  or a copy of the CTE inside changes nothing). Such a statement gets every CTE under a name of its own (`unique_ctes`)
  and all of them in the one WITH of the statement, each before the first that reads it, as SQL Server's always are.
- Plans: a CTE DuckDB's statement materializes takes the MATERIALIZE hint, an OR of an outer join's condition is a CASE
  (ORA-25556), the numbers of __n are a hierarchical query (docs/design/oracle.md, Speed).

The rules for dates and times are in dialect_oracle_dates.py, those that shape the plan in dialect_oracle_plans.py.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Sequence
from typing import Any, ClassVar, Literal

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect
from sqlglot.dialects.oracle import Oracle as _Oracle
from sqlglot.transforms import move_ctes_to_top_level

from . import sqltree as t
from .dialect import DuckDB, Name, _texts
from .dialect_factored import _factored
from .dialect_functions import ORACLE as ORACLE_FUNCTIONS
from .dialect_functions import WHOLE_TEXT, whole_text
from .dialect_names import reads_outer, shared_ctes, unique_ctes
from .dialect_oracle_dates import _dates, _f, _intervals, _shorter, _strftime
from .dialect_oracle_plans import SEQUENCE, _days_lateral, _inside, _keys_apart, _materialized, _numbers_cte, _sequence, _unpushed
from .dialect_parts_tables import ORACLE as ORACLE_PARTS
from .dialect_sketches import ORACLE
from .dialect_zones import utc_by_offsets
from .sqltree import Piece, sql_type
from .walks import find, on, rewritten

ORACLE_TYPES = {exp.DType.DOUBLE: "BINARY_DOUBLE", exp.DType.FLOAT: "BINARY_FLOAT", exp.DType.INT: "NUMBER(10)",
                exp.DType.BIGINT: "NUMBER(19)", exp.DType.SMALLINT: "NUMBER(5)", exp.DType.TINYINT: "NUMBER(3)",
                exp.DType.INT128: "NUMBER(38)", exp.DType.UBIGINT: "NUMBER(20)", exp.DType.UINT: "NUMBER(10)",
                exp.DType.BOOLEAN: "BOOLEAN", exp.DType.TEXT: "VARCHAR2(4000)"}


class _OracleSQL(_Oracle):
    """sqlglot's Oracle with the types this engine's statements cast to (a DOUBLE is BINARY_DOUBLE, not NUMBER's DOUBLE
    PRECISION; a text with no length VARCHAR2(4000), not a CLOB that cannot be grouped), PERCENTILE_CONT with its
    WITHIN GROUP, an equality where two NULLs are equal, and md5 as text."""

    class Generator(_Oracle.Generator):  # type: ignore[misc, valid-type]  # sqlglot declares a dialect's Generator as an attribute
        TYPE_MAPPING = {**_Oracle.Generator.TYPE_MAPPING, **ORACLE_TYPES}  # noqa: RUF012 — the way sqlglot dialects are extended
        TRANSFORMS = {  # noqa: RUF012
            **_Oracle.Generator.TRANSFORMS,
            exp.PercentileCont: lambda self, e: f"PERCENTILE_CONT({self.sql(e, 'expression')}) WITHIN GROUP (ORDER BY {self.sql(e, 'this')})",
            exp.ApproxQuantile: lambda self, e: f"APPROX_PERCENTILE({self.sql(e, 'quantile')}) WITHIN GROUP (ORDER BY {self.sql(e, 'this')})",
            exp.Anonymous: lambda self, e: whole_text(self.sql(e.expressions[0])) if e.name == WHOLE_TEXT else self.anonymous_sql(e),
            exp.TryCast: lambda self, e: (f"CAST({self.sql(e, 'this')} AS {self.sql(e, 'to')} DEFAULT NULL ON CONVERSION ERROR"
                                          # the language for a month's name only: with it the cast stops inside JSON_ARRAY (whole_text), ORA-43918, ORA-00939
                                          + (f", {self.sql(form)}{', ' + chr(39) + 'NLS_DATE_LANGUAGE=ENGLISH' + chr(39) if 'MON' in form.name else ''})"
                                             if (form := e.args.get("format")) is not None else ")")),
            exp.NullSafeEQ: lambda self, e: f"DECODE({self.sql(e, 'this')}, {self.sql(e, 'expression')}, 1, 0) = 1",
            exp.Concat: lambda self, e: "(" + " || ".join(self.sql(a) for a in e.expressions) + ")",    # a NULL as '', as DuckDB's concat
            exp.NullSafeNEQ: lambda self, e: f"DECODE({self.sql(e, 'this')}, {self.sql(e, 'expression')}, 1, 0) = 0",
            # md5 as DuckDB's, 32 lower-case hex digits (a sample's hash, `hash8`): STANDARD_HASH of the text's bytes in the
            # database's character set (AL32UTF8: UTF-8); '' is NULL in Oracle, so no key is ''
            exp.MD5: lambda self, e: f"LOWER(RAWTOHEX(STANDARD_HASH({self.sql(e, 'this')}, 'MD5')))",
        }

        def lateral_sql(self, expression: exp.Lateral) -> str:
            # a table's alias takes no AS in Oracle
            alias = expression.args.get("alias")
            return f"LATERAL {self.sql(expression, 'this')}" + (f" {self.sql(alias, 'this')}" if alias else "")

        def datatype_sql(self, expression: exp.DataType) -> str:
            if expression.this in (exp.DType.VARCHAR, exp.DType.NVARCHAR) and not expression.expressions:
                return "VARCHAR2(4000)"
            return str(super().datatype_sql(expression))


IN_LIST = 1000                      # the values of one IN list Oracle takes


class Oracle(DuckDB):
    name: ClassVar[Name] = "oracle"
    shared_rows: ClassVar[bool] = False
    writes_once: ClassVar[bool] = False
    ordered_first: ClassVar[bool] = False
    sorted_blocks: ClassVar[bool] = False
    walks = "path"               # a recursive step takes no DISTINCT (ORA-32486); a path past 4000 characters is an error
    write: ClassVar[str | type[_Dialect]] = _OracleSQL
    functions = ORACLE_FUNCTIONS
    zones_nest = False
    parts = ORACLE_PARTS
    time_travel = False             # flashback queries (AS OF SCN) read undo, not a catalog's snapshots
    rounds = True
    numeric = "NUMBER"
    max_name = 128                  # 128 bytes from 12.2 (30 before)
    sketches = ORACLE
    approximation = "APPROX_COUNT_DISTINCT, HyperLogLog: a few percent off, more on small counts"

    def day_sketch_t(self, x: Piece) -> exp.Expr:
        return t.func("APPROX_COUNT_DISTINCT_DETAIL", x)

    def merged_t(self, sketch: Piece) -> exp.Expr:
        return t.func("coalesce", t.func("TO_APPROX_COUNT_DISTINCT", t.func("APPROX_COUNT_DISTINCT_AGG", sketch)), t.lit(0))

    def comments(self, names: list[str]) -> str:
        # a name without quotes is kept in upper case: looked up so, and given back as the engine wrote it
        return f"SELECT lower(table_name), comments FROM user_tab_comments WHERE table_name IN ({_texts([n.upper() for n in names])})"

    def replace_as(self, what: Literal["VIEW", "TABLE"], name: str, sql: str, comment: str | None = None) -> list[str]:
        # a view's comment is set as a table's; a comment holds 4 000 bytes at most
        n = exp.to_identifier(name).transform(_quote).sql(dialect=_OracleSQL)
        out = [f"DROP {what} IF EXISTS {n}", f"CREATE {what} {n} AS {sql}"]
        if comment is None:
            return out
        text = comment.encode("utf-8")[:4000].decode("utf-8", errors="ignore")
        return [*out, f"COMMENT ON TABLE {n} IS {_texts([text])}"]

    def one_of_t(self, x: Piece, values: Sequence[Piece]) -> exp.Expr:
        # an IN list holds at most 1 000 values (ORA-01795): a longer one as lists of 1 000 joined by OR
        if len(values) <= IN_LIST:
            return super().one_of_t(x, values)
        return t.paren(t.or_(*(super(Oracle, self).one_of_t(t.fresh(x), values[i:i + IN_LIST]) for i in range(0, len(values), IN_LIST))))

    def sequence(self, upto: str) -> str:
        # no range(): the rows of a hierarchical query, written once the statement is Oracle's (_sequence)
        return f"(SELECT n FROM {SEQUENCE}({upto}) AS s(n))"

    def numbers(self, digits: int) -> str | None:
        return f"(SELECT s.n - 1 AS n FROM {SEQUENCE}({10 ** digits}) AS s(n))"

    def product_over_t(self, x: Piece, over: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
        return t.exp_(over(t.agg("sum", t.ln(x))))          # no product aggregate (LN and EXP), as on PostgreSQL

    # numbers_to generates each row's numbers in a LATERAL subquery. Joined on n.n <= n, the 100 000 numbers of __n were
    # read for every row (a nested loop): the differential test's days of subscriptions by agency and month, to_date(week),
    # with totals, past 120 s on the test data; generated for each row 0.37 s, best of 3 (bench/choices.py oracle lateral_numbers=false)
    lateral_numbers: ClassVar[bool] = True
    one_scan = False           # GROUPING SETS ((k), ()) over no rows gives no row, not the totals row: each level its own statement
    # a feature table's answers stacked in DuckDB's SQL and translated as one statement: the stack's own SQL (a text cast
    # to a date, a subquery's alias after AS) is DuckDB's, which Oracle does not read (ORA-00907)
    stacks_finished = False
    # a long SELECT's repeated expressions computed once, in inline views around its source (_factored): a retail period
    # by a step of life, 200 000 characters, parsed past 70 s (ORA-04036), 15 000 characters, 0.8 s
    # (bench/choices.py oracle factored=false --parse --only retail)
    factored: ClassVar[bool] = True
    # the days of the pieces of the calendar (Builder.segments) generated up to the last one, in a LATERAL subquery
    # (_days_lateral), not cut from the 100 000 numbers of __n: Oracle merged the pieces into the statement and crossed
    # the numbers with every row of a state before the cut (bench/choices.py oracle days_lateral=false --only earned)
    days_lateral: ClassVar[bool] = True
    # every CTE in one WITH at the top, the equal ones once (dialect_names.shared_ctes): each level of total rows is a
    # statement of its own (one_scan = False), and each repeated the inner statements' CTEs
    shared_ctes: ClassVar[bool] = True
    # the calendar keys of the answer's rows a window reads (`SELECT DISTINCT g.k.. FROM g`) kept a view of their own
    # (NO_MERGE, _keys_apart): merged into the window's join, Oracle computed the answer's rows again for every row in
    # a window (bench/choices.py oracle keys_apart=false --only "fiscal quarter")
    keys_apart: ClassVar[bool] = True
    # `small`, whose definition has a WITH of its own, read from the WITH of an inner statement: ORA-32036 ("unsupported
    # case for inlining of query name in WITH clause") where that statement reads a state's days; hinted MATERIALIZE or
    # read through a plain copy it fails the same, written again inside it runs (found 11 Dec 2026 by the differential test)
    outer_small: ClassVar[bool] = False

    def numbers_to(self, n: str) -> str:
        if not self.lateral_numbers:
            return super().numbers_to(n)
        return f"CROSS JOIN LATERAL (SELECT s.n - 1 AS n FROM {SEQUENCE}({n} + 1) AS s(n)) AS n"

    def fetch(self, cur: Any) -> list[Any]:
        # a DATE column is read as a datetime; the engine's dates are days
        dates = [i for i, d in enumerate(cur.description or ()) if getattr(d[1], "name", "") == "DB_TYPE_DATE"]
        rows = list(cur.fetchall())
        if not dates:
            return rows
        return [tuple(v.date() if i in dates and isinstance(v, dt.datetime) else v for i, v in enumerate(r)) for r in rows]

    def instant_at(self, utc: str) -> exp.Expr:
        # with its format: a string cast to a TIMESTAMP WITH TIME ZONE is read by the session's NLS format
        return exp.Anonymous(this="TO_TIMESTAMP_TZ", expressions=[exp.Literal.string(f"{utc} +00:00"), exp.Literal.string("YYYY-MM-DD HH24:MI:SS TZH:TZM")])

    def local_time(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # a TIMESTAMP WITH (LOCAL) TIME ZONE at the zone, then without it: its wall clock there
        instant = exp.Cast(this=x, to=sql_type("TIMESTAMP WITH TIME ZONE", "oracle"))
        return exp.Cast(this=exp.AtTimeZone(this=instant, zone=zone), to=sql_type("TIMESTAMP(6)", "oracle"))

    def utc_instant(self, x: exp.Expr) -> exp.Expr:
        return exp.Anonymous(this="FROM_TZ", expressions=[x, exp.Literal.string("UTC")])

    def utc_of_local(self, x: exp.Expr, zone: exp.Expr) -> exp.Expr:
        # FROM_TZ of the wall clock in the zone refuses a time the clocks skip (ORA-01878): from the zone's offsets, read
        # by conversions from UTC only, as DuckDB and PostgreSQL read such a time (dialect_zones)
        ts = sql_type("TIMESTAMP(6)", "oracle")

        def wall_of_utc(t: exp.Expr) -> exp.Expr:
            instant = exp.Anonymous(this="FROM_TZ", expressions=[exp.Cast(this=t, to=ts.copy()), exp.Literal.string("UTC")])
            return exp.Cast(this=exp.AtTimeZone(this=instant, zone=zone.copy()), to=ts.copy())
        return utc_by_offsets(x, wall_of_utc, ts)

    def _prepare(self, tree: exp.Expr) -> exp.Expr:
        tree = rewritten(tree, _one_row, exp.EQ)
        if reads_outer(tree):      # ORA-32034, ORA-32036 (the module's docstring): one WITH, every CTE under a name of its own
            tree = move_ctes_to_top_level(unique_ctes(tree))
        tree = shared_ctes(tree) if self.shared_ctes else tree
        for w in find(tree, exp.With):     # a recursive WITH has no word of its own here (its CTE lists its columns); once the CTEs are in one
            w.set("recursive", None)
        for rule in (*((_days_lateral,) if self.days_lateral else ()), *((_keys_apart,) if self.keys_apart else ()), _numbers_cte, _sequence, _dates, _intervals, _strftime, _conditions, _starts_with, _extremes, _nullif, _windows, _outer_ors, _materialized, _group_by, _quote):
            tree = rewritten(tree, _inside(rule))     # the statement parsed for this call: changed in place
        return _unpushed(_factored(_shorter(tree)) if self.factored else _shorter(tree))


@on(exp.Cast)
def _conditions(node: exp.Expr) -> exp.Expr:
    """A condition cast to a number (CAST(a > b AS INTEGER)) through TO_NUMBER, cast to a BOOLEAN as itself: Oracle's CAST
    does not take a condition."""
    if not (isinstance(node, exp.Cast) and node.to.is_type(*exp.DataType.NUMERIC_TYPES, exp.DType.BOOLEAN)):
        return node
    x = node.this.unnest() if isinstance(node.this, exp.Paren) else node.this
    if not isinstance(x, (exp.Predicate, exp.Connector, exp.Not, exp.Boolean)):
        return node
    if node.to.is_type(exp.DType.BOOLEAN):
        return exp.Paren(this=x)
    return exp.cast(exp.Anonymous(this="TO_NUMBER", expressions=[x]), node.to)     # a BOOLEAN to 1, 0 or NULL (23ai); a CASE would write x twice


@on(exp.StartsWith)
def _starts_with(node: exp.Expr) -> exp.Expr:
    """starts_with(x, p) as SUBSTR(x, 1, LENGTH(p)) = p: Oracle has no such function, and LIKE would read p's % and _."""
    if not isinstance(node, exp.StartsWith):
        return node
    p = node.expression
    return exp.Paren(this=exp.EQ(this=_f("SUBSTR", node.this, exp.Literal.number(1), _f("LENGTH", p.copy())), expression=p))


@on(exp.Window)
def _windows(node: exp.Expr) -> exp.Expr:
    """ROW_NUMBER() OVER () with ORDER BY NULL: Oracle asks for an order (ORA-30485), DuckDB numbers the rows as they come."""
    if isinstance(node, exp.Window) and isinstance(node.this, exp.RowNumber) and not node.args.get("order"):
        node.set("order", exp.Order(expressions=[exp.Ordered(this=exp.Null())]))
    return node


@on(exp.Greatest, exp.Least)
def _extremes(node: exp.Expr) -> exp.Expr:
    """greatest and least as DuckDB's (and PostgreSQL's): empty values left out, empty when all are. Oracle's GREATEST
    is NULL when one value is: each value that may be empty is written COALESCE(it, another value) - a literal when there
    is one, so that a value is not written twice, else every other value in turn."""
    if not (isinstance(node, (exp.Greatest, exp.Least)) and node.args.get("ignore_nulls")):
        return node
    values = [node.this, *node.expressions]
    known = next((v for v in values if isinstance(v, exp.Literal)), None)
    def kept(i: int, v: exp.Expr) -> exp.Expr:
        if isinstance(v, exp.Literal):
            return v
        others = [known.copy()] if known is not None else [w.copy() for j, w in enumerate(values) if j != i]
        return exp.Coalesce(this=v, expressions=others)
    out = [kept(i, v) for i, v in enumerate(values)]
    return type(node)(this=out[0], expressions=out[1:])


@on(exp.Nullif)
def _nullif(node: exp.Expr) -> exp.Expr:
    """NULLIF(a, b) as CASE WHEN a = b THEN NULL ELSE a END: Oracle refuses NULLIF of a NULL it has folded from a view
    of no rows (ORA-00932, `CAST(NULL AS BINARY_DOUBLE)` of an empty part)."""
    if not isinstance(node, exp.Nullif):
        return node
    a, b = node.this, node.expression
    return exp.Paren(this=exp.Case(ifs=[exp.If(this=exp.EQ(this=a.copy(), expression=b), true=exp.Null())], default=a))


@on(exp.Join)
def _outer_ors(node: exp.Expr) -> exp.Expr:
    """An OR in the condition of an outer join as CASE WHEN ... THEN 1 ELSE 0 END = 1: with statistics, Oracle may merge
    the joined view and turn the join into its own (+) form, where an OR of the condition is refused (ORA-25556). The
    rows kept are the same: those where the OR is true."""
    if not (isinstance(node, exp.Join) and node.side and isinstance(node.args.get("on"), exp.Expr)):
        return node
    for o in [o for o in find(node.args["on"], exp.Or) if not isinstance(o.parent, (exp.Or, exp.Paren)) or
              isinstance(o.parent, exp.Paren) and not isinstance(o.parent.parent, exp.Or)]:
        if o.find_ancestor(exp.Case, exp.Subquery) is None:
            case = exp.Case(ifs=[exp.If(this=o.copy(), true=exp.Literal.number(1))], default=exp.Literal.number(0))
            (o.parent if isinstance(o.parent, exp.Paren) else o).replace(exp.EQ(this=case, expression=exp.Literal.number(1)))
    return node


@on(exp.Select)
def _group_by(node: exp.Expr) -> exp.Expr:
    """GROUP BY 1, 2 as the expressions of the select list: positions need a session setting (group_by_position_enabled)."""
    if not (isinstance(node, exp.Select) and node.args.get("group")):
        return node
    group = node.args["group"]
    items = node.expressions
    for e in list(group.expressions):
        if isinstance(e, exp.Literal) and not e.is_string and e.this.isdigit() and 0 < int(e.this) <= len(items):
            item = items[int(e.this) - 1]
            e.replace((item.this if isinstance(item, exp.Alias) else item).copy())
    return node


# Oracle's reserved words (V$RESERVED_WORDS, reserved = 'Y'): a name among them is written quoted, in upper case
RESERVED = frozenset([
    "ACCESS", "ADD", "ALL", "ALTER", "AND", "ANY", "AS", "ASC", "AUDIT", "BETWEEN", "BY", "CHAR", "CHECK", "CLUSTER", "COLUMN", "COMMENT", "COMPRESS",
    "CONNECT", "CREATE", "CURRENT", "DATE", "DECIMAL", "DEFAULT", "DELETE", "DESC", "DISTINCT", "DROP", "ELSE", "EXCLUSIVE", "EXISTS", "FILE", "FLOAT",
    "FOR", "FROM", "GRANT", "GROUP", "HAVING", "IDENTIFIED", "IMMEDIATE", "IN", "INCREMENT", "INDEX", "INITIAL", "INSERT", "INTEGER", "INTERSECT", "INTO",
    "IS", "LEVEL", "LIKE", "LOCK", "LONG", "MAXEXTENTS", "MINUS", "MLSLABEL", "MODE", "MODIFY", "NOAUDIT", "NOCOMPRESS", "NOT", "NOWAIT", "NULL",
    "NUMBER", "OF", "OFFLINE", "ON", "ONLINE", "OPTION", "OR", "ORDER", "PCTFREE", "PRIOR", "PUBLIC", "RAW", "RENAME", "RESOURCE", "REVOKE", "ROW",
    "ROWID", "ROWNUM", "ROWS", "SELECT", "SESSION", "SET", "SHARE", "SIZE", "SMALLINT", "START", "SUCCESSFUL", "SYNONYM", "SYSDATE", "TABLE", "THEN",
    "TO", "TRIGGER", "UID", "UNION", "UNIQUE", "UPDATE", "USER", "VALIDATE", "VALUES", "VARCHAR", "VARCHAR2", "VIEW", "WHENEVER", "WHERE", "WITH"
])
PLAIN = re.compile(r"[A-Za-z][A-Za-z0-9_$#]*")


@on(exp.Identifier)
def _quote(node: exp.Expr) -> exp.Expr:
    """Every name read as DuckDB reads it, case aside (a quoted "c0" is c0): a plain name without quotes, which Oracle
    reads in upper case; a reserved word quoted in upper case, as Oracle would read it if it could be written without
    quotes; any other name (one not starting with a letter, `__n`; `arpu@D7`) quoted as it is."""
    if not isinstance(node, exp.Identifier) or isinstance(node.parent, exp.Pseudocolumn):
        return node
    plain = PLAIN.fullmatch(node.name) is not None
    if plain and node.name.upper() in RESERVED:
        return exp.Identifier(this=node.name.upper(), quoted=True)
    if plain == node.quoted:          # plain and quoted, or neither: the other way round
        return exp.Identifier(this=node.name, quoted=not plain)
    return node


@on(exp.EQ)
def _one_row(node: exp.Expr) -> exp.Expr:
    """The row of the probe joined to the answer's rows by a constant both have (probe.ONE) as 1 = 1: over a CTE of an aggregate without groups read by two
    parts of the probe, Oracle 26ai found no row equal, and the answer was empty (the same without the median, with the CTEs materialized)."""
    sides = (node.this, node.expression)
    if not all(isinstance(x, exp.Column) and x.name == "__probe_j" for x in sides):
        return node
    return exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(1))
