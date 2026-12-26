"""A SELECT over the model's table -> a request, as Cube's SQL API reads one (`docs/design/pgwire.md`).

The columns of the GROUP BY become `by`; a measure column inside MEASURE() (or AGG(), AGGREGATE()), or inside the
aggregate function that gives the measure back (SUM of a sum, COUNT(DISTINCT ...) of a distinct count, any of them for a
formula), becomes a measure; arithmetic over such measures becomes a formula of the request. WHERE on dimensions
becomes `filters` (values as literals, names checked against the model); on the dates of a calendar key (day, month,
cohort_month, ...) it becomes `period` or `cohort`. HAVING on measures becomes `having`. ORDER BY, LIMIT and OFFSET are
applied to the answer's rows. Anything else is refused with a message that says what to write instead: the answer is
the engine's, or none."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.merge_subqueries import merge_subqueries
from sqlglot.optimizer.qualify import qualify

from ..model import Calendar
from .conditions import having, is_false, where
from .messages import Field
from .pgtypes import FLOAT8, PgType
from .reading import Build, Refused, column, whole
from .table import Table, date_key

WRAPPERS = ("measure", "agg", "aggregate")          # Cube's MEASURE(), Snowflake's AGG(), Looker's AGGREGATE(): the measure itself
ALLOWED: dict[str, tuple[str, ...]] = {       # Cube's rule: the aggregate functions that give a measure of this kind back
    "sum": ("sum",), "count": ("count", "sum"), "count_distinct": ("count_distinct",), "min": ("min",), "max": ("max",), "avg": ("avg",),
    "number": ("sum", "avg", "min", "max")}
SAY = {"sum": "a sum", "count": "a count", "count_distinct": "a distinct count", "min": "a minimum", "max": "a maximum", "avg": "an average"}


@dataclass(frozen=True, slots=True)
class Order:
    source: str            # the answer's column
    desc: bool
    nulls_first: bool


@dataclass(frozen=True, slots=True)
class Plan:
    """How to answer a SELECT: a request to the engine (or the values of one dimension), then which column of the answer
    each output column is, the order, offset and limit. `request` None: no rows (WHERE false, LIMIT 0)."""
    fields: tuple[Field, ...]
    sources: tuple[str, ...]
    request: dict[str, Any] | None = None
    values_of: str | None = None
    order: tuple[Order, ...] = ()
    offset: int = 0
    limit: int | None = None
    distinct: bool = False
    inner: Plan | None = None              # an outer SELECT over this one: its columns are the inner's fields


def output_names(sel: exp.Select) -> list[str]:
    """The names PostgreSQL gives the columns of a SELECT: the alias, a column's name, a function's name, else ?column?."""
    out = []
    for p in sel.expressions:
        if p.alias:
            out.append(p.alias)
            continue
        x = p
        while isinstance(x, (exp.Cast, exp.Paren)):
            x = x.this
        if isinstance(x, exp.Column):
            out.append(x.name)
        elif isinstance(x, exp.Anonymous):
            out.append(x.name.lower())
        elif isinstance(x, exp.Func) and (m := re.match(r"\w+", x.sql(dialect="postgres"))):
            out.append(m[0].lower())                   # as PostgreSQL writes the function: sum, count, date_trunc, version
        else:
            out.append("?column?")
    return out


def plan(tree: exp.Expr, table: Table, calendar: Calendar, describe: bool = False) -> Plan:
    """The plan of a SELECT over the model's table (`describe`: only its columns are needed, WHERE is not read)."""
    if not isinstance(tree, exp.Select):
        raise Refused("only a SELECT over the model's table is answered (no UNION, INTERSECT or EXCEPT)")
    if tree.args.get("with"):
        raise Refused("WITH is not supported: write the query as a SELECT over the table, or a SELECT over a SELECT")
    if any(s.args.get("joins") or s.args.get("laterals") for s in tree.find_all(exp.Select)):
        raise Refused("joins are not supported: the model's table already holds every dimension and measure")
    star = any(isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star)) for p in tree.expressions)
    if star and _source(tree) is not None:
        return _star(tree, table)
    names = output_names(tree)
    columns = {c.name: _sql_type(c.type) for c in table.columns}
    schema: dict[str, object] = {"public": {table.name: columns}}
    for f in tree.find_all(exp.Anonymous):              # MEASURE("arpu@D7"): a reference with modifiers is a column of its own
        if f.name.lower() in WRAPPERS and len(f.expressions) == 1 and isinstance(c := f.expressions[0], exp.Column):
            columns.setdefault(c.name, "DOUBLE")
    try:
        q = merge_subqueries(qualify(balanced(tree.copy()), schema=schema, db="public", dialect="postgres"))
    except OptimizeError as e:
        raise _unresolved(str(e), table) from e
    assert isinstance(q, exp.Select)
    return _plan(q, names, table, calendar, describe)


