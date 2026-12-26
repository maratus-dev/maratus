"""The rules of ClickHouse's statement for numbers (dialect.py holds the others): where ClickHouse keeps a type that DuckDB
widens, the value is widened first, so that the answer is DuckDB's.

- A division is a DOUBLE in DuckDB whatever its operands; ClickHouse divides a Decimal in its own type, cut to its scale
  (1.00 / 3 is 0.33, and a ratio of two sums of a DECIMAL(18, 2) column lost its digits): the dividend is a Float64 first.
- A sum of a BIGINT is a HUGEINT in DuckDB; ClickHouse sums an Int64 or a UInt64 in an Int64 or a UInt64 and wraps past
  2^63 or 2^64 without a word. Such values are summed as Decimal(38, 0), exact up to 10^38; any other type is summed as
  it is. The type is read when the statement is planned (toTypeName), so a Float64 or a Decimal costs nothing. The cast
  is accurateCast, which takes its type as an expression as CAST(x, T) does, and which sqlglot reads back (it reads no
  CAST without AS): Decimal(38, 0) holds every Int64 and UInt64, so it never fails.
- A cast to a DECIMAL rounds half away from zero in DuckDB; ClickHouse cuts the digits off (0.1239 in three places is 0.123), of
  a Decimal too. The value is rounded first, as DuckDB does it for its type: a double times 10^s as a double, then an exact
  number; a Decimal, an integer or a text in a Decimal(76, 38). Not round(x, s) before the cast: 0.0025 is a little less than itself
  as a double, and was cut to 0.002; nor a double in a wide Decimal: 1 to 18 % of random ties were a place too low.
- A whole number of 64 bits and a double have no type in common there: least, greatest refuse them (code 386), CASE and coalesce give a
  Variant, which cannot be a key. Beside a double the others are Float64 too, as DuckDB makes them.
"""
from __future__ import annotations

from decimal import Decimal

import sqlglot
from sqlglot import exp

from .walks import find, on, rewritten


@on(exp.Div)
def _float_division(node: exp.Expr) -> exp.Expr:
    """x / y as toFloat64(x) / y, unless x is a Float64 already (a cast to DOUBLE). The operands are rewritten first:
    transform does not visit inside a node it replaced (round(a / b, 2) is a division of a division)."""
    if not isinstance(node, exp.Div):
        return node
    x, y = rewritten(node.this.copy(), _float_division), rewritten(node.expression.copy(), _float_division)
    return exp.Div(this=x if _is_float(x) else exp.Anonymous(this="toFloat64", expressions=[x]), expression=y,
                   typed=node.args.get("typed"), safe=node.args.get("safe"))


def _is_float(e: exp.Expr) -> bool:
    while isinstance(e, exp.Paren):
        e = e.this
    return (isinstance(e, exp.Cast) and e.to.is_type(exp.DType.DOUBLE, exp.DType.FLOAT) or isinstance(e, exp.Anonymous) and e.name == "toFloat64")


WIDE = "Decimal(38, 0)"


@on(exp.Sum)
def _wide_sums(node: exp.Expr) -> exp.Expr:
    """sum(x) of an Int64 or a UInt64 (also Nullable) as a sum of Decimal(38, 0): sum(accurateCast(x, <x's type, Int64 and UInt64
    written as Decimal(38, 0)>)), the type a constant ClickHouse computes when it plans the statement. A UInt64 beside its negative in a CASE or a UNION
    (the starts and ends of a state) has no common type and is a Variant(Int64, UInt64): summed as an Int64 is."""
    if not isinstance(node, exp.Sum) or isinstance(node.this, exp.Distinct) or _widened(node.this):
        return node
    x = rewritten(node.this.copy(), _wide_sums)          # a sum inside (a window's sum of sums): as above, not visited after
    own = exp.Anonymous(this="replaceOne", expressions=[exp.Anonymous(this="toTypeName", expressions=[x.copy()]),
                                                        exp.Literal.string("Variant(Int64, UInt64)"), exp.Literal.string("Nullable(Int64)")])
    kind = exp.Anonymous(this="replaceRegexpOne", expressions=[own,
                                                                exp.Literal.string("U?Int64"), exp.Literal.string(WIDE)])
    out = node.copy()
    out.set("this", exp.Anonymous(this="accurateCast", expressions=[x.copy(), kind]))
    return out


