"""A request with `sample`: the sampled rows, scaling back, intervals and few sampled entities (SEMANTICS section 12)."""
from __future__ import annotations

import math
import statistics

from maratus.model import Measure

from .nodes import unguarded
from .request_words import aggregate, sample_keys
from .vocabulary import Inst, scan_refs


class Sampling:
    # --- a sample of entities (SEMANTICS section 12)
    def sampled(self, i: Inst, rows: list) -> list:
        """The rows of the sampled entities: of the entity table's keys whose md5 (as text) begins below the fraction of
        the range of its first 8 hex digits (at 1, every key: a row without an entity is out still); a fact without an
        entity is read whole."""
        fact = self.m.facts[self.m.measures[i.measure].fact]
        if self.sample is None or not fact.entity:     # the whole of them: every row
            return rows
        keys = sample_keys(self.data, self.m, self.sample)
        return [(k, r, v) for k, r, v in rows if r["entity"] in keys]

    def base_kind(self, x: Measure) -> str:
        """whole (no entity), scaled (a sum, a count, a distinct count of the entity, a funnel's step per entity), none (a
        distinct count of anything else, a funnel's step per another key) or estimate (any other aggregate)."""
        fact = self.m.facts[x.fact]
        if not fact.entity:
            return "whole"
        if x.funnel and self.m.funnels[x.funnel[0]].per != "entity" and x.agg == "count":
            return "none"
        if x.agg in ("sum", "count"):
            return "scaled"
        if x.agg == "count_distinct":
            return "scaled" if (x.expr or "").replace('"', "").split(".")[-1].strip() == fact.entity else "none"
        if x.merge_overlaps is not None:      # the time of one key: whole for an entity's, shared between the entities of any other
            dim = self.m.dimensions.get(x.merge_overlaps)
            own = x.merge_overlaps == "entity" or (dim.table, dim.expr) in ((fact.table, fact.entity), (self.m.entity.table, self.m.entity.key))
            return "none" if not own else "scaled" if x.agg == "covered time" else "estimate"
        return "estimate"

    def bases(self, text: str) -> list[Measure]:
        out = []
        for _, _, name, _ in scan_refs(text, self.m.measures):
            x = self.m.measures[name]
            out += [x] if x.agg is not None and x.of is None else self.bases(x.of) if x.of else self.bases(x.expr)
        return out

    @staticmethod
    def nested_kind(agg: str, per_entity: bool, of: str) -> str:
        if of == "whole":
            return "whole"
        if per_entity:            # each sampled entity's value is whole
            return "scaled" if agg in ("sum", "count") else "none" if agg == "count_distinct" else "estimate"
        if agg in ("count", "count_distinct") or of == "none":
            return "none"
        return of                 # per a dimension: each value's value of a scaled measure is scaled

    def kind(self, node) -> str:
        """How a node of one instance or one nested measure is read from the sample."""
        if node[0] == "inst":
            i, x = node[1], self.m.measures[node[1].measure]
            return self.nested_kind(i.per[1], i.per[2] == "entity", self.base_kind(x)) if i.per else self.base_kind(x)
        name, agg, per = node[1]
        x = self.m.measures[name]
        per_entity = "entity" in per.split(", ")
        refs = scan_refs(x.of, self.m.measures)
        if len(refs) == 1 and refs[0][:2] == (0, len(x.of)) and self.m.measures[refs[0][2]].agg is not None and self.m.measures[refs[0][2]].of is None:
            return self.nested_kind(agg, per_entity, self.base_kind(self.m.measures[refs[0][2]]))
        kinds = {self.base_kind(b) for b in self.bases(x.of)}
        if kinds <= {"whole"}:
            return "whole"
        if per_entity:
            return self.nested_kind(agg, True, "scaled")
        # per a dimension: each group's value is the formula over the estimates (the inner answer scaled), taken as it is
        return "none" if "none" in kinds or agg in ("count", "count_distinct") else "estimate"

    def scaled_inside(self, node) -> bool:
        """A nested measure over a formula per a dimension in a sampled answer: its inner answer is scaled as an answer."""
        if not (self.scaling or self.scaled_around) or self.sample is None or node[0] != "nest":
            return False
        name, _, per = node[1]
        refs = scan_refs(self.m.measures[name].of, self.m.measures)
        x = self.m.measures[refs[0][2]] if len(refs) == 1 and refs[0][:2] == (0, len(self.m.measures[name].of)) else None
        return "entity" not in per.split(", ") and not (x is not None and x.agg is not None and x.of is None)

    def scaled(self, node, out: list) -> list:
        """The values of a node as the answer shows them: a scaled one over 1 / the fraction, one the sample cannot
        estimate empty; only in the answer's own evaluator (an inner answer's values are the sample's)."""
        if not self.scaling or self.sample is None:
            return out
        kind = self.kind(node)
        if kind == "none":
            return [None] * len(out)
        if kind == "scaled":
            return [None if v is None else float(v) * (1 / self.sample) for v in out]
        return out

    def interval(self, node, est: list, keys: list[tuple]) -> tuple[list, list]:
        """The 95 % interval of a requested measure in a sampled answer: of one scaled base measure read from its rows,
        the estimate -/+ 1.96 standard errors, its variance (1 - f) / f^2 times the sum over the sampled entities of each
        one's total in the row squared; of a measure read whole, its value; empty for any other."""
        while node[0] == "guard":           # a guarded instance: its interval where it is shown (est is empty elsewhere)
            node = node[2]
        if node[0] == "inst" and self.kind(node) == "whole":
            return est, est
        if (totals := self.cell_totals(node)) is None:
            return [None] * len(keys), [None] * len(keys)
        squares = {k: sum(t ** 2 for t in ts) for k, ts in totals.items()}
        f = self.sample
        z = statistics.NormalDist().inv_cdf(0.975)
        sd = [math.sqrt(squares.get(self.project(node[1], k), 0.0) * ((1 - f) / f ** 2)) for k in keys]
        return [None if e is None else e - z * s for e, s in zip(est, sd)], [None if e is None else e + z * s for e, s in zip(est, sd)]

    def judged_totals(self, nodes: list, keys: list[tuple]) -> list | None:
        """For is_few_sampled: per key, per measure with a sampled interval (of `nodes`, the shown ones), the sampled
        entities' totals other than 0 in its cell; None without such a measure."""
        judged = [(u[1], t) for n in nodes if (t := self.cell_totals(u := unguarded(n))) is not None]
        if not judged:
            return None
        return [[[x for x in t.get(self.project(i, k), []) if x != 0] for i, t in judged] for k in keys]

    def few_sampled(self, cells: list) -> list:
        """The column is_few_sampled over every row of the answer (`cells`: judged_totals of each row): true where a
        measure's cell has fewer than 30 sampled entities with a total other than 0, or fewer than 25 g1^2 of them, g1
        the skewness of the totals pooled over the answer's rows (each cell's moments about its own mean, summed; none
        when their spread is below 1e-9 of their squares); false where each has enough, and at a fraction that reads
        every entity; empty without a measure with the sample's interval."""
        if round(self.sample * 16 ** 8) >= 16 ** 8:
            return [False] * len(cells)
        count = len(cells[0]) if cells else 0
        pooled = []
        for m in range(count):
            p2 = p3 = big = squares = 0.0
            for row in cells:
                xs = row[m]
                if xs:
                    mean = sum(xs) / len(xs)
                    p2 += sum((x - mean) ** 2 for x in xs)
                    p3 += sum((x - mean) ** 3 for x in xs)
                    big += len(xs)
                    squares += sum(x * x for x in xs)
            pooled.append((p2, p3, big, squares))

        def enough(n: int, p2: float, p3: float, big: float, squares: float) -> bool:
            return n >= 30 and (p2 * 1e9 <= squares or n * p2 ** 3 >= 25 * big * p3 ** 2)
        return [not all(enough(len(row[m]), *pooled[m]) for m in range(count)) for row in cells]

    def cell_totals(self, node) -> dict[tuple, list[float]] | None:
        """For a requested measure with a sampled interval (one scaled base measure read from its rows): per key of its
        rows, the sampled entities' own totals there; None for any other measure."""
        if node[0] != "inst":
            return None
        i, x = node[1], self.m.measures[node[1].measure]
        if (self.kind(node) != "scaled" or i.per or i.window or x.funnel or x.on not in (None, "started", "ended") or self.moved_anchor(i.anchor) is not None
                or self.is_empty(i)):        # empty in every row (no link to a key it is broken down by): no interval either
            return None
        rows, agg = self.trimmed(i)
        if self.merging is not None and not self.beside_merge(node):        # the row of the merged small groups: each entity's total over them
            rows = self.merged_rows(i, rows) if self.makes_rows(i) else []       # empty there (by some of the keys, under @ignore), as `values` has it: no entity
        per: dict[tuple, dict] = {}
        for k, r, v in rows:
            per.setdefault(k, {}).setdefault(r["entity"], []).append(v)
        return {k: [float(t) for vs in by_e.values() if (t := aggregate(agg, vs, empty=None)) is not None] for k, by_e in per.items()}
