"""The rows behind a cell of a funnel's step: the keys that reached the step and their first event of each step."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .errors import Conflict
from .resolve import Inst


def _c(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted)."""
    return t.col(name, table, quoted=False)


@dataclass(frozen=True, slots=True)
class FunnelRows:
    """The rows behind a cell of a funnel's step."""
    fact: str
    columns: tuple[str, ...]
    targets: tuple[Inst, ...]
    names: tuple[str, ...]
    keep: tuple[bool, bool]
    cells: dict[str, Any]
    where: tuple[tuple[int, exp.Expr], ...]
    limit: int | None
    steps: tuple[str, ...]
    key_name: str | None

    def rows(self, b: Any, groups: dict[Any, list[Inst]], trims: Any, ctes: list[exp.CTE]) -> exp.Expr:
        i = self.targets[0]
        fn = b.funnel_of(i)
        if fn is None:
            raise Conflict(f"rows: {i.measure} is not a funnel's step")
        found = [(s, ms) for s, ms in groups.items() if any(t in ms for t in self.targets)]
        if not found:
            fact, miss = b.missing(i)
            if miss:
                raise Conflict(f"rows: {i.measure} has no rows behind the cell: its fact {fact} has no link to {', '.join(miss)} "
                               f"(the answer is empty there, with a note)")
            raise Conflict(f"rows: {i.measure} has no rows behind the cell")
        keys = b.keys_t(i)
        js = [j for j, _ in keys]
        table = b.m.facts[self.fact].table
        cte, src = b.funnel_rows_t("dr", [i], {i: "0"}, keys, b.conds_t(i), b.source_t(i, table), detail=True, detail_columns=self.columns)
        ctes.append(cte)
        where = [c for j, c in self.where if j in js]
        where.append(t.compare(t.col("v0", "r"), "=", t.lit(1)))
        shown: list[exp.Expr] = [
            *([_c("__entity", "r")] if self.keep[0] else []),
            _c("__fdate", "r"),
            *([_c("__fanch", "r")] if self.keep[1] else []),
            *([_c("__key", "r")] if self.key_name else []),
            *(t.col(f"__fdc{n}", "r", quoted=False) for n in range(len(self.columns))),
            *(t.col(f"__ft{k}", "r", quoted=False) for k in range(1, len(self.steps) + 1)),
            t.col("v0", "r"),
        ]
        out = [t.alias(c, n) for c, n in zip(shown, self.names)]
        order = [] if self.limit is None else [
            t.ordered(_c("__fdate", "r")), t.ordered(_c("__entity", "r")), *(t.ordered(t.col(f"__ft{k}", "r", quoted=False)) for k in range(1, len(self.steps) + 1)),
            t.ordered(t.col("v0", "r")),
        ]
        tree = t.select(out, src, where=t.and_(*where), order_by=order, limit=self.limit + 1 if self.limit is not None else None)
        return t.with_(tree, *b.mark_ctes_t(), *b.lookup_ctes_t(), *ctes)