def balanced(tree: exp.Expr) -> exp.Expr:
    """Every chain of ANDs (of ORs) as a balanced tree of them: the parser nests `a OR b OR c ...` one level per
    operand, and sqlglot's qualify walks up from each column to its scope, so 9 000 values of a filter written with OR
    took 22 s (1 000: 0.4 s); balanced, the walk is as long as the chain's logarithm."""
    for node in list(tree.find_all(exp.And, exp.Or)):
        if type(node.parent) is type(node):
            continue
        parts = list(node.flatten(unnest=False))
        if len(parts) > 2:
            node.replace(_tree(type(node), parts))
    return tree


def _tree(kind: type[exp.Connector], parts: list[exp.Expr]) -> exp.Expr:
    if len(parts) == 1:
        return parts[0]
    half = len(parts) // 2
    return kind(this=_tree(kind, parts[:half]), expression=_tree(kind, parts[half:]))


def _source(sel: exp.Select) -> exp.Table | None:
    f = sel.args.get("from_") or sel.args.get("from")
    return f.this if f is not None and isinstance(f.this, exp.Table) else None


def _star(sel: exp.Select, table: Table) -> Plan:
    """SELECT * reads every column: a tool reading the table's shape (LIMIT 0, WHERE false) gets the columns and no rows;
    rows would group by every dimension at once, which no question asks."""
    fields = tuple(Field(c.name, c.type) for c in table.columns)
    lim = sel.args.get("limit")
    where = sel.args.get("where")
    if (lim is not None and whole(lim.expression, "LIMIT") == 0) or (where is not None and is_false(where.this)):
        return Plan(fields, tuple(c.name for c in table.columns))
    raise Refused(f"SELECT * would break every measure down by all {sum(c.kind != 'measure' for c in table.columns)} keys at once: "
                  "name the dimensions and measures, as in SELECT country, MEASURE(revenue) FROM ... GROUP BY 1", "0A000")


def _unresolved(text: str, table: Table) -> Refused:
    m = re.search(r"Column '([^']+)' could not be resolved", text)
    if m is None:
        return Refused(f"the statement cannot be read: {text}", "42601")
    name = m[1]
    close = difflib.get_close_matches(name, [c.name for c in table.columns], 1)
    return Refused(f'column "{name}" does not exist in {table.name}', "42703", f'did you mean "{close[0]}"?' if close else "")


