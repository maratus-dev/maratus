"""Whether the query of a table given by SQL makes its key unique by itself: the forms the statements of a model need, not a library
(the rules per operator are listed by Spark's DistinctKeyVisitor and Calcite's RelMdColumnUniqueness):

- GROUP BY that column and nothing else; a SELECT of aggregates without GROUP BY is one row;
- DISTINCT of that column alone, DISTINCT ON it, a UNION of one column;
- the first row of each value: `row_number() OVER (PARTITION BY key ...) = 1`, in QUALIFY or in WHERE over a subquery;
- a SELECT from one such subquery or WITH, without a join, that takes the column as it is.

Anything else (a join, a table of the model as it stands) is not known, and the key is counted in the data as any other."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache

import sqlglot
from sqlglot import exp

from ..formula import READ, fill_tables

SEVERAL = (exp.UDTF, exp.Explode, exp.GenerateSeries, exp.Anonymous)          # in a SELECT's columns: one row may become several


@dataclass(frozen=True, slots=True)
class Source:
    """What a SELECT reads: a subquery or a WITH, and the WITHs that stand before it."""
    query: exp.Expr
    withs: Mapping[str, Source]


@lru_cache(maxsize=512)
def unique_by_query(sql: str, key: str) -> bool:
    """Whether each value of the column `key` is on one row of the query, whatever the data (`sql`: a TableQuery's)."""
    tree = sqlglot.parse_one(fill_tables(sql, lambda t: f'"{t}"'), read=READ)
    return _unique(Source(tree, {}), key.lower())


def _unique(at: Source, key: str) -> bool:
    q, withs = at.query, at.withs
    if isinstance(q, exp.Subquery):
        return not q.args.get("joins") and _unique(Source(q.this, withs), key)
    if not isinstance(q, exp.Query):
        return False
    if (w := q.args.get("with_")) is not None:
        if w.args.get("recursive") or any(c.args["alias"].args.get("columns") for c in w.expressions):
            return False
        for c in w.expressions:
            withs = {**withs, c.alias.lower(): Source(c.this, withs)}
    if isinstance(q, exp.Union):
        return bool(q.args.get("distinct")) and len(q.selects) == 1 and not q.selects[0].is_star and q.selects[0].output_name.lower() == key
    if not isinstance(q, exp.Select) or any(x.find(*SEVERAL) for x in q.expressions):
        return False
    source = _source(q, withs)
    own = _column(q, key)
    if own is None:
        return False
    if q.args.get("group") is not None:
        return _grouped(q, own)
    if not any(x.is_star for x in q.expressions) and any(_aggregates(x) for x in q.expressions):
        return True                                       # the whole of the rows, one row
    if (d := q.args.get("distinct")) is not None:
        on = d.args.get("on")
        if on is not None and [_plain(x) for x in (on.expressions if isinstance(on, exp.Tuple) else [on])] == [own]:
            return True
        if on is None and len(q.expressions) == 1 and not q.expressions[0].is_star:
            return True
    conds = [c for name in ("qualify", "where") if (x := q.args.get(name)) is not None for c in _anded(x.this)]
    if any(_first(q, c, source, own) for c in conds):
        return True
    return isinstance(own, exp.Column) and source is not None and _unique(source, own.name.lower())


def _source(q: exp.Select, withs: Mapping[str, Source]) -> Source | None:
    """The one subquery or WITH the SELECT reads; None for a table of the model, a join, renamed columns."""
    f = q.args.get("from_")
    if f is None or q.args.get("joins") or q.args.get("laterals"):
        return None
    x = f.this
    if x.args.get("joins") or x.args.get("pivots") or (x.args.get("alias") is not None and x.args["alias"].args.get("columns")):
        return None
    if isinstance(x, exp.Subquery):
        return Source(x.this, withs)
    return withs.get(x.name.lower()) if isinstance(x, exp.Table) and not x.this.args.get("quoted") else None


def _column(q: exp.Select, key: str) -> exp.Expr | None:
    """What the SELECT gives as the column `key`; of a star, the column of its one source."""
    for x in q.expressions:
        if not x.is_star and x.output_name.lower() == key:
            return _plain(x.unalias())
    star = next((x for x in q.expressions if x.is_star), None)
    if star is None or q.args.get("joins") or q.args.get("laterals"):
        return None
    how = star if isinstance(star, exp.Star) else star.this
    if how.args.get("replace") or how.args.get("rename") or any(c.name.lower() == key for c in how.args.get("except_") or ()):
        return None
    return exp.column(key)


def _plain(x: exp.Expr) -> exp.Expr:
    """The expression without the case of its names, for comparing two."""
    return x.transform(lambda n: exp.to_identifier(n.name.lower()) if isinstance(n, exp.Identifier) else n)


def _same(a: exp.Expr, b: exp.Expr, q: exp.Select) -> bool:
    """Whether two expressions of the SELECT are one: `o.id` and `id` too where it reads one source."""
    if q.args.get("joins") or q.args.get("laterals"):
        return a == b
    def bare(x: exp.Expr) -> exp.Expr:
        return x.transform(lambda n: exp.column(n.this.copy()) if isinstance(n, exp.Column) else n)
    return bare(a) == bare(b)


def _grouped(q: exp.Select, own: exp.Expr) -> bool:
    g = q.args["group"]
    if g.args.get("all"):
        keys = [_plain(x.unalias()) for x in q.expressions if not _aggregates(x)]
    else:
        if any(v for k, v in g.args.items() if k != "expressions"):
            return False
        keys = [_plain(q.expressions[int(x.name) - 1].unalias()) if isinstance(x, exp.Literal) and x.is_int and 0 < int(x.name) <= len(q.expressions) else _plain(x)
                for x in g.expressions]
    return bool(keys) and all(_same(k, own, q) for k in keys)


def _aggregates(x: exp.Expr) -> bool:
    """Whether the column is an aggregate over the rows of the SELECT (not over a window)."""
    return any(not isinstance(a.parent, exp.Window) and a.find_ancestor(exp.Subquery) is None for a in x.find_all(exp.AggFunc))


def _anded(x: exp.Expr) -> list[exp.Expr]:
    x = x.unnest()
    return [*_anded(x.left), *_anded(x.right)] if isinstance(x, exp.And) else [x]


def _first(q: exp.Select, cond: exp.Expr, source: Source | None, own: exp.Expr) -> bool:
    """Whether a condition of the SELECT keeps one row per value of its column `own`: `row_number() OVER (PARTITION BY own ...) = 1`, or `n = 1`
    where the subquery it reads numbers its rows so."""
    if not isinstance(cond, (exp.EQ, exp.LTE)):
        return False
    x, one = cond.left.unnest(), cond.right.unnest()
    if isinstance(cond, exp.EQ) and isinstance(x, exp.Literal):
        x, one = one, x
    if not (isinstance(one, exp.Literal) and one.is_int and int(one.name) == 1):
        return False
    if isinstance(x, exp.Column) and q.args.get("qualify") is not None:
        x = _made(q, x.name) or x
    if isinstance(x, exp.Window):
        return _numbers(x, own, q)
    inner = source.query if source is not None else None
    if not isinstance(x, exp.Column) or not isinstance(own, exp.Column) or not isinstance(inner, exp.Select) or any(e.find(*SEVERAL) for e in inner.expressions):
        return False
    made, given = _made(inner, x.name), _column(inner, own.name.lower())
    return isinstance(made, exp.Window) and given is not None and _numbers(made, given, inner)


def _made(q: exp.Select, name: str) -> exp.Expr | None:
    """What the SELECT computes as `name`."""
    return next((s.unalias() for s in q.expressions if s.alias.lower() == name.lower()), None)


def _numbers(window: exp.Window, own: exp.Expr, q: exp.Select) -> bool:
    """Whether the window numbers the rows of each value of `own` from 1."""
    parts = window.args.get("partition_by") or []
    return isinstance(window.this, exp.RowNumber) and len(parts) == 1 and _same(_plain(parts[0]), own, q)
