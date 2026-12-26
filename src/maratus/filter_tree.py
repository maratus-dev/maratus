"""The conditions over several dimensions in `filters`, joined by its keys `or` and `and`, as Cube's `and` / `or` filters.

    "filters": {"channel": ["web"], "or": [{"sale_marital_status": "M", "sale_education": "College"},
                                           {"sale_marital_status": "S", "sale_price": {"between": [50, 100]}}]}

A node is a mapping, all of whose entries must hold: a dimension with what a filter takes (values, or `in`, `not`,
`between`, `empty`), or `or` or `and` with a list of nodes. Names are checked against the model; values
reach SQL only as escaped literals, as a filter's do. An instance that ignores a dimension (`@ignore(d)`) reads the
condition without its parts on that dimension, as DAX's REMOVEFILTERS of one column of a filter over several columns
keeps the filter on the others (docs/design/filter-tree.md).
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any, assert_never

from sqlglot import exp

from . import sqltree as t
from .allowed import Allowed, _allowed
from .dialect import DuckDB
from .errors import Conflict, QueryError, UnknownDimension, _dimension_words, _suggest
from .filter_values import refuse_label, refuse_unlisted
from .limits import MAX_DEPTH
from .model import Model
from .model.refs import LIFECYCLE, PART_OF, UNIT_OF
from .request import no_parameter
from .request_filters import JOINS, Join

EVERY = "__every"      # a part of a condition that each value of a row must pass, in the condition's tree until lift_every


@dataclass(frozen=True, slots=True)
class FilterTree:
    """A condition of a request: one dimension's value allowed (`match`), or parts joined by AND or OR."""
    match: tuple[str, Allowed] | None = None
    join: Join = "and"
    parts: tuple[FilterTree, ...] = ()

    def dims(self) -> tuple[str, ...]:
        """The dimensions the condition reads, in order, each once."""
        if self.match is not None:
            return (self.match[0],)
        return tuple(dict.fromkeys(d for p in self.parts for d in p.dims()))

    def sql_t(self, column: Callable[[str], t.Piece], dialect: DuckDB, many: Callable[[str], bool] | None = None) -> exp.Expr:
        """The condition, `column` giving the expression of a dimension's value. A part with `every` on a dimension `many`
        says has several values per row is marked (every_t), for the rows met through its bridge (lift_every); on any other
        dimension a row has one value and `every` changes nothing."""
        if self.match is not None:
            d, allowed = self.match
            out = t.paren(allowed.sql_t(column(d), dialect))
            return every_t(out) if allowed.every and many is not None and many(d) else out
        parts = [p.sql_t(column, dialect, many) for p in self.parts]
        match self.join:
            case "and":
                return t.paren(t.and_(*parts))
            case "or":
                return t.paren(t.or_(*parts))
            case _:
                assert_never(self.join)

    def holds(self, passes: Callable[[str, Allowed], bool]) -> bool:
        """Whether the condition holds, `passes` telling whether a dimension's value of the row is allowed (for evaluators)."""
        if self.match is not None:
            return passes(*self.match)
        match self.join:
            case "and":
                return all(p.holds(passes) for p in self.parts)
            case "or":
                return any(p.holds(passes) for p in self.parts)
            case _:
                assert_never(self.join)

    def without(self, dims: Collection[str]) -> FilterTree | None:
        """The condition with its parts on `dims` taken out (None: nothing is left to hold, every row passes): a part on
        an ignored dimension holds for every row, so an OR with such a part holds too."""
        if not dims or not set(self.dims()) & set(dims):
            return self
        if self.match is not None:
            return None
        kept = [p.without(dims) for p in self.parts]
        match self.join:
            case "and":
                left = [p for p in kept if p is not None]
            case "or":
                left = [] if any(p is None for p in kept) else [p for p in kept if p is not None]
            case _:
                assert_never(self.join)
        return None if not left else left[0] if len(left) == 1 else FilterTree(join=self.join, parts=tuple(left))

    def size(self) -> int:
        """The values it holds (limits.MAX_VALUES)."""
        return self.match[1].size() if self.match is not None else sum(p.size() for p in self.parts)

    def spec(self) -> dict[str, Any]:
        """As a request writes it."""
        if self.match is not None:
            return {self.match[0]: self.match[1].spec()}
        return {self.join: [p.spec() for p in self.parts]}

    def text(self) -> str:
        """In words, for descriptions: `(country in (DE) and channel in (ads)) or country in (FR)`."""
        if self.match is not None:
            return self.match[1].text(self.match[0])
        return f" {self.join} ".join(f"({x})" if p.match is None else x for p, x in ((p, p.text()) for p in self.parts))


