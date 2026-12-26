"""Columns named by a word of SQL (`at`, `end`, `group`): DuckDB reads such a name after its table's (`u.at`) and not alone, so where the
model's SQL is written into a statement as it stands (a measure's value and condition, a funnel's steps, a watermark) it names the table."""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ..formula import columns_in, fill, placeholders
from .error import ModelError
from .rewrite import with_columns

if TYPE_CHECKING:
    from .objects import Model

# the names DuckDB 2.0 fails to read as a column's own in `SELECT (w) ... WHERE w > 0`, that the parser of the model's SQL takes for one
_WORDS = (
    "all analyse anti array asc asof asymmetric at authorization binary both by cast check collate collation column concurrently constraint "
    "default deferrable do end foreign freeze full group in initially is isnull lambda leading left limit natural offset order overlaps "
    "pivot_longer placing primary references right semi similar some symmetric table to trailing unique unpack variadic verbose window")
WORDS = frozenset(_WORDS.split())


def with_words(model: Model) -> Model:
    """The model with those texts naming the table of such a column. A table of such a name is refused: every column would be read after it."""
    if named := next((n for n in (*model.tables, *(f.table for f in model.facts.values())) if n.lower() in WORDS), None):
        made = model.is_derived(named) or model.inputs(named) is not None
        raise ModelError(f"table {named}: the name is a word of SQL, and DuckDB reads no column after it ({named}.x): give the table another name"
                         + ("" if made else f" and say where its rows are, `source: '\"{named}\"'`"))
    def sql(text: str, table: str) -> str:
        read = {c for c in columns_in(fill(text, lambda _: "NULL") if placeholders(text) else text) if c.lower() in WORDS}
        return with_columns(text, read, (), lambda c: f"{table}.{c}") if read else text
    facts = model.facts
    # a distinct count of the entity's own column is known by its name
    measures = {n: replace(x, expr=x.expr and (x.expr if x.expr == facts[x.fact].entity else sql(x.expr, facts[x.fact].table)), where=x.where and sql(x.where, facts[x.fact].table))
                if x.base and x.fact in facts else x for n, x in model.measures.items()}
    funnels = {n: replace(fn, steps=tuple((s, sql(c, facts[fn.fact].table)) for s, c in fn.steps),
                          exclude=tuple(replace(e, where=sql(e.where, facts[fn.fact].table)) for e in fn.exclude)) for n, fn in model.funnels.items()}
    marked = {n: replace(f, watermark=sql(f.watermark, model.marked(f))) if f.watermark else f for n, f in facts.items()}
    return replace(model, measures=measures, funnels=funnels, facts=marked)
