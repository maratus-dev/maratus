"""The groups of a dimension from a measure by its quantiles (SEMANTICS section 1, `bins: {quantiles}`), written from its text: a value's
group is 1 and one more for each quantile q with more than q (n - 1) of the n values ranked smaller than it."""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from maratus.model import QuantileBins

from .nodes import binned, steady
from .request_words import aggregate, passes


class QuantileGroups:
    def in_bins(self, d: str, values: dict) -> dict:
        """The values of a dimension from a measure (of an entity, of a value of `per`), rounded and put into their bins."""
        x = self.m.dimensions[d]
        values = {k: steady(self.m, str(x.measure), v) for k, v in values.items()}
        if x.peers:
            return self.of_peers(d, values)
        if not isinstance(x.bins, QuantileBins):
            return {k: binned(x.bins, v) for k, v in values.items()}
        have = self.with_rows(d) & self.ranked_among(d, x.bins)
        ranked = [v for k, v in values.items() if k in have and v is not None]
        q = x.bins.quantiles
        cuts = [Fraction(k, q) for k in range(1, q)] if isinstance(q, int) else [Fraction(str(c)) for c in q]

        def group(v: Any) -> int:
            smaller = sum(1 for u in ranked if u < v)
            return 1 + sum(1 for c in cuts if smaller > c * (len(ranked) - 1))
        known: dict = {v: group(v) for v in set(ranked)}
        return {k: known[v] if k in have and v is not None else None for k, v in values.items()}

    def in_bins_none(self, d: str, v: Any) -> Any:
        """What a row reads whose key has no value above: an entity its table does not hold, no entity, a session without rows."""
        x = self.m.dimensions[d]
        return None if isinstance(x.bins, QuantileBins) else binned(x.bins, v)

    def ranked_among(self, d: str, bins: QuantileBins) -> set:
        """The entities (values of `per`) ranked: every one, or those whose own values pass the conditions of `among`."""
        x = self.m.dimensions[d]
        values = self.once("per_values", d, self.per_values) if x.per else self.once("entity_values", d, self.entity_values)
        return self.let_in(bins.among, values)

    def let_in(self, among: tuple, entities: Any) -> set:
        """The entities whose own values pass every condition of `among`."""
        out = set(entities)
        for d, allowed in among:
            spec, own = allowed.spec(), self.own(d)
            out = {e for e in out if passes({"in": spec} if isinstance(spec, list) else spec, own.get(e))}
        return out

    def own(self, name: str) -> dict:
        """Entity -> its value of a dimension that has one for an entity, whatever its rows."""
        y = self.m.dimensions[name]
        if y.over:
            rows = [{"dims": {d: self.own(d).get(e) for d in y.over}, "e": e} for e in self.data.by_key(self.m.entity.table)]
            self.over(rows, [name])
            return {r["e"]: r["dims"][name] for r in rows}
        if y.measure:
            return self.in_bins(name, self.once("entity_values", name, self.entity_values))
        if y.take:
            return self.taken(name)
        fact = next(f for f in self.m.facts.values() if f.entity and self.m.reachable(f, y))
        return {e: dims[name] for e, dims in self.entity_values_of(fact, [name])}

    def of_peers(self, d: str, values: dict) -> dict:
        """Entity -> the measure's values of its peers put together (SEMANTICS section 1): of the other entities that pass `among`, have its values of `same`
        and a number, those at most `within` away, none farther than the `nearest`-th; the values of those with rows."""
        x = self.m.dimensions[d]
        p = x.peers
        number = {e: round(float(v), 6) for e, v in self.own(p.alike_in).items() if v is not None}
        kinds = [self.own(s) for s in p.same]
        kind = {e: tuple(k.get(e) for k in kinds) for e in number}
        have = self.with_rows(d)
        may = self.let_in(p.among, [e for e in number if None not in kind[e]])
        alike: dict = {}
        for e in sorted(may, key=str):
            alike.setdefault(kind[e], []).append(e)
        out: dict = {}
        for e, at in number.items():
            if None in kind[e]:
                continue
            away = {o: round(abs(number[o] - at), 6) for o in alike.get(kind[e], ()) if o != e}
            if p.within is not None:
                near = {o: w for o, w in away.items() if w <= p.within}
            else:
                near = away
            if p.nearest is not None:
                last = sorted(away.values())[: p.nearest][-1:]        # the distance of the last of the nearest: every one no farther is a peer
                near = {o: w for o, w in near.items() if w <= last[0]}
            if near:
                v = aggregate(p.agg, [values.get(o) if o in have else None for o in near])
                out[e] = None if v is None and p.agg != "count" else v if p.agg in ("count", "min", "max") else round(v, 6)
        return out
