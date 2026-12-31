"""The rows of a fact without an entity, where intervals meet one of them in two parts (SEMANTICS section 12, Noise): a guest's ad is one draw in `ads@summer`
and in `ads`, so that their ratio cannot pass 1 in the next draw either. An entity is known by its key in every part; such a row by the key of the fact's
table (`tables: {ads: {key: ad}}`), named here `~ads:17`, a text no entity has as its key, beside the entities' keys as texts.

A text groups slower than a number, so the units are named so only in a statement where it can change an interval: two instances of one table, read apart,
whose rows may lack an entity by what the model (`not_null`) and the data profile (Fact.guests) say."""
from __future__ import annotations

from dataclasses import replace

from sqlglot import exp

from .. import sqltree as t
from ..model import Fact, Model
from ..resolve import Inst
from .core import _Core

GUEST = "__guest"            # of a part's rows: the name of a row without an entity, empty on an entity's


def may_lack_entity(f: Fact) -> bool:
    """Whether some of the fact's rows may have no entity."""
    return f.entity is not None and f.entity not in f.not_null and f.guests != 0


def row_key(model: Model, f: Fact) -> str | None:
    """The column that tells the rows of the fact apart: its table's key, unless its values repeat or it is the entity's column."""
    key = model.tables.get(f.table)
    return None if key is None or key == f.entity or f.table in model.repeats else key


class _Guests(_Core):
    def guests_apart(self, insts: list[Inst]) -> list[Fact]:
        """The facts whose rows without an entity several instances of a statement of intervals may read apart, one fact a table. None in an influence statement,
        whose units another statement meets by the entity's own key, nor in a sample, which such rows are not in."""
        q = self.q
        if q.intervals is None or q.influence or q.sample is not None or self.grouped:
            return []
        apart: dict[str, set[object]] = {}
        facts: dict[str, Fact] = {}
        for i in insts:
            x = self.m.measures[i.measure]
            if not x.base or i.per or not may_lack_entity(f := self.fact(i)):
                continue
            facts.setdefault(f.table, f)
            apart.setdefault(f.table, set()).add((replace(i, measure=""), x.fact, x.where))
        return [facts[table] for table, read in apart.items() if len(read) > 1]

    def guest_key(self, i: Inst) -> str | None:
        """The column an instance's rows without an entity are named by, None where they are not: of a measure of the fact's rows, not of their sums by day or by period, nor of
        the time a row holds."""
        if not self.guests or self.nest(i) or i in self.rolled or self.state(i) or self.running(i) or self.summed(i) or self.covers(i):
            return None
        f = self.fact(i)
        return row_key(self.m, f) if f.table in self.guests else None

    def guest_t(self, i: Inst) -> exp.Expr:
        """The name of a row of the fact's own rows without an entity."""
        key = self.guest_key(i)
        assert key is not None
        return t.case([(t.is_null(t.column("__entity")), t.concat(t.lit(f"~{self.fact(i).table}:"), t.cast(t.column(key), "VARCHAR")))])

    def named_guests(self, insts: list[Inst]) -> frozenset[str]:
        """The tables whose rows without an entity the statement names. None beside a trim or a cap, whose scores are joined by the entity's own key."""
        return frozenset() if any(i.trim for i in insts) else frozenset(f.table for f in self.guests_apart(insts) if row_key(self.m, f) is not None)

    def unnamed_guests(self, insts: list[Inst]) -> list[str]:
        """What NOISE says of the rows without an entity the profile found that two instances read as two units."""
        def why(f: Fact) -> str:
            if row_key(self.m, f) is not None:
                return "a statement with a trim or a cap knows its units by the entity's key alone"
            what = f"{f.table} has {'a key whose values repeat' if f.table in self.m.repeats else 'no `key`'} to know them by"
            return what if f.table in self.m.repeats else f"{what} (tables: {{{f.table}: {{key: ...}}}} names the column that tells its rows apart)"
        entity = self.m.entity.table if self.m.entity else "entity"
        return [f"{f.guests:,} rows of {f.name} have no {entity} (by the data profile), and {why(f)}: one that two instances read counts as two draws, so the interval of a part over its "
                "whole is wider than it should be, and that of their sum narrower" for f in self.guests_apart(insts) if f.guests and f.table not in self.guests]
