"""Which rows a value of the rows beside a row is read among (`where` of a value of `previous` and `next` and of a `row_number`): a
condition on that row alone, over the fact's columns and {dimensions} of its table and of those it joins. The rules are in
SEMANTICS.md, section 1, the design in docs/design/nearest-row.md. The rows are marked before any of them is picked: 1 where the
condition holds, 0 where it does not or cannot be told."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from sqlglot import exp

from .. import sqltree as sq
from ..formula import columns_in, dimensions_of, fill, qualify, reads_as_of
from .checks import _condition
from .keys import _mapping
from .objects import Dimension, Fact, Hop, Model, ModelError
from .tables import _own_table

FITS = "__fits"                 # the column of a row's mark, one per condition of the fact
Link = Callable[[tuple[Hop, ...]], list[exp.Join]]          # the joins of the tables on the way, each by its key


def fits_of(name: str, v: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """(the name of a value, its `where`), of `previous`, `next` and `row_number`, in their order."""
    out = []
    for key in ("previous", "next", "row_number"):
        for n, given in _mapping(v.get(key), f"fact {name}: {key}").items():
            if not isinstance(given, dict) or given.get("where") is None:
                continue
            where = given["where"]
            if not isinstance(where, str) or not where.strip():
                raise ModelError(f"fact {name}: {key}.{n}: where is the condition of the rows it is read among (where: \"status = 'paid'\"), got {where!r}")
            out.append((str(n), where.strip()))
    return tuple(out)


def row_condition(where: str, fact: Fact, dimensions: Mapping[str, Dimension], routes: Mapping[str, Mapping[str, tuple[Hop, ...]]], bridges: set[str],
                  what: str, whose: str) -> None:
    """A condition on a fact's row alone, checked as a measure's `where` is: valid SQL over the fact's columns and {dimension} placeholders
    of dimensions of tables it joins, not a computed dimension or one behind a bridge."""
    _condition(where, dict(dimensions), what)
    _own_table(fill(where, lambda d: f'"__d_{d}"'), fact.table, what, "read another table through a {dimension}")
    for d in dimensions_of(where):
        x = dimensions[d]
        if x.measure or x.state or x.take or x.over or x.of_facts:
            raise ModelError(f"{what}: reads {{{d}}}, which is not a dimension of a table; a condition of {whose} "
                             f"reads columns of {fact.name} and dimensions of its joined tables")
        route = routes[fact.name].get(x.table)
        if route is None:
            raise ModelError(f"{what}: reads {{{d}}}, and {fact.name} has no link to it")
        if any(h.to in bridges for h in route):
            bridge = next(h.to for h in route if h.to in bridges)
            raise ModelError(f"{what}: reads {{{d}}}, which {fact.name} reaches through the bridge {bridge}: a row has several "
                             "values there, not one")


def check_fits(dimensions: Mapping[str, Dimension], facts: Mapping[str, Fact], routes: Mapping[str, Mapping[str, tuple[Hop, ...]]], bridges: set[str]) -> None:
    """The `where` of every value of the rows beside a row reads that row alone, before any such value is made."""
    for f in facts.values():
        for n, where in f.fits if f.of is None else ():
            what = f"fact {f.name}: {side_of(f, n)}.{n}: where"
            if reads_as_of(where):
                raise ModelError(f"{what}: reads {{as_of}}; which rows fit is a property of the rows, not of a request (not built)")
            row_condition(where, f, dimensions, routes, bridges, what, "a value of the rows beside a row")
            if made := [c for c in columns_in(fill(where, lambda _: "NULL")) if c in f.row_values]:
                raise ModelError(f"{what}: reads {made[0]}, which a row has only once the rows around it are read; read the fact's columns and {{dimensions}}")


def side_of(f: Fact, name: str) -> str:
    return "previous" if name in dict(f.previous) else "next" if name in dict(f.next) else "row_number"


def fit_t(f: Fact, name: str, alias: str) -> exp.Expr | None:
    """The mark of a row (`alias`) for the value `name`: 1 where its `where` holds, else 0. None for a value read among all the rows."""
    wheres = dict(f.fits)
    return sq.column(_mark(f, wheres[name]), alias) if name in wheres else None


def _mark(f: Fact, where: str) -> str:
    return f"{FITS}{list(dict.fromkeys(w for _, w in f.fits)).index(where)}"


def marked_t(m: Model, f: Fact, rows: exp.Expr, link: Link) -> exp.Select:
    """The fact's rows (`rows`, as FROM reads its table under its own name) with a mark per condition (fit_t). The tables its {dimensions}
    are of are joined by the fact's own ways to them, whichever relationship a measure reads it by."""
    own = f
    while own.of is not None:
        own = m.facts[own.of]
    hops: list[Hop] = []
    for d in dict.fromkeys(d for _, where in f.fits for d in dimensions_of(where)):
        hops += [h for h in m.route(own, m.dimensions[d].table) or () if h not in hops]

    def mark(where: str) -> exp.Expr:
        read = qualify(fill(where, lambda d: f"({m.dimensions[d].sql_at(f.table)})"), f.table)
        return sq.aliased(sq.case([(sq.paren(read), sq.lit(1))], sq.lit(0)), _mark(f, where))
    return sq.select([sq.star(f.table), *(mark(w) for w in dict.fromkeys(w for _, w in f.fits))], rows, joins=link(tuple(hops)))
