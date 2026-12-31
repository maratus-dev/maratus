"""The noise of a distinct count of other values than the entity (the campaigns, the products of a cell; docs/design/noise.md,
step 27).

A value is there while one of the units that hold it is, so a unit takes away with it the values it is alone with, and no other: its
component is their number x_u, and V = sum over the units of x_u^2, as for a count of the groups (step 19). The replicates of
a bootstrap only lose values, so their own counts lie below the answer's: they are its value plus sum_u (w_ur - 1) x_u."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core
from .guests import GUEST
from .noise_kinds import other_values
from .sql import Source


def _c(n: str, table: str = "r") -> exp.Column:
    return t.col(n, table, quoted=False)


class _Distinct(_Core):
    """The rows a distinct count of other values is read from, for its units."""

    def alone_t(self, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str], guests: bool = False) -> Source:
        """A part's rows for noise_reading_t (`src`: the keys `own`, __entity, v<alias> of each member), where a distinct count of other
        values keeps the value of a row whose unit is the only one that holds it in the cell, empty in the others: the distinct
        ones of an entity are its component. The value is alone when the rows that hold it are all of the row's entity (or
        are the one row without an entity). `h<alias>`, where units are counted (noise_small.py): 1 for a row with a value."""
        mine = [i for i in members if other_values(self.m, i)]
        if not mine or self.q.sample is not None:
            return src
        cols: list[Piece] = [*(t.alias(_c(k), k, quoted=False) for k in own), t.alias(_c("__entity"), "__entity", quoted=False), *([t.alias(_c(GUEST), GUEST, quoted=False)] if guests else [])]
        for i in members:
            name = f"v{insts[i]}"
            if i not in mine:
                cols.append(t.alias(t.col(name, "r"), name))
                continue
            self.kinds[i] = "total"
            self.centred.add(f"c_{insts[i]}")

            def held(*by: exp.Expr, name: str = name) -> exp.Expr:
                """How many rows of the cell hold the row's value (among those alike in `by`)."""
                return t.window(t.agg("count", t.col(name, "r")), partition=[*(_c(k) for k in own), t.col(name, "r"), *by])
            ours = t.case([(t.is_null(_c("__entity")), t.lit(1))], held(_c("__entity")))
            cols.append(t.alias(t.case([(t.compare(held(), "=", ours), t.col(name, "r"))]), name))
            if self.alone_counted:
                cols.append(t.alias(t.case([(t.is_null(t.col(name, "r")), t.lit(0))], t.lit(1)), f"h{insts[i]}"))
        return Source(t.subquery(src.select(cols), "r"))
