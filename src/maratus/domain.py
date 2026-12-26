"""power, sqrt, ln and exp of a formula outside their domain are empty, as a division by 0 is (SEMANTICS section 3): the argument
is made empty there, so that no database raises and none gives NaN or inf where another raises. Each rule changes an argument
in place; `COPIES` says how many times it then writes it (request_formulas.py holds a request to it)."""
from __future__ import annotations

from sqlglot import exp

DOMAIN = (exp.Sqrt, exp.Ln, exp.Exp, exp.Pow)
EXP_MAX = 701        # e^701 is about 4e304; a DOUBLE ends at e^709.78, past which some databases raise
COPIES: dict[type[exp.Expr], int] = {exp.Sqrt: 2, exp.Ln: 1, exp.Exp: 1, exp.Pow: 4}     # the most times an argument is written


def _number(value: float) -> exp.Expr:
    return exp.Literal.number(value)


def _where(value: exp.Expr, condition: exp.Expr) -> exp.Case:
    """value where the condition holds, empty elsewhere."""
    return exp.Case(ifs=[exp.If(this=condition, true=value)])


def _paren(x: exp.Expr) -> exp.Expr:
    return x.copy() if isinstance(x, (exp.Column, exp.Literal, exp.Paren)) else exp.Paren(this=x.copy())


def _constant(x: exp.Expr) -> float | None:
    """The value of a number written as such, maybe with a sign or parentheses."""
    x = x.unnest()
    if isinstance(x, exp.Neg):
        inner = _constant(x.this)
        return None if inner is None else -inner
    return float(x.this) if isinstance(x, exp.Literal) and not x.is_string else None


def _power_base(a: exp.Expr, b: exp.Expr) -> exp.Expr | None:
    """The base of power(a, b) made empty outside the domain: a < 0 with a fractional b, a = 0 with b < 0. None: every a is in it."""
    k = _constant(b)
    zero = _number(0)
    if k is None:
        whole = exp.EQ(this=_paren(b), expression=exp.Floor(this=b.copy()))
        inside = exp.Or(this=exp.Or(this=exp.GT(this=_paren(a), expression=zero),
                                    expression=exp.Paren(this=exp.And(this=exp.EQ(this=_paren(a), expression=zero.copy()),
                                                                      expression=exp.GTE(this=_paren(b), expression=zero.copy())))),
                        expression=exp.Paren(this=exp.And(this=exp.LT(this=_paren(a), expression=zero.copy()), expression=whole)))
        return _where(a.copy(), inside)
    if k == int(k):
        return None if k >= 0 else exp.Nullif(this=a.copy(), expression=zero)
    if k > 0:
        return _where(a.copy(), exp.GTE(this=_paren(a), expression=zero))
    return exp.Nullif(this=exp.Greatest(this=a.copy(), expressions=[zero]), expression=zero.copy())


def in_domain(node: exp.Expr) -> exp.Expr:
    """The node with its argument empty outside the function's domain (in place)."""
    match node:
        case exp.Sqrt():
            node.set("this", _where(node.this.copy(), exp.GTE(this=_paren(node.this), expression=_number(0))))
        case exp.Ln():         # one writing: greatest() of 0 or less, or of an empty value, is 0 or empty on every database
            node.set("this", exp.Nullif(this=exp.Greatest(this=node.this.copy(), expressions=[_number(0)]), expression=_number(0)))
        case exp.Exp():        # past the end of a DOUBLE: empty
            node.set("this", exp.Nullif(this=exp.Least(this=node.this.copy(), expressions=[_number(EXP_MAX)]), expression=_number(EXP_MAX)))
        case exp.Pow():
            base = _power_base(node.this, node.expression)
            if base is not None:
                node.set("this", base)
    return node
