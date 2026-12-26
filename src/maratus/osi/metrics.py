"""An Ossie metric's expression as measures of a model: each aggregate a base measure of its dataset's fact, the
arithmetic around them a derived measure.

`SUM(net) FILTER (WHERE status = 'paid')` is a base measure (agg sum, expr the field net's expression, where the
condition over the dataset's columns); `AGG(orders.revenue) / NULLIF(COUNT(DISTINCT customers.id), 0)` a derived
measure over revenue and a base measure made for the distinct count (named after the metric, or one that exists
already with the same definition). What has no form here is refused with the reason, never approximated in silence:
an aggregate the model does not have (STDDEV_POP, VARIANCE, PERCENTILE_DISC, SUM(DISTINCT ...)), a window function,
a field outside an aggregate, an aggregate over two datasets at once, a measure of the source (`AGG(source.m)`).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from ..model.refs import QUANTILE
from .sql import duck

AGGS: dict[type[exp.Expr], str] = {exp.Sum: "sum", exp.Avg: "avg", exp.Min: "min", exp.Max: "max", exp.Median: "median",
                                   exp.Stddev: "stddev", exp.StddevSamp: "stddev"}
REFUSED: dict[type[exp.Expr], str] = {
    exp.StddevPop: "STDDEV_POP, the population's standard deviation (the model's stddev is the sample's)",
    exp.Variance: "VARIANCE (the model has the standard deviation, not the variance)",
    exp.VariancePop: "VAR_POP (the model has the sample's standard deviation only)",
    exp.PercentileDisc: "PERCENTILE_DISC, a value of the data (the model's quantiles interpolate, as PERCENTILE_CONT)",
}
PART = "__part"


class Refused(ValueError):
    """What a metric needs and a model cannot express; the text says what."""


@dataclass(frozen=True, slots=True)
class Base:
    """A base measure as a model writes it."""
    fact: str
    agg: str
    expr: str | None = None
    where: str | None = None

    def entry(self) -> dict[str, Any]:
        out: dict[str, Any] = {"fact": self.fact, "agg": self.agg}
        if self.expr is not None:
            out["expr"] = self.expr
        if self.where is not None:
            out["where"] = self.where
        return out


class Metrics:
    """Metrics read into measures. The callbacks know the document: `field(dataset, name)` the DuckDB expression of a
    field, `dataset(name)` a dataset's name as written, `fact(dataset)` the fact a dataset's metrics count,
    `metric(dataset, name)` the measure a dataset's metric became; each raises Refused."""

    def __init__(self, field: Callable[[str, str], exp.Expr], dataset: Callable[[str], str], fact: Callable[[str], str],
                 metric: Callable[[str, str], str], taken: Callable[[str], bool]):
        self.field, self.dataset, self.fact, self.metric, self.taken = field, dataset, fact, metric, taken
        self.bases: dict[Base, str] = {}
        self.notes: list[str] = []

    def read(self, name: str, tree: exp.Expr, home: str | None) -> dict[str, dict[str, Any]]:
        """The measures of a metric (`home`: the dataset of a dataset-scoped one): name -> entry, the metric's last."""
        parts: list[Base | str] = []

        def part(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Window):
                raise Refused("a window function: a measure is an aggregate of rows, a calculation over the answer is a request's formula")
            found = self._aggregate(node, home, name)
            if found is None:
                return node
            parts.append(found)
            return exp.column(f"{PART}{len(parts) - 1}")

        out = tree.copy().transform(part)
        if not parts:
            raise Refused("no aggregate: a metric aggregates rows")
        if stray := [c.sql() for c in out.find_all(exp.Column) if not c.name.startswith(PART)]:
            raise Refused(f"reads {stray[0]} outside an aggregate")
        if isinstance(out, exp.Column) and isinstance(parts[0], Base):
            self.bases.setdefault(parts[0], name)
            return {name: parts[0].entry()}
        entries: dict[str, dict[str, Any]] = {}
        names: list[str] = []
        for p in parts:
            if isinstance(p, str):
                names.append(p)
                continue
            if p not in self.bases:
                i = len(entries) + 1
                n = f"{name}_{i}"
                while self.taken(n) or n in entries or n == name:
                    i += 1
                    n = f"{name}_{i}"
                self.bases[p] = n
                entries[n] = p.entry()
            names.append(self.bases[p])

        def named(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and node.name.startswith(PART):
                return exp.column(names[int(node.name[len(PART):])])
            return node
        entries[name] = {"expr": duck(out.transform(named))}
        return entries

    def _aggregate(self, node: exp.Expr, home: str | None, name: str) -> Base | str | None:
        """The base measure (or the measure AGG names) an aggregate node is, None for any other node."""
        where = None
        inner = node
        if isinstance(node, exp.Filter):
            inner = node.this
            if isinstance(inner, exp.Agg):
                raise Refused("AGG(...) takes no FILTER")
            where = node.expression.this if isinstance(node.expression, exp.Where) else node.expression
        if isinstance(inner, exp.Agg):
            return self._reference(inner, home)
        q: float | None = None
        arg: exp.Expr | None
        if isinstance(inner, exp.WithinGroup):
            fn, order = inner.this, inner.expression
            if type(fn) in REFUSED:
                raise Refused(REFUSED[type(fn)])
            if not isinstance(fn, exp.PercentileCont) or not isinstance(order, exp.Order) or len(order.expressions) != 1:
                raise Refused(f"{inner.sql()}: of the ordered aggregates only PERCENTILE_CONT(q) WITHIN GROUP (ORDER BY x)")
            ordered = order.expressions[0]
            q, arg = _fraction(fn.this), ordered.this
            agg = "quantile"
            if ordered.args.get("desc"):
                q = round(1 - q, 12)
        elif isinstance(inner, exp.PercentileCont):          # DuckDB's quantile_cont(x, q)
            q, arg, agg = _fraction(inner.expression), inner.this, "quantile"
        elif isinstance(inner, exp.Anonymous) and inner.name.upper() == "APPROX_PERCENTILE" and len(inner.expressions) == 2:
            q, arg, agg = _fraction(inner.expressions[1]), inner.expressions[0], "quantile"
            self.notes.append(f"metric {name}: APPROX_PERCENTILE is read as the exact interpolated quantile")
        elif isinstance(inner, exp.ApproxDistinct):
            arg, agg = inner.this, "count_distinct"
            self.notes.append(f"metric {name}: APPROX_COUNT_DISTINCT is read as an exact distinct count (a request may ask for approximate ones)")
        elif isinstance(inner, exp.Count):
            arg, agg = inner.this, "count"
            if isinstance(arg, exp.Star):
                arg = None
            elif isinstance(arg, exp.Distinct):
                if len(arg.expressions) != 1:
                    raise Refused("COUNT(DISTINCT ...) of several expressions")
                arg, agg = arg.expressions[0], "count_distinct"
        elif type(inner) in AGGS:
            arg, agg = inner.this, AGGS[type(inner)]
            if isinstance(arg, exp.Distinct):
                raise Refused(f"{agg.upper()}(DISTINCT ...): the model aggregates every row (count_distinct aside)")
        elif type(inner) in REFUSED:
            raise Refused(REFUSED[type(inner)])
        elif isinstance(inner, exp.AggFunc):
            raise Refused(f"the aggregate {inner.sql()}, which the model does not have")
        else:
            return None
        if q is not None:
            agg = f"quantile({q!r})"
            if not QUANTILE.fullmatch(agg):
                raise Refused(f"a quantile of {q}: the model takes a fraction from 0 to 1 written with a point (0.9)")
        dataset, expr, cond = self._columns(arg, where, home)
        return Base(self.fact(dataset), agg, expr, cond)

    def _reference(self, node: exp.Agg, home: str | None) -> str:
        ref = node.this
        if not isinstance(ref, exp.Column) or not ref.table:
            raise Refused(f"{node.sql()}: AGG takes one dataset.metric")
        if home is not None:
            raise Refused(f"{node.sql()}: a measure of the dataset's source (a measure relation), which the model does not read")
        return self.metric(self.dataset(ref.table), ref.name)

    def _columns(self, arg: exp.Expr | None, where: exp.Expr | None, home: str | None) -> tuple[str, str | None, str | None]:
        """The dataset an aggregate reads, its argument and condition over that dataset's columns (DuckDB's SQL)."""
        used: set[str] = set()

        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.AggFunc):
                raise Refused(f"an aggregate inside an aggregate ({node.sql()})")
            if not isinstance(node, exp.Column):
                return node
            if home is not None:
                if node.table and node.table.lower() == "source":
                    used.add(home)
                    return exp.column(node.name)
                if node.table:
                    raise Refused(f"{node.sql()}: a dataset's metric reads its own fields (unqualified) and its source's columns (source.column)")
                used.add(home)
                return _wrapped(self.field(home, node.name))
            if not node.table:
                raise Refused(f"{node.sql()}: a model's metric names fields as dataset.field")
            dataset = self.dataset(node.table)
            used.add(dataset)
            return _wrapped(self.field(dataset, node.name))

        a = None if arg is None else arg.copy().transform(put)
        w = None if where is None else where.copy().transform(put)
        if len(used) > 1:
            raise Refused(f"an aggregate over the datasets {', '.join(sorted(used))} at once: a base measure counts the rows of one fact")
        if not used:
            if home is None:
                raise Refused("COUNT(*) in a model's metric: name the dataset, COUNT(dataset.field) or a dataset's metric")
            used.add(home)
        return used.pop(), None if a is None else duck(a), None if w is None else duck(w)


def _wrapped(tree: exp.Expr) -> exp.Expr:
    return tree.copy() if isinstance(tree, (exp.Column, exp.Paren, exp.Literal)) else exp.Paren(this=tree.copy())


def _fraction(node: Any) -> float:
    try:
        q = float(node.this) if isinstance(node, exp.Literal) and not node.is_string else float("nan")
    except (TypeError, ValueError):
        q = float("nan")
    if not 0 < q < 1:
        raise Refused(f"a quantile of {node.sql() if isinstance(node, exp.Expr) else node}: a fraction from 0 to 1")
    return q