def _plan(sel: exp.Select, names: list[str], table: Table, calendar: Calendar, describe: bool) -> Plan:
    if sel.args.get("windows") or sel.args.get("qualify") or any(isinstance(n, exp.Window) for n in sel.expressions):
        raise Refused("window functions are not supported: a running total or a rank is a formula of the request (running, rank)")
    src = sel.args.get("from_") or sel.args.get("from")
    if src is None:
        raise Refused("a SELECT without FROM over the model's table")
    if isinstance(src.this, exp.Subquery):
        return _outer(sel, names, _plan(src.this.this, output_names(src.this.this), table, calendar, describe))
    b = Build(table, calendar)
    group = [_key(g, b, "GROUP BY") for g in (sel.args["group"].expressions if sel.args.get("group") else [])]
    outs: list[tuple[str, PgType, str]] = []
    bare: list[str] = []
    for name, p in zip(names, sel.expressions):
        outs.append(_projection(name, p.unalias(), b, bare))
    aggregated = bool(b.measures or b.formulas)
    keys = [s for _, _, s in outs if (c := table.column(s)) is not None and c.kind != "measure"]
    if (group or aggregated) and bare:
        raise Refused(f'measure "{bare[0]}" must be inside MEASURE() or an aggregate function: write MEASURE({bare[0]})', "42803")
    if group:
        if missing := [k for k in keys if k not in group]:
            raise Refused(f'column "{missing[0]}" must appear in the GROUP BY clause: it is a key of the breakdown', "42803")
        b.keys = list(dict.fromkeys(group))
    elif aggregated and keys:
        raise Refused(f'column "{keys[0]}" must appear in the GROUP BY clause or be used in an aggregate function', "42803")
    else:
        b.keys = list(dict.fromkeys(keys))      # no GROUP BY, no aggregate: grouped by the keys it shows (Power BI's import)
    for m in bare:
        b.measure(m)
    request: dict[str, Any] = {}
    if not describe and (w := sel.args.get("where")) is not None:
        request |= where(w.this, b)
    if not describe and (h := sel.args.get("having")) is not None:
        request |= {"having": having(h.this, b, _measure)}
    order = tuple(_order(o, sel, names, outs, b) for o in (sel.args["order"].expressions if sel.args.get("order") else []))
    limit = whole(sel.args["limit"].expression, "LIMIT") if sel.args.get("limit") and not describe else None
    offset = whole(sel.args["offset"].expression, "OFFSET") if sel.args.get("offset") and not describe else 0
    fields = tuple(Field(n, t) for n, t, _ in outs)
    sources = tuple(s for _, _, s in outs)
    base = Plan(fields, sources, None, None, order, offset, limit, bool(sel.args.get("distinct")))
    if b.empty or limit == 0:
        return base
    if not b.measures and not b.formulas:
        return _keys_only(base, b, request)
    request |= {"measures": [*b.measures, *b.formulas], "fill": False}
    request |= {"by": b.keys} if b.keys else {}
    request |= {"formulas": b.formulas} if b.formulas else {}
    request |= {k: list(map(str, v)) for k, v in b.spans.items()}
    return replace(base, request=request)


def _keys_only(base: Plan, b: Build, request: dict[str, Any]) -> Plan:
    """A SELECT of keys without a measure (a slicer's list): the values of one dimension as written in its table, or the
    keys the first measure that reaches them has rows for."""
    if not b.keys:
        raise Refused("a SELECT over the model's table needs a dimension or a measure")
    cols = [b.table.column(k) for k in b.keys]
    if len(cols) == 1 and cols[0] is not None and cols[0].listed and not request and not b.spans:
        return replace(base, values_of=b.keys[0])
    dims = {k for k, c in zip(b.keys, cols) if c is not None and c.kind == "dimension"}
    reach = [c.name for c in b.table.columns if c.kind == "measure" and dims <= set(_reach(b.table, c.name))]
    if not reach:
        raise Refused(f"no measure is broken down by {', '.join(b.keys)}: add a measure to the SELECT")
    request |= {"measures": [reach[0]], "by": b.keys, "fill": False} | {k: list(map(str, v)) for k, v in b.spans.items()}
    return replace(base, request=request)


def _reach(table: Table, measure: str) -> tuple[str, ...]:
    return table.reach.get(measure, ())


