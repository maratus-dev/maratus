"""Names of the draft's entries, from the queries' aliases and columns: plain identifiers, never a word the engine
reserves (`month`, `cohort_...`), never one name for two entries of the model."""
from __future__ import annotations

import re
from typing import Any

from sqlglot import exp

from ..model.refs import FISCAL_GRAINS, GRAINS, PERIOD, RETAIL_GRAINS
from .exprs import Agg, Col, literal

RESERVED = frozenset({*GRAINS, *FISCAL_GRAINS, *RETAIL_GRAINS, PERIOD, "as_of", "cohort", "anchor", "entity", "step", "part", "value", "is_total", "is_other"})
RESERVED_PREFIXES = ("cohort_", "life_", "stage_", "lifecycle_", "is_total_")
LONGEST = 48


def ident(text: str, fallback: str = "x") -> str:
    """A plain lower-case identifier made of a text: letters, digits and single underscores."""
    out = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:LONGEST].strip("_")
    if not out:
        out = fallback
    return out if out[0].isalpha() or out[0] == "_" else f"{fallback}_{out}"


class Names:
    """Names given so far, one namespace for every entry of the model."""

    def __init__(self) -> None:
        self.taken: set[str] = set()

    def free(self, name: str) -> bool:
        return name not in self.taken and name not in RESERVED and not name.startswith(RESERVED_PREFIXES)

    def give(self, *wishes: str) -> str:
        """The first free wish, else the first one with a number (_2, _3, ...)."""
        wishes = tuple(w for w in wishes if w)
        for w in wishes:
            if self.free(w):
                self.taken.add(w)
                return w
        base = wishes[0] if wishes and not wishes[0].startswith(RESERVED_PREFIXES) and wishes[0] not in RESERVED else f"x_{wishes[0] if wishes else 'x'}"
        i = 2
        while not self.free(f"{base}_{i}"):
            i += 1
        self.taken.add(f"{base}_{i}")
        return f"{base}_{i}"


def agg_name(a: Agg) -> str:
    """A base measure's name from its parts: sum_amount, count_orders, count_distinct_customer_id; a nested one,
    avg_sum_amount_per_customer_id."""
    if a.of is not None:
        inner = agg_name(a.of.aggs[0]) if a.of.formula == "__m0" else ident(a.of.alias or "formula", "formula")
        per = "_".join(p.grain or ident(p.expr, "key") for p in a.of.per)
        return ident(f"{ident(a.agg.replace('(', '_').replace('.', '_').replace(')', ''), 'agg')}_{inner}_per_{per}", "measure")
    what = ident(a.expr, "expr") if a.expr else ident(a.fact.split(".")[-1], "rows")
    agg = ident(a.agg.replace("(", "_").replace(".", "_").replace(")", ""), "agg")
    out = f"{agg}_{what}"
    if a.where:
        out += "_where_" + ident(a.where, "c")
    return ident(out, "measure")


def filter_name(c: Any) -> str:
    """A semi-join's modifier named from its filter: segment_not_b2b (none of the rows is b2b), no_customer_segments."""
    col, value = c.filter[0]
    if value.get("empty") is True:
        return ident(f"no_{col.table.split('~')[0].split('.')[-1]}", "condition")
    return ident(f"{col.name}_not_{'_'.join(str(v) for v in value.get('not', []))[:24]}", "condition")


OPS: dict[type[exp.Expr], str] = {exp.EQ: "", exp.NEQ: "not", exp.GT: "over", exp.GTE: "from", exp.LT: "under", exp.LTE: "to",
                                  exp.Like: "like", exp.In: "in", exp.Between: "between"}


def condition_name(tree: exp.Expr, columns: tuple[Col, ...]) -> str:
    """A modifier's name from its condition: status_not_refunded, country_de, refunded_on_not_empty, amount_from_10."""
    negated = isinstance(tree, exp.Not)
    inner = tree.this if negated else tree
    col = columns[0].name if columns else "condition"
    if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
        return ident(f"{col}_{'not_' if negated else ''}empty")
    word = OPS.get(type(inner))
    if word is None or len(columns) != 1:
        return ident("_".join(c.name for c in columns) or "condition", "condition")
    values = [literal(v)[1] for v in [inner.expression, *inner.expressions, inner.args.get("low"), inner.args.get("high")] if v is not None and literal(v)[0]]
    text = "_".join(str(v) for v in values)[:24]
    if isinstance(inner, exp.Like) and inner.args.get("negate"):
        negated = not negated
    return ident("_".join(p for p in (col, "not" if negated else "", word, text) if p), "condition")
