"""A measure's `round` in an answer (docs/design/rounding.md): the value rounded to n decimal places, a half away from zero, the
same on every database.

The databases round a DOUBLE differently: 1.005 to two places is 1.0 on DuckDB (1.005 * 100 is 100.49999999999999), 1.01 on
PostgreSQL through NUMERIC; and a sum added in another order lies on either side of the half. So the half is looked for in the
value times 10^n rounded to 6 more places, which both write as 100.5; the whole number that comes out is divided by 10^n, the
double nearest to the decimal wherever it is computed."""
from __future__ import annotations

from dataclasses import replace

from sqlglot import exp

from . import sqltree as t
from .calc_words import _calc
from .dialect_trees import STEADY_PLACES
from .formula import REF, Formula, parse_reference
from .model import Model, compare_of, is_share
from .request import interval_names


def places(model: Model, name: str, mods: tuple[str, ...]) -> int | None:
    """The decimal places a measure with these modifiers is rounded to: those of its `round`; none for a share or a relative
    change, which are ratios, no longer in the measure's unit."""
    if any(is_share(m) or compare_of(m) == "relative_change" for m in mods):
        return None
    x = model.measures.get(name)
    return None if x is None else x.places


def places_asked(model: Model, ref: str) -> int | None:
    """`places` of a measure as a request names it."""
    r = parse_reference(ref, frozenset(model.measures))
    return None if r is None else places(model, r.name, r.mods)


def rounded_t(v: exp.Expr, n: int) -> exp.Expr:
    """v rounded to n places (the module's docstring); + 0 makes the -0.0 of a small negative value 0."""
    ten = t.lit(10 ** n)
    scaled = t.func("round", t.times(t.cast(v, "DOUBLE"), ten), t.lit(STEADY_PLACES))
    return t.paren(t.div(t.paren(t.plus(t.func("round", scaled), t.lit(0))), ten.copy()))


def ranked(f: Formula) -> frozenset[int]:
    """The references of a formula that are the x of rank(x): it compares the values the answer shows, so that two rows equal
    to the cent share a rank whatever the last digits of their sums."""
    out = set()
    for node in f.tree.walk():
        if (c := _calc(node)) is None or c.kind != "rank":
            continue
        x = c.x
        while isinstance(x, (exp.Paren, exp.Neg)):
            x = x.this
        if isinstance(x, exp.Column) and not x.table and x.name.startswith(REF):
            out.add(int(x.name[len(REF):]))
    return frozenset(out)


def unrounded(model: Model) -> Model:
    """The model whose answers give every value as it is computed (for what reads the numbers on: an experiment)."""
    return replace(model, measures={n: x if x.places is None else replace(x, places=None) for n, x in model.measures.items()})


def as_shown(model: Model, exprs: list[tuple[str, exp.Expr]], shown: list[tuple[str, exp.Expr]],
             ranges: list[exp.Alias]) -> tuple[list[tuple[str, exp.Expr]], list[tuple[str, exp.Expr]], list[exp.Alias]]:
    """The measures' expressions (every one, and those the answer shows) and the columns of their intervals, rounded where the
    measure has a `round`: an interval's ends as its value, so that they still hold it."""
    asked = {name: n for name, _ in exprs if (n := places_asked(model, name)) is not None}
    if not asked:
        return exprs, shown, ranges
    ends = {end: asked[m] for m in asked for end in interval_names([m])}

    def of(pairs: list[tuple[str, exp.Expr]]) -> list[tuple[str, exp.Expr]]:
        return [(m, rounded_t(t.fresh(e), asked[m]) if m in asked else e) for m, e in pairs]
    return of(exprs), of(shown), [t.alias(rounded_t(t.fresh(c.this), ends[c.alias]), c.alias) if c.alias in ends else c for c in ranges]
