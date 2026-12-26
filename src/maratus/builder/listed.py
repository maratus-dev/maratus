"""The declared values of the dimensions a request's `fill` names (`"fill": ["priority"]`), taken as found in the data: with every
combination of the other keys some measure has rows for (SEMANTICS section 5, "Declared values"; docs/design/declared-values.md)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlglot import exp

from .. import sqltree as t
from ..allowed import _lit_t
from ..fill_values import kept_values
from .core import _Core

Values = dict[int, tuple[Any, ...]]


def listed_keys(b: _Core) -> Values:
    """Position in `by` -> the declared values the request asks rows for, those its conditions let through."""
    q = b.q
    found = {j: kept_values(b.m.dimensions[k.name], q.filters, q.filter_trees) for j, k in enumerate(b.by) if k.kind == "dimension" and k.name in q.fill_values}
    return {j: vs for j, vs in found.items() if vs}


def _numbered(b: _Core, listed: Values, own: int) -> list[exp.Subquery]:
    """Per dimension the numbers of its values, one after the other (`own`: one number more, for the row's own value)."""
    return [t.subquery(b.d.sequence_t(t.lit(len(vs) + own)), f"n{j}") for j, vs in listed.items()]


def _value_t(j: int, values: Sequence[Any], own: exp.Expr) -> exp.Expr:
    """The value of the number, a literal in one CASE with the key itself: the database gives it the key's type (an enum, a DECIMAL)."""
    return t.case([(t.compare(t.col("n", f"n{j}", quoted=False), "=", t.lit(n)), _lit_t(v)) for n, v in enumerate(values, 1)], own)


def with_listed_t(b: _Core, g: str, listed: Values) -> exp.Select:
    """The keys of `g` and, for each, the same with every declared value in the place of its own: one read of `g`, whatever the
    number of dimensions (their values cross each other, and the values found)."""
    def key(j: int) -> exp.Expr:
        own = t.col(f"k{j}", "g_", quoted=False)
        return t.alias(_value_t(j, listed[j], own) if j in listed else own, f"k{j}", quoted=False)
    return t.select([key(j) for j in range(len(b.by))], t.table(g, "g_"), joins=[t.join(n, how="CROSS") for n in _numbered(b, listed, 1)], distinct=True)


def grid_t(b: _Core, g: str, listed: Values) -> exp.Select:
    """Every combination of the declared values alone, there without any row of `g` too (joined for the type of its keys only)."""
    first, *others = _numbered(b, listed, 0)
    joins = [*(t.join(n, how="CROSS") for n in others), t.join(t.table(g, "g_"), t.compare(t.lit(1), "=", t.lit(1)), "LEFT")]
    cols = [t.alias(_value_t(j, vs, t.col(f"k{j}", "g_", quoted=False)), f"k{j}", quoted=False) for j, vs in listed.items()]
    return t.select(cols, first, joins=joins, distinct=True)


__all__ = ["Values", "grid_t", "listed_keys", "with_listed_t"]
