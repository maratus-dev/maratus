"""The trim and the cap of an instance: rankings, scores, thresholds and the aggregate after them (SEMANTICS section 6)."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from .nodes import merged
from .request_words import aggregate
from .resolver import Resolver
from .trim_rules import cap_factors, outlier_set, trim_key
from .vocabulary import GRAINS, Ctx, Inst, scan_refs


class Trims:
    def rank_whole(self, trim: str) -> frozenset:
        """The keys of `by` a trim does not rank within: the steps of life, the groups of a nested measure, and in a
        feature table by the entity's key that key (in the totals row of the rows shown every key: ranked over every row), for a trim of entities (not one per a dimension below them)."""
        own = self.m.modifiers[trim].per is None
        return frozenset(d for d in self.by if self.only is not None or d in self.steps or d in self.per_keys or (own and d == self.entity_rows))

    def left_out(self, i: Inst) -> set:
        """In an inner answer by entity: the entities a base measure leaves out, empty for them (a trim, not a cap; a
        condition on the entity's own dimensions)."""
        k = ("left_out", i)
        if k in self.memo:
            return self.memo[k]
        out: set = set()
        if (i.trim and self.m.modifiers[i.trim[0]].kind != "cap" and self.m.modifiers[i.trim[0]].per is None and not self.is_empty(i)
                and not i.window):                     # in a window: ranked in each row's window (window_outliers)
            out |= {e for _, e in self.outliers(i)}
        kept = self.entity_kept(i)
        if kept is not None:
            out |= {e for e in self.data.by_key(self.m.entity.table) if e not in kept}
        self.memo[k] = out
        return out

    def window_outliers(self, i: Inst, k: tuple) -> set:
        """In an answer by entity: the outliers of a trim in a window over dates, ranked among every entity's rows in the
        window of the row k (as windowed() ranks them), empty for them as left_out() leaves the others."""
        if not (i.trim and i.window) or self.m.modifiers[i.trim[0]].kind == "cap" or self.m.modifiers[i.trim[0]].per is not None:
            return set()
        return outlier_set(self.m.modifiers[i.trim[0]], *self.window_scores(i, k))

    def ranking(self, i: Inst) -> list[Inst]:
        """The ranking instance of an instance's trim, broken down as the instance without what a trim does not rank within
        (rank_whole), then that of the other side of a comparison, whose scores its threshold is read over too."""
        name, rank = i.trim
        sides = [replace(rank, pool=None), *([rank.pool] if rank.pool else [])]
        # with a window the ranking has it too, ending where the measure's does: at the group's period, under a `per` with a calendar grain
        ends = {self.by[j] for j in self.window_ends(rank)} if rank.window else set()
        return [replace(s, whole=merged(s.whole, self.rank_whole(name) - ends)) for s in sides]

    def window_ends(self, i: Inst) -> list[int]:
        """The positions of the calendar keys an instance's windows end in: those it keeps, among the groups of a nested measure with a window
        on the answer's rows (frame) the keys of those rows only."""
        return [j for j in self.kept(i) if self.by[j] in GRAINS and (self.frame is None or j in self.frame[1])]

    def window_scores(self, i: Inst, k: tuple) -> list[dict[Any, Any]]:
        """Per side of ranking(): entity -> its score over the ranking measure's rows in the window of the row k."""
        mod, out = self.m.modifiers[i.trim[0]], []
        for rank in self.ranking(i):
            scores: dict[Any, Any] = {}
            for r, v in self.in_window(rank, k) or []:
                if (e := trim_key(mod, r)) is not None:        # the entity, or the row's value of the trim's `per`
                    scores[e] = scores.get(e) if v is None else (scores.get(e) or 0) + v
            at = tuple(k[j] for j in self.kept(rank))
            shown = self.guard_shows(i.trim[0], rank, [(at, e) for e in scores])
            out.append({e: s for e, s in scores.items() if (at, e) in shown})
        return out

    def caps(self, i: Inst) -> dict[tuple[tuple, Any], float]:
        """(group, entity) -> threshold / the entity's score, for the entities above the threshold of their group."""
        mod, (own, *other) = self.m.modifiers[i.trim[0]], [self.scores(i.trim[0], rank) for rank in self.ranking(i)]
        return {(key, e): f for key, group in own.items() for e, f in cap_factors(mod, group, *(o.get(key, {}) for o in other)).items()}

    def outliers(self, i: Inst) -> set[tuple[tuple, Any]]:
        """(group, entity) the instance's trim leaves out."""
        mod, (own, *other) = self.m.modifiers[i.trim[0]], [self.scores(i.trim[0], rank) for rank in self.ranking(i)]
        return {(key, e) for key, group in own.items() for e in outlier_set(mod, group, *(o.get(key, {}) for o in other))}

    def scores(self, mod_name: str, rank: Inst) -> dict[tuple, dict[Any, Any]]:
        """Group -> entity -> its score there, None when all its values are empty."""
        mod = self.m.modifiers[mod_name]
        scores: dict[tuple, dict[Any, Any]] = {}
        for key, r, v in self.rows(rank):
            if (e := trim_key(mod, r)) is None:     # a row without an entity (a value of `per`) is not scored
                continue
            group = scores.setdefault(key, {})
            if v is not None:
                group[e] = (group.get(e) or 0) + v      # the non-empty values; all empty: no score
            else:
                group.setdefault(e, None)
        shown = self.guard_shows(mod_name, rank, [(key, e) for key, group in scores.items() for e in group])
        return {key: {e: s for e, s in group.items() if (key, e) in shown} for key, group in scores.items()}

    def guard_shows(self, mod_name: str, rank: Inst, units: list[tuple[tuple, Any]]) -> set[tuple[tuple, Any]]:
        """Those of the (group, unit) whose score the guard of the ranking measure shows: its condition asked per unit in the group, in the ranking's
        context, as in a row of the answer broken down by the unit too (SEMANTICS section 6). The others have no score."""
        guard = self.m.measures[rank.measure].guard
        if guard is None or not self.guards or not units:
            return set(units)
        unit = self.m.modifiers[mod_name].per or "entity"
        ctx = Ctx(rank.filters, rank.life, None, rank.shift, None, False, rank.ignore, rank.window, None, rank.cut, rank.anchor, rank.parallel, rank.version)
        held = Resolver(self.m, self.period, self.as_of, self.guards)
        cond = ("formula", guard, [(s, e, held.node(n, ms, ctx, (), True)) for s, e, n, ms in scan_refs(guard, self.m.measures)])
        kept = self.kept(rank)
        sub, (name,) = self.inner_answer(("nest", (rank.measure, "sum", unit), ctx, cond), kept, None)
        inside = name in [self.by[j] for j in kept]                 # a trim per a dimension of `by`: the unit is the row's own
        keys = [key if inside else (*key, e) for key, e in units]
        return {u for u, ok in zip(units, sub.evaluate(cond, keys)) if ok is True}

    def values(self, i: Inst) -> tuple[bool, dict[tuple, Any]]:
        if i in self.memo:
            return self.memo[i]
        if self.is_empty(i) or (self.merging is not None and (len(self.kept(i)) != len(self.by) or not self.makes_rows(i)
                                                               or self.anchored(("inst", i)) is not None)):
            self.memo[i] = (True, {})    # (in the row of the merged small groups: a measure by fewer keys, of another anchor)
            return self.memo[i]
        if (under := self.anchored(("inst", i))) is not None:      # the rows of its inner answer, under its own anchor
            sub, node, _ = under
            ks = sorted(sub.keys_of([node]), key=lambda k: tuple((v is None, v) for v in k))
            self.memo[i] = (False, dict(zip(ks, sub.evaluate(node, ks))))
            return self.memo[i]
        if i.window and self.frame is not None:     # among the groups of a nested measure: the rows of each answer row's window
            keys = self.window_groups(i)
            self.memo[i] = (False, {k: v for k, (v, has) in zip(keys, self.windowed(i, keys, True)) if has})
            return self.memo[i]
        if self.m.measures[i.measure].funnel:
            self.memo[i] = (False, self.funnel(i, self.rows(i)))
            return self.memo[i]
        rows, agg = self.trimmed(i)
        if self.merging is not None:       # the rows of the small groups, in the row of their other keys (each trimmed in its own row first)
            rows = self.merged_rows(i, rows)
        if i.per:                          # nested: the measure per entity or per value, then the nested agg over those values
            _, outer, per = i.per
            inner: dict[tuple, dict[Any, list]] = {}
            for k, r, v in rows:
                p = r["entity"] if per == "entity" else r["dims"].get(per)
                if p is not None:          # a row in no group
                    inner.setdefault(k, {}).setdefault(p, []).append(v)
            out = {k: aggregate(outer, [aggregate(agg, vs, empty=None) for vs in by_p.values()]) for k, by_p in inner.items()}
            self.memo[i] = (False, out)
            return self.memo[i]
        groups: dict[tuple, list] = {}
        for k, _, v in rows:
            groups.setdefault(k, []).append(v)
        out = {k: aggregate(agg, vs) for k, vs in groups.items()}
        if agg != self.m.measures[i.measure].agg:      # a capped count: a count is never empty
            out = {k: 0 if v is None else v for k, v in out.items()}
        self.memo[i] = (False, out)
        return self.memo[i]

    def trimmed(self, i: Inst) -> tuple[list[tuple[tuple, dict, Any]], str]:
        """(rows, aggregate) of an instance once its trim leaves its outliers out (a cap: scales them, summed)."""
        rows = self.rows(i)
        agg = self.m.measures[i.measure].agg
        if i.trim:                         # ranked without the steps of life: a whale is out of every step of its life
            mine, theirs = self.kept(i), self.kept(self.ranking(i)[0])
            proj = lambda k: tuple(k[mine.index(j)] for j in theirs)
            mod = self.m.modifiers[i.trim[0]]
            if mod.kind == "cap":    # every entity stays; one above the threshold is scaled down to it
                f = self.caps(i)
                rows = [(k, r, None if v is None else v * f.get((proj(k), trim_key(mod, r)), 1)) for k, r, v in rows]
                agg = "sum"                # a capped count is the sum of the factors
            else:                      # a row no trim ranks (no entity, no value of `per`) is kept, unless `unranked: drop`
                drop = self.outliers(i)
                rows = [(k, r, v) for k, r, v in rows
                        if (mod.unranked == "keep" and trim_key(mod, r) is None) or (trim_key(mod, r) is not None and (proj(k), trim_key(mod, r)) not in drop)]
        return rows, agg
