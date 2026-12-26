"""The rows behind a cell of a nested measure over a formula: the inner groups with the formula's value."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .resolve import Inst
from .statement_ctes import _key_type
from .statement_inner import _nest_part


@dataclass(frozen=True, slots=True)
class NestedRows:
    """The rows behind a cell of a nested measure counted by an inner statement: one row per inner group (its keys and
    the inner measure's value)."""
    fact: str
    columns: tuple[str, ...]
    targets: tuple[Inst, ...]
    names: tuple[str, ...]
    cells: dict[str, Any]
    limit: int | None
    groups: tuple[tuple[str, str, str], ...]        # (inner column, per key, output column)
    value_src: str                                  # the inner measure's column
    value_out: str                                  # its output column
    entity: str | None                              # output column of the entity, for a group per entity
    date: str                                       # output column of the group's date key, when one
    guards: bool                                    # whether the guards inside hold (`guards` of the request): they empty a group's value

    def rows(self, b: Any, groups: dict[Any, list[Inst]], trims: Any, ctes: list[exp.CTE]) -> exp.Expr:
        from .drill import _condition
        from .request import key_of
        i = self.targets[0]
        inner_ctes, js, notes, _ = _nest_part(b.m, replace(b.q, guards=self.guards), b.tables, b.d, b, i, "dn", "v0", detail=True)
        for note in notes:
            if note not in b.notes:
                b.notes.append(note)
        if not any(c.alias == "dn_n" for c in inner_ctes):
            cols = [t.alias(b.d.null_of_t(_group_type(b, per)), out) for _, per, out in self.groups]
            cols.append(t.alias(b.d.null_of_t("DOUBLE"), self.value_out))
            tree = t.select(cols, where=t.lit(False))
            return t.with_(tree, *inner_ctes)
        where = [_condition(b.m, key_of(b.m, b.q.by[j]), self.cells[b.q.by[j]], t.col(b.q.by[j], "s"), b.d) for j in js]
        where += [t.not_(t.is_null(t.col(per, "s"))) for _, per, _ in self.groups]
        shown = [t.alias(t.col(src, "s"), out) for src, _, out in self.groups]
        shown.append(t.alias(t.col(self.value_src, "s"), self.value_out))
        order = [] if self.limit is None else [t.ordered(t.col(src, "s")) for src, _, _ in self.groups] + [t.ordered(t.col(self.value_src, "s"))]
        tree = t.select(shown, t.table("dn_n", "s"), where=t.and_(*where) if where else None, order_by=order,
                        limit=self.limit + 1 if self.limit is not None else None)
        return t.with_(tree, *inner_ctes)


def _group_type(b: Any, per: str) -> str:
    from .request import inner_key
    if per == "__entity":
        return "VARCHAR"
    try:
        return _key_type(b.m, inner_key(b.m, per))
    except Exception:       # noqa: BLE001 — a group key of another kind has text values
        return "VARCHAR"
