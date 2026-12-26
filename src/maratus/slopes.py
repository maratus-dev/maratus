"""The slope of a measure's expression along one of its columns: the symbolic derivative of a formula's syntax tree, in SQL.

The delta method (docs/design/noise.md) needs, for a measure g over instance columns X_1 ... X_k, each ∂g/∂X_j at the
row's values: a formula of the same columns. The rules are the textbook ones for `+`, `-`, `*`, `/` and a sign; through
`nullif` its first argument (where nullif is empty, so is anything computed over it, but a `coalesce` that takes
another argument there, and the slope of that), through `coalesce` the first argument that is not empty,
through `CASE` each branch (a condition is a constant almost everywhere: a guard, a row after as_of), through `CAST`
its argument. Any other node (a function, a comparison, a calculation over the rows) is not smooth enough to take: the
measure has no interval, and `Rough` says which node it was."""
from __future__ import annotations

from sqlglot import exp


def taken(e: exp.Expr, column: str) -> exp.Expr:
    """1 in a row where e's value reads the column, 0 where it does not: a CASE and a coalesce read the branch they take, a condition is not read.
    An empty branch (a guard's) is left out: the value has no interval there."""
    match e:
        case exp.Column():
            return _one() if not e.table and e.name == column else _zero()
        case exp.Coalesce():
            args = [e.this, *e.expressions]
            return _branches([(exp.Not(this=exp.Is(this=exp.Paren(this=a.copy()), expression=exp.Null())), taken(a, column)) for a in args], _zero())
        case exp.Case():
            ifs = [(i.this.copy(), taken(i.args["true"], column)) for i in e.args.get("ifs") or [] if not isinstance(i.args["true"], exp.Null)]
            if (default := e.args.get("default")) is not None and not isinstance(default, exp.Null):
                return _branches(ifs, taken(default, column))
            return _branches(ifs[:-1], ifs[-1][1]) if ifs else _zero()
        case _:
            parts = [p for p in (taken(x, column) for x in e.iter_expressions()) if p != _zero()]
            if _one() in parts or len(parts) < 2:
                return _one() if _one() in parts else parts[0] if parts else _zero()
            return exp.Case(ifs=[exp.If(this=exp.EQ(this=p, expression=_one()), true=_one()) for p in parts], default=_zero())


def _branches(ifs: list[tuple[exp.Expr, exp.Expr]], default: exp.Expr) -> exp.Expr:
    if all(x == default for _, x in ifs):
        return default
    return exp.Case(ifs=[exp.If(this=c, true=x) for c, x in ifs], default=default)


class Rough(ValueError):
    """The expression holds a node whose slope is not taken (its text in the message)."""


def _name(e: exp.Expr) -> str:
    """A node in words: a function's name (greatest), an operator's kind (gt), a window (a calculation over the rows)."""
    if isinstance(e, exp.Window):
        return "a calculation over the rows"
    return e.sql_name().lower() if isinstance(e, exp.Func) else e.key


def _one() -> exp.Expr:
    return exp.Literal.number(1)


def _zero() -> exp.Expr:
    return exp.Literal.number(0)


def _add(a: exp.Expr | None, b: exp.Expr | None) -> exp.Expr | None:
    return b if a is None else a if b is None else exp.Add(this=a, expression=b)


def _sub(a: exp.Expr | None, b: exp.Expr | None) -> exp.Expr | None:
    if b is None:
        return a
    return exp.Neg(this=exp.Paren(this=b)) if a is None else exp.Sub(this=a, expression=exp.Paren(this=b))


def _times(a: exp.Expr | None, b: exp.Expr) -> exp.Expr | None:
    """a * b, a slope times a value (None: the slope is 0)."""
    if a is None:
        return None
    if isinstance(a, exp.Literal) and a.this == "1":
        return exp.Paren(this=b.copy())
    return exp.Mul(this=exp.Paren(this=a), expression=exp.Paren(this=b.copy()))


def _over(a: exp.Expr | None, b: exp.Expr) -> exp.Expr | None:
    return None if a is None else exp.Div(this=exp.Paren(this=a), expression=exp.Paren(this=b.copy()))


def _or_zero(e: exp.Expr | None) -> exp.Expr:
    return _zero() if e is None else e


def slope(e: exp.Expr, column: str) -> exp.Expr | None:
    """∂e/∂column as an expression over the same columns; None where it is 0 everywhere (e does not read the column).
    Rough for a node whose slope is not taken, where the column is under it."""
    if not any(isinstance(c, exp.Column) and not c.table and c.name == column for c in e.walk()):
        return None
    match e:
        case exp.Column():
            return _one()
        case exp.Paren():
            return slope(e.this, column)
        case exp.Cast():
            return slope(e.this, column)
        case exp.Neg():
            d = slope(e.this, column)
            return None if d is None else exp.Neg(this=exp.Paren(this=d))
        case exp.Add():
            return _add(slope(e.this, column), slope(e.expression, column))
        case exp.Sub():
            return _sub(slope(e.this, column), slope(e.expression, column))
        case exp.Mul():
            return _add(_times(slope(e.this, column), e.expression), _times(slope(e.expression, column), e.this))
        case exp.Div():
            # (a / b)' = a' / b - (a / b) * b' / b
            top = _over(slope(e.this, column), e.expression)
            below = slope(e.expression, column)
            return _sub(top, None if below is None else _over(_times(below, e), e.expression))
        case exp.Nullif():
            if slope(e.expression, column) is not None:
                raise Rough(_name(e))
            return slope(e.this, column)       # where nullif is empty, so is every value over it but coalesce's, which takes another branch
        case exp.Coalesce():
            args = [e.this, *e.expressions]
            ds = [slope(a, column) for a in args]
            if all(d is None for d in ds):
                return None
            return exp.Case(ifs=[exp.If(this=exp.Not(this=exp.Is(this=a.copy(), expression=exp.Null())), true=_or_zero(d)) for a, d in zip(args, ds)],
                            default=_zero())
        case exp.Case():
            ifs = [(i.this, slope(i.args["true"], column)) for i in e.args.get("ifs") or []]
            default = e.args.get("default")
            dd = None if default is None else slope(default, column)
            if all(d is None for _, d in ifs) and dd is None:
                return None
            return exp.Case(ifs=[exp.If(this=c.copy(), true=_or_zero(d)) for c, d in ifs], default=_or_zero(dd) if default is not None else None)
        case _:
            raise Rough(_name(e))
