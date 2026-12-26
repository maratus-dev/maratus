"""The groups by quantiles of a dimension from a measure (`bins: {quantiles: 4}`, docs/design/quantile-groups.md): the value of each entity
ranked among every entity's, before it is joined to the rows of a fact."""
from __future__ import annotations

from collections.abc import Collection

from sqlglot import exp

from .. import sqltree as t
from ..formula import AS_OF, fill
from ..model import Hop, QuantileBins
from ..notes import Note
from ..resolve import Inst
from ..sqltree import duckdb_text
from .core import _Core
from .samples import _bases


def _c(n: str, table: str) -> exp.Column:
    """An engine's own column, unquoted."""
    return t.col(n, table, quoted=False)


class _QuantileGroups(_Core):
    """The number of the group of each entity (of each value of `per`), from 1, the lowest."""

    def entity_lookup_t(self, name: str) -> exp.Expr:
        """(__k, __v): the value per entity of a dimension from a measure, or a first or last value, as a fact's rows are joined to it."""
        from .lookups import _simple  # lookups.py reads this module's class through the builder
        dim = self.m.dimensions[name]
        if dim.take:
            return self.taken_t(name)
        each = self.per_entity_t(name) if _simple(self.m, str(dim.measure)) else self.per_entity_any_t(name)
        return self.of_peers_t(name, each) if dim.peers else self.grouped_t(name, each) if dim.ranked else each

    def grouped_t(self, name: str, each: exp.Expr) -> exp.Select:
        """(__k, __v): the number of the group each value of `each` (__k, __v) is in. A value is above the q-quantile of n values when more
        than q (n - 1) of them are smaller (PERCENT_RANK > q, the interpolated quantile's rule), so equal values are in one group. Counted in
        whole numbers: no threshold is computed, so no last bit of one moves an entity. Without a value (no rows, not old enough, left out by
        the measure or by `among`) there is no row here: no group."""
        bins = self.m.dimensions[name].bins
        assert isinstance(bins, QuantileBins)
        value = t.not_(t.is_null(_c("__v", "v")))
        where = t.and_(value, t.in_query(_c("__k", "v"), self._among_t(name, bins))) if bins.among else value
        rank = t.window(t.func("rank"), order=[t.ordered(_c("__v", "v"))])
        ranked = t.select([t.alias(_c("__k", "v"), "__k", quoted=False),
                           t.alias(t.minus(t.cast(rank, "BIGINT"), t.lit(1)), "__r", quoted=False),
                           t.alias(t.minus(t.cast(t.window(t.agg("count")), "BIGINT"), t.lit(1)), "__n", quoted=False)], t.subquery(each, "v"), where=where)
        above = [(t.compare(t.times(_c("__r", "r"), t.lit(q.denominator)), ">", t.times(_c("__n", "r"), t.lit(q.numerator))), t.lit(n))
                 for n, q in reversed(list(enumerate(bins.cuts, 2)))]
        return t.select([t.alias(_c("__k", "r"), "__k", quoted=False), t.alias(t.case(above, t.lit(1)), "__v", quoted=False)], t.subquery(ranked, "r"))

    def _among_t(self, name: str, bins: QuantileBins) -> exp.Select:
        """SELECT of the keys of the entities ranked: those whose own values pass the conditions of `among`."""
        ent = self.m.entity
        assert ent is not None
        values, joins = self.own_values_t(str(self.m.dimensions[name].measure), [d for d, _ in bins.among])
        return t.select([t.alias(_c(ent.key, ent.table), "__k", quoted=False)], self.rel_t(ent.table, ent.table), joins=joins,
                        where=t.and_(*(allowed.sql_t(t.paren(values[d]), self.d) for d, allowed in bins.among)))

    def own_values_t(self, measure: str, names: Collection[str]) -> tuple[dict[str, str], list[exp.Join]]:
        """Each dimension of an entity as SQL on the row of its table (by its name), and the joins they need there. `measure`: one whose fact shows the
        way through the entity's table."""
        ent = self.m.entity
        assert ent is not None
        fact = self.m.facts[str(_bases(self.m, measure)[0].fact)]
        hops: list[Hop] = []
        lookups: dict[str, exp.Join] = {}

        def value(d: str) -> str:
            x = self.m.dimensions[d]
            if x.over:
                return fill(x.expr, lambda y: duckdb_text(self.d.date_t(self.as_of)) if y == AS_OF else f"({value(y)})")
            if not x.measure and not x.take:
                hops.extend(h for h in self.entity_way(fact, d) or () if h not in hops)
                return x.sql_at(ent.table)
            if d not in lookups:
                lookups[d] = t.join(self.lookup_t(self.entity_lookup_t(d), f"__m_{d}"), t.compare(_c("__k", f"__m_{d}"), "=", _c(ent.key, ent.table)), "LEFT")
            return x.sql
        found = {d: value(d) for d in names}
        return found, [*self.joined_t(hops), *lookups.values()]

    def ranked_note(self, i: Inst) -> None:
        """The note QUANTILE_GROUPS of an instance that reads such a dimension: which entities are ranked, that ties stay together."""
        for name in self.dims(i):
            dim = self.m.dimensions[name]
            if not isinstance(dim.bins, QuantileBins):
                continue
            who = f"value of {dim.per}" if dim.per else "entity"
            some = f" with {' and '.join(a.text(d) for d, a in dim.bins.among)}" if dim.bins.among else ""
            note = Note("QUANTILE_GROUPS", f"{name}: {dim.bins.groups} groups by {dim.measure}, 1 the lowest, ranked over every {who}{some} that has rows of it, not over those "
                                           "the request's filters keep; equal values are in one group, so a group may be larger than the others, or have nobody"
                                           + ("; an interval takes the groups as they are, the noise of their edges is not in it" if self.q.intervals or self.q.sample else ""))
            if note not in self.notes:
                self.notes.append(note)
