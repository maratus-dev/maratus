"""BY_CLOCKS: what an answer reads that takes the time between two moments by the clocks on the wall, an hour off when they change between the two (SEMANTICS section 15).
In the SQL of a measure, a dimension or a funnel: a form that model/moments.py does not know as two moments. In a formula: two measures that are each a time (the least or the
greatest of a column of moments), whose values are what the clocks show."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

from sqlglot import exp

from .caveats import read_by
from .compared import Walked
from .formula import READ, REF, parse_formula
from .model import Model
from .model.moments import FINE
from .model.zones import turns_of
from .notes import Note
from .request import Query

COLUMNS = ("it is the time that passed as `date_diff('second', a, b)`, `a - b` or `epoch(a) - epoch(b)` of the columns themselves (or of `previous` and `next` values of them), each "
           "alone, some time before or after, or in coalesce, least, greatest or CASE")
VALUES = "take the time on the rows, before they are aggregated: a table of `groups` with the two moments, or `previous`"


def by_clocks_notes(model: Model, q: Query, walked: list[Walked]) -> list[Note]:
    """A note for each form the answer reads, where the clocks change within a year before as_of or each row has its own."""
    if not model.by_clocks and not model.clock_values:
        return []
    as_of = q.as_of or model.default_as_of()
    if not (model.row_zones or turns_of(model.timezone, as_of - dt.timedelta(days=400), as_of)):
        return []
    measures, dimensions, facts = read_by(model, q, walked, ())
    funnels = [n for n, fn in model.funnels.items() if any((of := model.measures[m].funnel) is not None and of[0] == fn.name for m in measures)]
    read = {("measure", n) for n in measures} | {("dimension", n) for n in dimensions} | {("funnel", n) for n in funnels} | {("fact", f.name) for f in facts}
    return [Note("BY_CLOCKS", said) for key, said in forms(model) if key in read]


def forms(model: Model) -> Iterator[tuple[tuple[str, str], str]]:
    """(what of the model, its name) and what is said of it."""
    by = "takes the time between two moments by the clocks on the wall, an hour off when they change between the two"
    for (kind, n), form in model.by_clocks.items():
        yield (kind, n), (f"fact {n}: its rows are at `{form}`, what the clocks of their places show, not an instant: their order and the time between them are by those clocks; name one column alone"
                          if kind == "fact" else f"{kind} {n}: `{form}` {by}; {COLUMNS}")
    for n, x in model.measures.items() if model.clock_values else ():
        if not x.base and not x.nested and x.expr and (found := _between(x.expr, model)) is not None:
            yield ("measure", n), f"measure {n}: `{found}` {by}: the measures are what the clocks show; {VALUES}"


def _between(text: str, model: Model) -> str | None:
    """The first difference in a formula with a measure that is a time on both sides."""
    f = parse_formula(text, frozenset(model.measures))

    def timed(x: exp.Expr) -> bool:
        return any(c.name.startswith(REF) and f.refs[int(c.name.removeprefix(REF))].name in model.clock_values for c in x.find_all(exp.Column))

    def sides(n: exp.Expr) -> tuple[exp.Expr, exp.Expr] | None:
        match n:
            case exp.Sub():
                return n.this, n.expression
            case exp.DateDiff() if n.text("unit").lower() in FINE:
                return n.this, n.expression
            case exp.Anonymous() if n.name.lower() in ("date_sub", "datesub") and len(n.expressions) == 3 or n.name.lower() == "age" and len(n.expressions) == 2:
                return n.expressions[-2], n.expressions[-1]
            case _:
                return None
    for n in f.tree.find_all(exp.Sub, exp.DateDiff, exp.Anonymous):
        if (two := sides(n)) is not None and all(map(timed, two)):
            return n.transform(lambda c: exp.column(f.refs[int(c.name.removeprefix(REF))].name) if isinstance(c, exp.Column) and c.name.startswith(REF) else c).sql(dialect=READ)
    return None