def every_t(cond: exp.Expr) -> exp.Expr:
    """The mark of a condition that each value of a row must pass: true for the row when none of the rows met through the
    bridge fails it. Not SQL: lift_every takes it out of the tree."""
    return t.func(EVERY, cond)


def lift_every(conds: Sequence[exp.Expr], table: str | None = None) -> tuple[list[exp.Expr], dict[str, exp.Expr]]:
    """The conditions with each marked part (every_t) read from a column of the row, and the columns to make (name -> the
    condition each row met has to pass): the same condition gets one column."""
    names: dict[exp.Expr, str] = {}

    def lifted(node: exp.Expr) -> exp.Expr:
        if not (isinstance(node, exp.Anonymous) and str(node.this).lower() == EVERY):
            return node
        name = names.setdefault(node.expressions[0], f"{EVERY}{len(names)}")
        return t.paren(t.compare(t.column(name, table), "=", t.lit(1)))
    out = [c.transform(lifted) for c in conds]
    return out, {name: cond for cond, name in names.items()}


def conjuncts(w: FilterTree | None) -> tuple[FilterTree, ...]:
    """The parts of a condition that must all hold: a top AND split into its parts (each applied on its own)."""
    if w is None:
        return ()
    if w.match is None and w.join == "and":
        return tuple(c for p in w.parts for c in conjuncts(p))
    return (w,)


def parse_filter_tree(model: Model, spec: Any, at: str = "filters", depth: int = 0) -> FilterTree:
    """A mapping of `filters`, checked against the model: `at` names the place in errors (filters.or[1].country), `depth`
    counts the `or` and `and` it is in (at most MAX_DEPTH)."""
    if depth > MAX_DEPTH:
        raise QueryError(f"filters: at most {MAX_DEPTH} levels of `or` and `and`, one inside another")
    if not isinstance(spec, dict) or not spec:
        raise QueryError(f"{at}: expected a mapping of dimension -> values, `or` and `and` each with a list of such mappings")
    nodes = tuple(_joined(model, k, v, at, depth) if k in JOINS else _leaf(model, k, v, at) for k, v in spec.items())
    return nodes[0] if len(nodes) == 1 else FilterTree(join="and", parts=nodes)


def _joined(model: Model, join: str, parts: Any, at: str, depth: int) -> FilterTree:
    if not isinstance(parts, list) or not parts:
        raise QueryError(f"{at}.{join}: expected a non-empty list of conditions")
    nodes = tuple(parse_filter_tree(model, p, f"{at}.{join}[{k}]", depth + 1) for k, p in enumerate(parts))
    return nodes[0] if len(nodes) == 1 else FilterTree(join="and" if join == "and" else "or", parts=nodes)


def _leaf(model: Model, d: str, values: Any, at: str) -> FilterTree:
    if d not in model.dimensions:
        no_parameter(model, d, at)
        if model.calendar.unit(d) is not None or d in PART_OF or d in UNIT_OF or d.startswith(LIFECYCLE) or d in model.axes:
            raise Conflict(f"{at}: {d} says when, and stands beside `or` and `and`, not inside them (not built); every entry holds: "
                           f'"filters": {{"{d}": ..., "or": [...]}}')
        raise UnknownDimension(f"{at}: unknown dimension {d!r}", _suggest(d, _dimension_words(model, calendar=False)))
    a = _allowed(d, values, at, dates=model.dimensions[d].value_type == "date")
    refuse_unlisted(model.dimensions[d], a, at)
    refuse_label(model.dimensions[d], a, at)
    return FilterTree(match=(d, a))