def _widened(e: exp.Expr) -> bool:
    return isinstance(e, exp.Anonymous) and e.name == "accurateCast"


CHOOSING = (exp.Least, exp.Greatest, exp.Coalesce, exp.Case)


@on(*CHOOSING)
def doubles_together(node: exp.Expr) -> exp.Expr:
    """least(count, x / 2), and a CASE or a coalesce of such, with toFloat64 around the values beside a double."""
    if not isinstance(node, CHOOSING):
        return node
    values = ([*(i.args["true"] for i in node.args["ifs"]), *([d] if (d := node.args.get("default")) is not None else [])] if isinstance(node, exp.Case)
              else [node.this, *node.expressions])
    if any(map(_doubled, values)):
        for v in values:
            if not _doubled(v) and not isinstance(v, (exp.Literal, exp.Null)) and not (isinstance(v, exp.Cast) and isinstance(v.this, exp.Null)):
                v.replace(exp.Anonymous(this="toFloat64", expressions=[v.copy()]))
    return node


def _doubled(e: exp.Expr) -> bool:
    """Whether an expression is a double by the look of it: a cast to one, a division, or arithmetic, a CASE of such."""
    if isinstance(e, exp.Paren):
        return _doubled(e.this)
    if isinstance(e, (exp.Mul, exp.Add, exp.Sub)):
        return _doubled(e.this) or _doubled(e.expression)
    if isinstance(e, exp.Case):
        return any(_doubled(i.args["true"]) for i in e.args["ifs"]) or (d := e.args.get("default")) is not None and _doubled(d)
    return isinstance(e, exp.Div) or _is_float(e)


@on(exp.Union)
def empty_as_the_others(node: exp.Expr) -> exp.Expr:
    """CAST(NULL AS DOUBLE) in one part of a UNION as NULL where another part has a value: a sum of whole numbers is a Decimal, which has no
    type in common with a Float64 (a total row's empty value of a running count, code 44); NULL takes the type of the others."""
    if not isinstance(node, exp.Union) or isinstance(node.parent, exp.Union):
        return node
    parts, todo = list[exp.Select](), [node.expression, node.this]
    while todo:
        q = todo.pop()
        if isinstance(q, exp.Union):
            todo += [q.expression, q.this]
        elif isinstance(q, exp.Subquery):
            todo.append(q.this)
        elif isinstance(q, exp.Select):
            parts.append(q)
    shown = [_shown(q) for q in parts]
    if any(x is None for x in shown):
        return node
    for row in zip(*(x for x in shown if x is not None)):
        found = [_empty_number(e, q) for e, q in row]
        if any(f is None for f in found):
            for cast in (c for f in found if f is not None for c in f):
                cast.replace(exp.Null())
    return node


def _shown(q: exp.Select) -> list[tuple[exp.Expr, exp.Select]] | None:
    """The values of a query's columns in order, each with the query it is written in, a star replaced by the columns of the derived table it stands
    for; None where that is a table, whose columns nobody knows here."""
    out: list[tuple[exp.Expr, exp.Select]] = []
    for e in q.expressions:
        star = isinstance(e, exp.Star) or isinstance(e, exp.Column) and isinstance(e.this, exp.Star)
        if not star:
            out.append((e, q))
            continue
        source = _source(q, e.table if isinstance(e, exp.Column) else "")
        inside = _shown(source) if source is not None else None
        if inside is None:
            return None
        out += inside
    return out


def _source(q: exp.Select, name: str) -> exp.Select | None:
    """The query of the derived table `name` a query reads, or of its only one."""
    from_ = q.args.get("from_")
    read = [] if from_ is None else [from_.this, *(j.this for j in q.args.get("joins") or [])]
    source = next((r for r in read if r.alias_or_name == name), None) if name else read[0] if len(read) == 1 else None
    return source.this if isinstance(source, exp.Subquery) and isinstance(source.this, exp.Select) else None


