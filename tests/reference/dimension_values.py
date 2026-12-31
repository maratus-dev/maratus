"""Rows of a fact as the request knows them, with the dimensions from measures, `take` and dimensions over dimensions
(SEMANTICS sections 1 and 2)."""
from __future__ import annotations

from collections.abc import Callable

from maratus.formula import fill, qualify
from maratus.model import AroundRequest, Dimension, FixedDates

from .calculator import calc
from .calendars import as_date, last_day, moved, stands, trunc
from .instants import ordering
from .moments import own_columns
from .row_order import placed
from .vocabulary import PLACEHOLDER, Refused


class DimensionValues:
                                               # per a dimension scales its inner answer as it does there (scaled_inside)

    def known_rows(self, name: str) -> list[dict]:
        """The fact as the request knows it (SEMANTICS section 2): without the rows dated after as_of, by the fact's own
        date (a fact read by another of its dates: by that one too). A row without a date is after no day, one of a fact dated ahead neither."""
        k = ("facts", name, self.as_of)
        if k not in self.data.cache:
            f = self.m.facts[name]
            rows = [r for r in self.data.facts(name) if r["date"] is None or f.ahead or r["date"] <= self.as_of]
            if f.of is not None:        # the day the row itself is dated on: the date of the fact it is a row of
                base, last = self.m.facts[f.of], self.known(name)
                own = {r["__rid"]: as_date(r[base.date]) for r in self.data.table(f.table)}
                rows = [r for r in rows if own[r["__rid"]] is None or own[r["__rid"]] <= last]
            self.data.cache[k] = rows
        return self.data.cache[k]

    def facts(self, name: str) -> list[dict]:
        """Rows of a fact known as of the request's as_of, with the dimensions from measures counted as of it."""
        f = self.m.facts[name]
        mdims = [d for d, x in self.m.dimensions.items() if x.measure and not x.per and f.entity]
        pdims = [d for d, x in self.m.dimensions.items() if x.measure and x.per and self.m.reachable(f, x)]
        tdims = [d for d, x in self.m.dimensions.items() if x.take and f.entity]
        odims = [d for d, x in self.m.dimensions.items() if x.over and self.m.reachable(f, x)]
        if self.plain or not (mdims or pdims or tdims or odims):
            return self.known_rows(name)
        k = ("facts", name, self.as_of, *(self.told_by(d) for d in [*mdims, *pdims, *tdims]), "labelled")
        if k not in self.data.cache:
            vals = {d: self.once("entity_values", d, self.entity_values) for d in mdims}
            taken = {d: self.taken(d) for d in tdims}
            per = {d: self.once("per_values", d, self.per_values) for d in pdims}

            # an entity's (a key's) value and the one of a row without it, each rounded and put into its bin once
            vals = {d: (self.in_bins(d, vs), None) for d, vs in vals.items()}
            per = {d: (self.in_bins(d, vs), self.in_bins_none(d, 0 if self.m.dimensions[d].zero else None), None) for d, vs in per.items()}

            def of(d: str, r: dict):
                known, unseen, none = per[d]
                key = r["dims"].get(self.m.dimensions[d].per)
                return none if key is None else known.get(key, unseen)
            self.data.cache[k] = [{**r, "dims": {**r["dims"], **{d: vals[d][0].get(r["entity"], vals[d][1]) for d in mdims},
                                                 **{d: of(d, r) for d in pdims}, **{d: taken[d].get(r["entity"]) for d in tdims}}}
                                  for r in self.known_rows(name)]
            self.over(self.data.cache[k], odims)
        return self.data.cache[k]

    def once(self, kind: str, d: str, read: Callable[[str], dict]) -> dict:
        """A dimension's values, read once per as_of and days it counts in: every fact of the entity takes the same."""
        k = (kind, d, self.as_of, self.told_by(d))
        if k not in self.data.cache:
            self.data.cache[k] = read(d)
        return self.data.cache[k]

    def over(self, rows: list[dict], names: list[str]) -> None:
        """Each row's values of the dimensions over dimensions: their expression over the row's values of the dimensions
        they read (those over dimensions first), {as_of} the request's day; computed by DuckDB once per distinct tuple of
        values, so that the SQL of the model means what it does there."""
        order: list[str] = []

        def visit(d: str) -> None:
            for y in self.m.dimensions[d].over:
                if self.m.dimensions[y].over:
                    visit(y)
            if d not in order:
                order.append(d)
        for d in names:
            visit(d)
        for d in order:
            x = self.m.dimensions[d]
            ins = list(x.over)
            tuples = list(dict.fromkeys(tuple(r["dims"].get(y) for y in ins) for r in rows))
            if not tuples:
                continue
            expr = fill(x.expr, lambda y, ins=ins: f"DATE '{self.as_of}'" if y == "as_of" else f't."c{ins.index(y)}"')
            holes = ", ".join(["?"] * (len(ins) + 1))
            names_ = ", ".join(["i", *(f"c{n}" for n in range(len(ins)))])
            got = dict(self.con.execute(f"SELECT t.i, ({expr}) FROM (VALUES {', '.join(f'({holes})' for _ in tuples)}) AS t({names_})",
                                        [p for n, tp in enumerate(tuples) for p in (n, *tp)]).fetchall())
            value = {tp: got[n] for n, tp in enumerate(tuples)}
            for r in rows:
                r["dims"][d] = value[tuple(r["dims"].get(y) for y in ins)]

    def taken(self, d: str) -> dict:
        """Entity -> the first (last) value of a dimension `take`: of the entity's rows of its fact dated in the days it counts in, up to as_of (and
        the fact's last day of data), with a value, the earliest (latest) by date, time, its own `ties` (without them the fact's, in the order of time), then the smallest
        (largest) value; empty values and rows without a date or an entity are not read."""
        x = self.m.dimensions[d]
        f = self.m.facts[x.take_fact]
        k = ("taken", d, self.as_of, self.told_by(d))
        if k in self.data.cache:
            return self.data.cache[k]
        src, route, mark = self.m.source(f.table), self.m.route(f, x.table) or (), self.mark(f.name)
        values = self.data.column(self.m.source(x.table), x.table, qualify(x.expr, x.table))
        ties = [{rid: ordering(v) for rid, v in self.data.column(src, f.table, qualify(t, f.table)).items()} for t, _ in x.ties]
        last, own = x.take == "last", None if x.ties else placed(self.data, f, self.data.table(src))
        best: dict = {}
        days = self.counted(d)
        passes = self._taken_where(d, x) if x.take_where else None

        def order(a: tuple, b: tuple) -> int:           # NULLS LAST in both directions; desc per part
            for (u, v), desc in zip(zip(a, b), [last, last, last, *(t[1] for t in x.ties), *([last] * len(f.ties) if own else []), last]):
                if u == v:
                    continue
                if u is None or v is None:
                    return 1 if u is None else -1
                return (1 if u > v else -1) * (-1 if desc else 1)
            return 0
        for r in self.data.table(src):
            e, day = r[f.entity], as_date(r[f.date])
            if e is None or day is None or day > self.as_of or (mark is not None and day > mark):
                continue
            if days is not None and not days[0] <= day <= days[1]:
                continue
            if passes is not None and not passes.get(r["__rid"]):
                continue
            target = self.data.walk(r, route)
            v = None if target is None else values.get(target["__rid"])
            if v is None:
                continue
            key = (*own[r["__rid"]], v) if own else (*stands(r[f.date], r[f.time] if f.time else None), *(t.get(r["__rid"]) for t in ties), v)
            if e not in best or order(key, best[e][0]) < 0:
                best[e] = (key, v)
        self.data.cache[k] = {e: v for e, (_, v) in best.items()}
        return self.data.cache[k]

    def _taken_where(self, d: str, x: Dimension) -> dict[int, bool]:
        """The rows of the take dimension's fact that meet its `where` (a condition over the fact's own columns and
        {dimension} placeholders of its joined tables, evaluated by DuckDB over the fact row and the dimensions' values)."""
        f = self.m.facts[x.take_fact]
        src = self.m.source(f.table)
        k = ("taken where", d, self.as_of)
        if k in self.data.cache:
            return self.data.cache[k]
        assert x.take_where is not None
        day = self.known(f.name).isoformat()
        dims = list(dict.fromkeys(n for n in PLACEHOLDER.findall(x.take_where) if n != "as_of"))
        names = [f"__p{j}" for j in range(len(dims))]
        text = PLACEHOLDER.sub(lambda mm: f"DATE '{day}'" if mm[1] == "as_of" else names[dims.index(mm[1])], x.take_where)
        raw = {r["__rid"]: r for r in self.data.table(src)}
        rows = self.data.facts(f.name, states=False)
        cols = own_columns(next(iter(raw.values()), {}))
        values = [(*(raw[r["__rid"]][c] for c in cols), *(r["dims"].get(n) for n in dims)) for r in rows]
        got = calc(self.con, text, [*cols, *names], values, alias=f.table)
        self.data.cache[k] = {r["__rid"]: v is True for r, v in zip(rows, got)}
        return self.data.cache[k]

    def counted(self, d: str) -> tuple | None:
        """The days a dimension from a measure counts its measure's rows in, a first or last value reads its rows in (besides up to as_of), from the request's period
        when it follows it (SEMANTICS section 1): none (every row up to as_of, and the rows without a date), the
        request's period, its own dates, or whole calendar periods around the request's (none without a period)."""
        c = self.m.dimensions[d].period
        if c == "as_of":
            return None
        if c == "request":
            return self.period
        if isinstance(c, FixedDates):
            return (c.first, c.last)
        assert isinstance(c, AroundRequest)
        if self.period is None:
            return None
        return trunc(c.unit, moved(self.period[0], c.start, c.unit)), last_day(c.unit, trunc(c.unit, moved(self.period[1], c.end, c.unit)))

    def told_by(self, d: str) -> tuple:
        """What a value cached for one request may differ by in another: the days it is counted in, and, of a dimension the request defined, its
        definition and those of the measures under it (two requests may give one name to two groups)."""
        if d not in self.m.defined:
            return (self.counted(d),)
        x = self.m.dimensions[d]
        out: list = [self.counted(d), x, *(self.told_by(y) for y, _ in getattr(x.bins, "among", ())), *(self.told_by(y) for y in (x.peers.reads if x.peers else ()))]
        ref = x.measure
        while ref:
            y = self.m.measures[str(ref).split("@")[0]]
            out.append(y)
            ref = y.of
        return tuple(out)

    def refuse_ahead(self) -> None:
        """A window of a definition that starts after as_of is refused: 0 for everyone would say that nobody did it (SEMANTICS section 2)."""
        for d in self.m.defined:
            if d in self.m.dimensions and self.m.dimensions[d].period != "request" and (days := self.counted(d)) is not None and days[0] > self.as_of:
                raise Refused(f"the window of {d} starts after as_of")

    def periods(self) -> tuple:
        """The days every dimension from a measure (and every first or last value) counts in: what a value cached for one request may differ by."""
        return tuple(self.told_by(d) for d, x in self.m.dimensions.items() if x.measure or x.take)
