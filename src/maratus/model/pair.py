"""A row and another of its fact joined by a condition over the two (`pairs`, model/pairs.py): the parts of the condition, what ties the two rows,
and whether it could hold between a row and itself."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlglot import exp

from ..formula import _parse

PairAgg = Literal["count", "sum", "min", "max", "first", "last"]
THIS = "this"                   # the row itself in a pair's condition; plain columns are the other row's


@dataclass(frozen=True, slots=True)
class Pair:
    name: str
    agg: PairAgg
    expr: str | None            # SQL over the other row (none of a count)
    where: str                  # SQL over the two rows

    @property
    def own(self) -> tuple[str, ...]:
        """The columns of the row itself the condition reads."""
        return tuple(dict.fromkeys(c.name for c in _parse(self.where).find_all(exp.Column) if c.table == THIS))

    @property
    def tied(self) -> tuple[tuple[str, str], ...]:
        """(other, own) of each `column = this.column` that has to hold: what the rows are joined by."""
        return tuple((a.name, b.name) for a, b in equal(self.where) if isinstance(a, exp.Column) and isinstance(b, exp.Column))


def _parts(where: str) -> list[exp.Expr]:
    """The conditions that all have to hold."""
    todo, out = [_parse(where)], list[exp.Expr]()
    while todo:
        x = todo.pop()
        if isinstance(x, exp.Paren):
            todo.append(x.this)
        elif isinstance(x, exp.And):
            todo += [x.expression, x.this]
        else:
            out.append(x)
    return out


def _sides(x: exp.Expr) -> set[bool]:
    """Whose columns it reads: the row's own (True), the other's (False)."""
    return {c.table == THIS for c in x.find_all(exp.Column)}


def equal(where: str) -> list[tuple[exp.Expr, exp.Expr]]:
    """(a value of the other row, one of the row itself) of the equalities that have to hold between the two."""
    out = []
    for x in _parts(where):
        if isinstance(x, exp.EQ):
            a, b = x.this, x.expression
            if _sides(a) == {True} and _sides(b) == {False}:
                a, b = b, a
            if _sides(a) == {False} and _sides(b) == {True}:
                out.append((a, b))
    return out


def never_itself(where: str) -> bool:
    """Whether the condition cannot hold between a row and itself, as it is written: with the row on both sides one part says x <> x, x < x or
    x > x, or one says a = b and another a <> b."""
    def itself(x: exp.Expr) -> exp.Expr:
        return x.transform(lambda n: exp.column(n.this.copy()) if isinstance(n, exp.Column) and n.table == THIS else n)
    equal, unequal = set[frozenset[str]](), set[frozenset[str]]()
    for x in map(itself, _parts(where)):
        if isinstance(x, exp.EQ | exp.NEQ | exp.LT | exp.GT):
            sides = frozenset((x.this.sql(), x.expression.sql()))
            if not isinstance(x, exp.EQ) and len(sides) == 1:
                return True
            (equal if isinstance(x, exp.EQ) else unequal).add(sides)
    return not equal.isdisjoint(unequal)