def _outer(sel: exp.Select, names: list[str], inner: Plan) -> Plan:
    """A SELECT over a SELECT (Power BI wraps its queries): it may pick and rename the inner's columns, order and cut."""
    for k in ("where", "group", "having"):
        if sel.args.get(k) is not None:
            raise Refused(f"{k.upper()} over a SELECT over the model's table is not supported: put it in the inner SELECT")
    cols = {f.name: f for f in inner.fields}
    outs = []
    for name, p in zip(names, sel.expressions):
        x = p.unalias()
        if not isinstance(x, exp.Column) or x.name not in cols:
            raise Refused("a SELECT over a SELECT may only pick the inner's columns: compute measures in the inner SELECT")
        outs.append((name, cols[x.name]))
    order = []
    for o in sel.args["order"].expressions if sel.args.get("order") else []:
        x = o.this
        name = x.name if isinstance(x, exp.Column) else ""
        if name not in cols and name not in names:
            raise Refused("ORDER BY over a SELECT names one of its columns")
        src = name if name in cols else outs[names.index(name)][1].name
        order.append(Order(src, bool(o.args.get("desc")), _nulls_first(o)))
    limit = whole(sel.args["limit"].expression, "LIMIT") if sel.args.get("limit") else None
    offset = whole(sel.args["offset"].expression, "OFFSET") if sel.args.get("offset") else 0
    return Plan(tuple(Field(n, f.type) for n, f in outs), tuple(f.name for _, f in outs), order=tuple(order), offset=offset, limit=limit,
                distinct=bool(sel.args.get("distinct")), inner=inner)


def _key(x: exp.Expr, b: Build, where: str) -> str:
    """A key of the breakdown: a dimension or a calendar key, date_trunc of the day to a period, a cast of a date key."""
    c = column(x, b)
    if c is not None:
        if c.kind == "measure":
            raise Refused(f'{where}: "{c.name}" is a measure, not a key: a measure is computed for each row of the breakdown', "42803")
        return c.name
    if isinstance(x, exp.Cast) and (inner := column(x.this, b)) is not None and date_key(inner):
        return inner.name
    if isinstance(x, (exp.TimestampTrunc, exp.DateTrunc)):
        unit = x.args["unit"].name.lower() if x.args.get("unit") is not None else ""
        inner_x = x.this.this if isinstance(x.this, exp.Cast) else x.this
        inner = column(inner_x, b)
        if inner is not None and inner.period is not None and inner.period[1] in ("day", unit):
            key = unit if inner.period[0] == "period" else f"cohort_{unit}"
            if b.table.column(key) is not None:
                return key
        raise Refused(f"{where}: date_trunc of the column day (or cohort_day) to a week, month, quarter or year; or name the key itself (month)")
    raise Refused(f"{where}: {x.sql(dialect='postgres')} is not a column of the model's table: group by dimensions and calendar keys")


def _projection(name: str, x: exp.Expr, b: Build, bare: list[str]) -> tuple[str, PgType, str]:
    """(output name, type, the answer's column) of one column of the SELECT."""
    c = column(x, b)
    if c is not None and c.kind == "measure":
        bare.append(c.name)
        return name, c.type, c.name
    if (ref := _measure(x, b)) is not None:
        col = b.table.column(ref)
        return name, col.type if col is not None else FLOAT8, b.measure(ref)
    if _has_measure(x, b):
        return name, FLOAT8, _formula(name, x, b)
    if isinstance(x, (exp.Count, exp.Sum)) and not _has_measure(x, b):
        raise Refused(f"{x.sql(dialect='postgres')}: the model's table has no rows to count; name a measure, as MEASURE(orders)")
    if isinstance(x, (exp.Literal, exp.Null, exp.Boolean)):
        raise Refused("a constant column is not supported in a SELECT over the model's table")
    key = _key(x, b, "SELECT")
    col = b.table.column(key)
    assert col is not None
    return name, col.type, key


def _measure(x: exp.Expr, b: Build) -> str | None:
    """The reference an aggregate of a measure column stands for, refused when the function does not give it back."""
    fn = _function(x)
    if fn is None:
        return None
    arg = x.expressions[0] if isinstance(x, exp.Anonymous) and len(x.expressions) == 1 else x.this
    if isinstance(arg, exp.Distinct):
        arg = arg.expressions[0] if len(arg.expressions) == 1 else arg
    c = column(arg, b)
    if fn in WRAPPERS:
        if not isinstance(arg, exp.Column):
            raise Refused(f"{fn.upper()}() takes a measure column, as {fn.upper()}(revenue) or {fn.upper()}(\"revenue@D7\")")
        if c is not None and c.kind != "measure":
            raise Refused(f'{fn.upper()}({c.name}): "{c.name}" is a key, not a measure')
        return arg.name
    if c is None or c.kind != "measure":
        if c is not None:
            raise Refused(f'{fn.upper()}({c.name}): aggregates of keys are not supported; "{c.name}" is a key of the breakdown')
        return None
    if fn not in ALLOWED[c.family]:
        what = SAY.get(c.family, "a measure")
        good = {"count_distinct": "COUNT(DISTINCT ...)"}.get(c.family, ALLOWED[c.family][0].upper() + "(...)")
        raise Refused(f"measure aggregation type does not match: {c.name} is {what}, which {fn.upper().replace('_', ' ')} does not give back",
                      "42803", f"write {good.replace('...', c.name)} or MEASURE({c.name}) (in Power BI: the column's summarization)")
    return c.name