@on(exp.Subquery)
def empty_of_a_column(node: exp.Expr) -> exp.Expr:
    """(SELECT x FROM t WHERE 1 = 0), an empty value of x's type, with if(1, x, NULL): a LowCardinality(String) cannot be empty as the only
    value of a query (code 125), and becomes a text that can."""
    q = node.this if isinstance(node, exp.Subquery) and not isinstance(node.parent, (exp.From, exp.Join, exp.Union)) else None
    if isinstance(q, exp.Select) and len(q.expressions) == 1 and (w := q.args.get("where")) is not None and w.this == NEVER and not _chosen(e := q.expressions[0]):
        e.replace(exp.Anonymous(this="if", expressions=[exp.Literal.number(1), e.copy(), exp.Null()]))
    return node


NEVER = exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0))


def _chosen(e: exp.Expr) -> bool:
    return isinstance(e, (exp.Alias, exp.Star)) or isinstance(e, exp.Anonymous) and e.name == "if"


def _empty_number(e: exp.Expr, q: exp.Select) -> list[exp.Expr] | None:
    """The typed NULLs a value of a query is, itself or through the derived tables it is read from; None for any other value."""
    while isinstance(e, (exp.Alias, exp.Paren)):
        e = e.this
    if isinstance(e, exp.Anonymous) and e.name == "materialize":
        return _empty_number(e.expressions[0], q)
    if isinstance(e, exp.Cast) and isinstance(e.this, exp.Null) and e.to.is_type(*exp.DataType.NUMERIC_TYPES):
        return [e]
    if not isinstance(e, exp.Column) or (inner := _source(q, e.table)) is None:
        return None
    value = next((x for x in _shown(inner) or [] if x[0].alias_or_name == e.name), None)
    return None if value is None else _empty_number(*value)


DOUBLED = "toFloat64(__x) * __p"
ROUNDED = f"""if(position(toTypeName(__x), 'Float') > 0,
    toDecimal128(trunc({DOUBLED}) + sign({DOUBLED}) * (abs({DOUBLED} - trunc({DOUBLED})) >= 0.5), 0) * toDecimal128(__u, __s),
    __round(toDecimal256(__x, 38), __s))"""


@on(exp.Cast)
def rounded_decimals(node: exp.Expr) -> exp.Expr:
    """CAST(x AS DECIMAL(p, s)) as the cast of x rounded to s places by its type; the type a constant when the statement is planned."""
    if not isinstance(node, exp.Cast) or isinstance(node, exp.TryCast) or not node.to.is_type(exp.DType.DECIMAL) or _is_rounded(node.this):
        return node
    size = [int(p.name) for p in node.to.expressions]
    places = size[1] if len(size) > 1 else 0 if size else 3           # DuckDB's DECIMAL is DECIMAL(18, 3)
    x = rewritten(node.this.copy(), rounded_decimals)                   # a cast inside, not visited after
    given = {"__x": exp.Paren(this=x), "__p": exp.Literal.number(10 ** places), "__s": exp.Literal.number(places),
             "__u": exp.Literal.string(f"{Decimal(1).scaleb(-places):f}")}
    tree = sqlglot.parse_one(ROUNDED, read="clickhouse")
    for c in find(tree, exp.Column):
        c.replace(given[c.name].copy())
    for f in find(tree, exp.Anonymous):              # ClickHouse's own round: exact of a Decimal, and no exp.Round, which ClickHouse._round writes out for a double
        if f.name == "__round":
            f.set("this", "round")
    out = node.copy()
    out.set("this", tree)
    return out


def _is_rounded(e: exp.Expr) -> bool:
    return isinstance(e, (exp.Case, exp.If)) and any(a.name == "toDecimal256" for a in find(e, exp.Anonymous))


@on(exp.TableSample)
def table_sample(node: exp.Expr) -> exp.Expr:
    """A table's sample of n of the 2^32 parts of its sampling key's range (builder/samples.fact_rel writes it as n rows, a
    form DuckDB's SQL has) as ClickHouse's SAMPLE n / 4294967296: the granules whose key's hash is below that part."""
    if isinstance(node, exp.TableSample):
        node.set("size", exp.var(f"{node.args['size'].sql()} / {2 ** 32}"))         # SAMPLE takes a ratio of literals only
        node.set("method", None)
    return node
