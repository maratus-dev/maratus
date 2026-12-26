"""New, returning, resurrecting and dormant entities (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from maratus.model import Fact

from .calendars import as_date, instant, moved, trunc
from .moments import own_columns
from .vocabulary import GRAINS, LIFECYCLE, PARTS, Inst, Refused


class Lifecycle:
    def stage_of(self, i: Inst, grain: str, row: dict) -> str | None:
        """New or returning on the day read; read on several days, each day's own (read())."""
        day = row.get("stage_day", row["date"])
        coh = self.cohort_date(i, {**row, "date": day}, stage=True)
        return None if coh is None else "new" if trunc(grain, day) == trunc(grain, coh) else "returning"

    def lifecycle_of(self, i: Inst, grain: str, row: dict) -> str | None:
        """New, returning or resurrecting, of the row's own date and anchor: a shifted row keeps it. Dormant for the row
        of a dormant entity (a spine row of the fact's rows, dormant_rows)."""
        if row.get("dormant") == grain:
            return "dormant"
        day, coh = row.get("date0", row["date"]), row.get("anchor0", row["anchor"])
        if self.cohort_date(i, row) is None or coh is None or day < coh:
            return None
        if trunc(grain, day) == trunc(grain, coh):
            return "new"
        before = (row["entity"], moved(trunc(grain, day), -1, grain))
        return "returning" if before in self.active(self.m.measures[i.measure].fact, grain) else "resurrecting"

    def active(self, fact: str, grain: str) -> set[tuple]:
        """(entity, period) for every row of the fact's table dated up to as_of: who was active when, whatever the
        request's conditions (the lifecycle's returning)."""
        k = ("active", fact, grain, self.as_of)
        if k not in self.data.cache:
            self.data.cache[k] = {(r["entity"], trunc(grain, r["date"])) for r in self.data.facts(fact)
                                  if r["entity"] is not None and r["date"] is not None and r["date"] <= self.as_of}
        return self.data.cache[k]

    def dormant_asked(self, g: str) -> bool:
        """Whether a filter on lifecycle_<g> lets `dormant` through: the periods whose dormant rows the request asks."""
        spec = self.filters.get(f"lifecycle_{g}")
        if spec is None:
            return False
        if "in" in spec and "dormant" not in (spec["in"] if isinstance(spec["in"], list) else [spec["in"]]):
            return False
        if "not" in spec and "dormant" in (spec["not"] if isinstance(spec["not"], list) else [spec["not"]]):
            return False
        return spec.get("empty") is not True or "in" in spec or "not" in spec

    def dormant_by(self, g: str) -> bool:
        """Whether the answer's rows can have dormant rows of grain g: `by` has the date key of g and its lifecycle key."""
        return g in self.by and f"lifecycle_{g}" in self.by

    def dormant_check(self) -> None:
        """Refuses as the engine does: a filter that lets `dormant` through needs the date key of its grain and the
        lifecycle key in `by` (and no other period, lifecycle, life, axis or part key) in the rows of the answer; a total
        or subtotal row and an inner statement (which do not refuse) form no dormant rows."""
        if self.total or self.level or self.inside or self.frame is not None:
            return
        for g in GRAINS:
            if not self.dormant_asked(g):
                continue
            if not self.dormant_by(g):
                raise Refused(f"dormant: the filter on lifecycle_{g} needs {g} and lifecycle_{g} in by")
            other = [d for d in self.by if (d.startswith("cohort_") and d[7:] in GRAINS) or (d in GRAINS and d != g)
                     or (d in LIFECYCLE and d != f"lifecycle_{g}")]
            if other:
                raise Refused(f"dormant: lifecycle_{g} goes with the key {g} alone, not {', '.join(other)}")
            let_go = [d for j, d in enumerate(self.by) if d in self.steps or d in self.m.axes or d in PARTS or j in self.clocks()]
            if let_go:
                raise Refused(f"dormant: no day of life, axis or part of a date next to lifecycle_{g}: {', '.join(let_go)}")

    def dormant_entities(self, fact: str, g: str) -> list[tuple[Any, dt.date]]:
        """(entity, first day of the period) for every entity dormant in a period t of g of the fact: active in t - 1 (the
        fact's whole table up to as_of, whatever the filters) and not in t, its anchor known and before t, t started by
        as_of. The fact needs an entity (not started on each event, not of changes, not of intervals) and a plain day."""
        ent = self.m.entity
        if ent is None or ent.each is not None or self.each is not None:
            return []
        f = self.m.facts[fact]
        plain = lambda d: bool(d) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", d) is not None and not self.data.is_instant(f.table, d)
        if not f.entity or f.interval or f.changes is not None or not plain(f.date) or (f.of is not None and not plain(self.m.facts[f.of].date)):
            return []
        k = ("dormant", fact, g, self.as_of, ent.anchor)
        if k not in self.data.cache:
            active: dict[dt.date, set] = {}
            for r in self.data.facts(fact):
                if r["entity"] is not None and r["date"] is not None and r["date"] <= self.as_of:
                    active.setdefault(trunc(g, r["date"]), set()).add(r["entity"])
            anchors = {e: as_date(er[ent.anchor]) for e, er in self.data.by_key(ent.table).items()}
            out = []
            for p, es in active.items():
                t = moved(p, 1, g)
                if t is None or t > self.as_of:
                    continue
                nxt = active.get(t, set())
                out += [(e, t) for e in es if e not in nxt and anchors.get(e) is not None and anchors[e] < t]
            self.data.cache[k] = sorted(out, key=lambda x: (x[1], str(x[0])))
        return self.data.cache[k]

    def virtual_rows(self, i: Inst, fact: Fact, g: str) -> list[dict]:
        """The rows of the dormant entities in periods of g for the instance: for each (entity, period) of
        dormant_entities(fact, g) a row of the fact's shape: entity e, date the first day of the period, its anchor, no
        time, the dimensions it has through the entity's row (a dimension of a state at the start of the period), its
        columns `__cols` every column of the table empty but the entity's, and `dormant`: g."""
        m, ent = self.m, self.m.entity
        assert ent is not None and fact.entity and fact.date
        table, ecol, dcol = fact.table, fact.entity, fact.date
        real = self.data.table(table)
        cols = own_columns(real[0] if real else {}) or list(dict.fromkeys([dcol, ecol]))
        erows = self.data.by_key(ent.table)
        dim_cols = {d: self.data.own_values(x) for d, x in m.dimensions.items() if not x.measure and not x.state and not x.take and not x.over}
        mdims = [d for d, x in m.dimensions.items() if x.measure and not x.per and fact.entity]
        tdims = [d for d, x in m.dimensions.items() if x.take and fact.entity]
        odims = [d for d, x in m.dimensions.items() if x.over and m.reachable(fact, x)]
        vals = {d: self.once("entity_values", d, self.entity_values) for d in mdims}
        vals = {d: (self.in_bins(d, vs), None) for d, vs in vals.items()}
        taken = {d: self.taken(d) for d in tdims}
        since = {a.name: self.data.column(m.source(ent.table), ent.table, a.since) for a in ent.axes.values()}
        out = []
        for e, t in self.dormant_entities(fact.name, g):
            er = erows.get(e)
            if er is None:
                continue
            prow = dict.fromkeys(cols)
            prow[ecol] = e
            dims: dict[str, Any] = {}
            for d, x in m.dimensions.items():         # the plain dimensions: on the entity's row, none on the fact's own tables
                if x.measure or x.state or x.take or x.over:
                    continue
                route = m.route(fact, x.table)
                if route is None or m.many(fact, x):
                    continue
                target = self.data.walk(prow, route) if route else None      # a dimension of the fact's own table: no value on a dormant row
                dims[d] = dim_cols[d].get(target["__rid"]) if target is not None else None
            dims.update({d: vals[d][0].get(e, vals[d][1]) for d in mdims})
            dims.update({d: taken[d].get(e) for d in tdims})
            for d, x in m.dimensions.items():         # a dimension of a state: in force at the start of the period, as the row's date is
                if x.state and m.reachable(fact, x):
                    dims[d] = self.data.in_force(d, dims.get(x.per) if x.per else e, instant(t))
            cols_v = {**prow, dcol: t}
            out.append({"__rid": ("dormant", g, t, e), "date": t, "entity": e, "anchor": as_date(er[ent.anchor]), "born": er[ent.anchor],
                        "dims": dims, "time": None, "axes": {a.name: since[a.name].get(er["__rid"]) for a in ent.axes.values()},
                        "dormant": g, "__cols": cols_v})
        if odims:
            self.over(out, odims)
        return out

    def dormant_rows(self, i: Inst, fact: Fact) -> list[dict]:
        """The dormant rows of the instance (virtual_rows): for each grain g a filter lets `dormant` through, whose date
        key and lifecycle key are in `by`, and whose lifecycle key the instance keeps; not for an instance with a life
        window, a step of life, a state or a funnel's step (a dormant entity has no day of activity in the period), nor in
        a total or subtotal row (no period)."""
        x = self.m.measures[i.measure]
        if self.total or self.level:
            return []
        if i.life or self.state(i) or x.funnel or self.life_keys(i):
            return []
        out: list[dict] = []
        for g in GRAINS:
            if self.dormant_asked(g) and self.dormant_by(g) and f"lifecycle_{g}" in [self.by[j] for j in self.kept(i)]:
                out += self.virtual_rows(i, fact, g)
        return out