def _function(x: exp.Expr) -> str | None:
    match x:
        case exp.Count() if isinstance(x.this, exp.Distinct):
            return "count_distinct"
        case exp.Count():
            return "count"
        case exp.Sum():
            return "sum"
        case exp.Avg():
            return "avg"
        case exp.Min():
            return "min"
        case exp.Max():
            return "max"
        case exp.Anonymous() if x.name.lower() in WRAPPERS:
            return x.name.lower()
    return None


def _has_measure(x: exp.Expr, b: Build) -> bool:
    return any(_function(n) is not None and _measure_safe(n, b) for n in x.walk())


def _measure_safe(n: exp.Expr, b: Build) -> bool:
    try:
        return _measure(n, b) is not None
    except Refused:
        return True


def _formula(name: str, x: exp.Expr, b: Build) -> str:
    """Arithmetic over measures: a formula of the request, each aggregate of a measure written as its reference."""
    refs: dict[str, str] = {}

    def swap(n: exp.Expr) -> exp.Expr:
        if _function(n) is not None and (ref := _measure(n, b)) is not None:
            key = f"pgwref{len(refs)}"
            refs[key] = ref
            return exp.column(key)
        if isinstance(n, exp.Column):
            raise Refused(f'"{n.name}": a formula over measures takes measures in MEASURE() or an aggregate, and numbers')
        return n
    text = x.copy().transform(swap).sql(dialect="duckdb")
    for key, ref in refs.items():
        text = re.sub(rf"\b{key}\b", ref, text)
    fname = f"pgwire_{len(b.formulas) + 1}"
    b.formulas[fname] = text
    return fname


def _order(o: exp.Ordered, sel: exp.Select, names: list[str], outs: list[tuple[str, PgType, str]], b: Build) -> Order:
    x = o.this
    desc = bool(o.args.get("desc"))
    if isinstance(x, exp.Literal) and not x.is_string:
        i = int(x.this) - 1
        if not 0 <= i < len(outs):
            raise Refused(f"ORDER BY position {i + 1} is not in select list", "42P10")
        return Order(outs[i][2], desc, _nulls_first(o))
    for (_, _, src), p in zip(outs, sel.expressions):      # an output's alias (qualify names every output), or its expression
        if (isinstance(x, exp.Column) and not x.table and x.name == p.alias) or p.unalias() == x:
            return Order(src, desc, _nulls_first(o))
    if isinstance(x, exp.Column) and not x.table and x.name in names:
        return Order(outs[names.index(x.name)][2], desc, _nulls_first(o))
    if (ref := _measure(x, b)) is not None:
        return Order(b.measure(ref), desc, _nulls_first(o))
    key = _key(x, b, "ORDER BY")
    if key not in b.keys:
        raise Refused(f'ORDER BY "{key}": a key of the order must be in GROUP BY', "42803")
    return Order(key, desc, _nulls_first(o))


def _nulls_first(o: exp.Ordered) -> bool:
    nf = o.args.get("nulls_first")
    return bool(o.args.get("desc")) if nf is None else bool(nf)


def _sql_type(t: PgType) -> str:
    return {"date": "DATE", "timestamp": "TIMESTAMP", "timestamptz": "TIMESTAMPTZ", "bool": "BOOLEAN", "int2": "SMALLINT", "int4": "INT",
            "int8": "BIGINT", "float4": "FLOAT", "float8": "DOUBLE", "numeric": "DECIMAL"}.get(t.name, "TEXT")

