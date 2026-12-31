"""The model's tables read into Python once: rows of a fact with their labels, joins and bridges walked row by row, the values of
states (SEMANTICS sections 1, 10 and 15)."""
from __future__ import annotations

import datetime as dt
import itertools
from dataclasses import replace
from typing import Any

from maratus.formula import columns_in, qualify
from maratus.model import Dimension, Fact, Hop, Model

from .calculator import calc
from .calendars import as_date, instant, utc_of
from .groups import NUMBER, make
from .instants import Clock, as_written, moment, session, wall
from .joined import with_joined
from .moments import NAME, add_moments, of_row, own_columns, starts_on_days
from .nodes import binned
from .one_row import merged
from .queries import asked
from .relationships import ways
from .row_order import placed, row_values, tied
from .row_zones import own_zone, zone_of_rows
from .sessions import with_sessions
from .unions import stack
from .vocabulary import PLACEHOLDER, Refused


def with_roles(model: Model) -> Model:
    """The model with every dimension of a table read through each other role of that table, as a request names it
    (`acq_campaigns__channel`: the expression of `channel`, on the row of acq_campaigns the fact reaches; SEMANTICS
    section 2), and the ways of the measures with `via`. Built here from the tables and roles, not by the engine's code."""
    model, more = as_written(model), {}
    for name, x in model.dimensions.items():
        if x.measure or x.state or x.take or x.over:
            continue
        for t in model.tables:
            if t != x.table and model.sources.get(t, t) == model.sources.get(x.table, x.table) and f"{t}__{name}" not in model.dimensions:
                more[f"{t}__{name}"] = Dimension(f"{t}__{name}", t, x.expr, bins=x.bins)
    return replace(model, dimensions={**model.dimensions, **more}, routes=ways(model))


class Data:
    """Rows of the model's tables, and each fact's rows with their labels (SEMANTICS.md, section 1)."""

    def __init__(self, model: Model, con, day: dt.date | None = None):
        self.m, self.con, self.day = as_written(model), con, day     # `day`: the as_of the tables of groups are made as of
        self.rows: dict[str, list[dict]] = {}            # physical table -> rows (with __rid)
        self.labelled: dict[str, list[dict]] = {}        # fact -> rows with labels
        self.near: dict[str, str | None] = {}            # physical table -> its copy with the values of the rows beside each row (row_order.py)
        self.cache: dict[tuple, Any] = {}                # values computed once (some per as_of or period: PER_REQUEST)
        self.anchored: dict[str, Data] = {}             # an anchor's column -> the rows labelled with it (SEMANTICS section 2)
        self.zoned: dict[str, Data] = {}                # a request's zone -> the rows labelled in it (SEMANTICS section 15)
        self.shared: Data | None = None                 # the data whose unzoned tables this zone's copy reads (same rows)
        self.instants: dict[str, dict[int, dict[str, dt.datetime]]] = {}    # physical table -> rowid -> a zoned column's wall clock in UTC
        self.made: dict[str, str] = {}                  # table of groups -> its table in the connection, as of the day
        self.of: dict[str, Data] = {}                   # one of the model's entities -> the rows labelled by it (SEMANTICS section 2)
        self.known: dict[dt.date, Data] = {}            # an as_of -> the rows as known then, for a model with tables of groups
        self.origin: Data | None = None                 # the data another anchor of whose rows this is: the same labels, held once
        self.base: Data | None = None                   # ... and the data it is a copy of: what no table of groups reaches is read there
        for f in self.m.facts.values() if day is None else ():
            if f.changes is not None:
                self.derive(f)

    def derive(self, f: Fact) -> None:
        """A fact of changes (SEMANTICS section 10): of the source fact's rows that pass `where` and have a key and a time,
        per key and moment the one with the greatest (`pick: max`; smallest: `min`) values, an empty value below every
        other, or without `pick` the last in the order the source states (its `ties`; the greatest values among equals); of those, in time order, a key's first and each whose values differ from the one before. The rows kept
        are picked here; the table of them is written into the connection under the fact's table, for the SQL of the
        model (its expressions) to read as any table's."""
        ch, src = f.changes, self.m.facts[f.changes.of]
        t = src.table
        if self.m.grouped(t) is not None:
            raise NotImplementedError("a fact of changes over a table of groups")
        rows = self.table(t)
        moment = src.time or src.date
        values = [self.column(t, t, qualify(sql, t)) for _, sql in ch.values]
        passes = self.column(t, t, qualify(ch.where, t)) if ch.where else {}
        order = tied(self, src) if ch.pick is None else {}
        by_key: dict[Any, dict[Any, list]] = {}
        for r in rows:
            if r[ch.key] is None or r[moment] is None or (ch.where and not passes[r["__rid"]]):
                continue
            at = self.instant_of(self.m.source(t), r["__rid"], moment) if self.is_instant(t, moment) else r[moment]
            by_key.setdefault(r[ch.key], {}).setdefault(at, []).append((r["__rid"], tuple(v[r["__rid"]] for v in values)))
        kept, means = [], {}
        for moments in by_key.values():
            before = None
            for k, (at, seen) in enumerate(sorted(moments.items())):
                if ch.pick == "avg":             # the mean of the moment's numbers (rounded to 9 places), none without one
                    nums = [float(v[0]) for _, v in seen if v[0] is not None]
                    rid, vals = seen[0][0], (round(sum(nums) / len(nums), 9) if nums else None,)
                    means[rid] = vals[0]
                elif ch.pick in ("max", None):
                    rid, vals = max(seen, key=lambda x: (order.get(x[0], ()), tuple((1, v) if v is not None else (0,) for v in x[1])))
                else:
                    rid, vals = min(seen, key=lambda x: tuple((0, v) if v is not None else (1,) for v in x[1]))
                if k == 0 or vals != before:
                    kept.append(rid)
                before = vals
        cols = ", ".join(f"({qualify(sql, t)}) AS {n}" for n, sql in ch.values)
        if ch.pick == "avg":                   # the mean, not one row's value: written from here
            cases = " ".join(f"WHEN {rid} THEN {'NULL' if v is None else repr(v)}" for rid, v in means.items() if rid in kept)
            cols = f"CAST(CASE {t}.__rid {cases} END AS DOUBLE) AS {ch.values[0][0]}" if cases else f"CAST(NULL AS DOUBLE) AS {ch.values[0][0]}"
        at = of_row(t, moment)
        with session(self.con, self.zone_read(t)):
            self.con.execute(f"CREATE OR REPLACE TEMP TABLE {f.table} AS SELECT {t}.{ch.key} AS {ch.key}, {at} AS valid_from, {cols} "
                             f"FROM {self.answered(t)} AS {t} WHERE __rid IN ({', '.join(map(str, kept)) or 'NULL'}) ORDER BY __rid")

    PER_REQUEST = frozenset({"facts", "where", "active", "spans", "values", "taken"})   # kinds of cache keys that hold a request's as_of or period
    KEPT = 32
    PER_DAY = frozenset({"entity_values", "per_values"})           # a value per entity or key as of a day: small, many more of them are kept

    def bound(self) -> None:
        """Drops the cached values keyed by a request's as_of or period once there are more than KEPT of them: each is a
        copy of a fact's rows, and a run of thousands of requests over one Data kept gigabytes of them. They are computed
        again when needed: an answer does not change."""
        def every(d: Data) -> list[Data]:      # with the rows read by another anchor, in another zone, or both
            return [d, *(x for o in [*d.anchored.values(), *d.zoned.values(), *d.known.values(), *d.of.values()] for x in every(o))]
        for d in every(self):
            for copies in (d.known, d.zoned):  # the rows as known on a day, and as read in a zone: copies of some 0.15 GB each, and the next request seldom asks for the same day
                while len(copies) > 1:
                    self.forget(copies.pop(next(iter(copies))))
            for kinds, most in ((self.PER_REQUEST, self.KEPT), (self.PER_DAY, 8 * self.KEPT)):
                held = [k for k in d.cache if k[0] in kinds]
                if len(held) > most:
                    for k in held:
                        del d.cache[k]

    def forget(self, gone: Data) -> None:
        """Drops the tables a copy no longer kept has made in the connection (those it shares with the data it is a copy of stay)."""
        for d in [gone, *gone.anchored.values(), *gone.known.values(), *gone.of.values()]:
            shared = gone.shared or gone.base
            for made, own in ((d.made, shared.made if shared else {}), (d.near, shared.near if shared else {})):
                for physical, name in made.items():
                    if name is not None and own.get(physical) != name:
                        self.con.execute(f"DROP TABLE IF EXISTS {name}")

    def of_entity(self, name: str) -> Data:
        """SEMANTICS section 2, several entities: the rows labelled by the entity a request picks, `entity`'s own when it is that one."""
        if self.m.entity is None or name != self.m.entity.table and name not in self.m.entities:
            raise Refused(f"unknown entity {name}")
        if name not in self.m.entities:
            return self
        if name not in self.of:
            self.of[name] = Data(with_roles(self.m.entities[name]), self.con, self.day)
        return self.of[name]

    def with_anchor(self, column: str) -> Data:
        """The same tables, every row's anchor read from another column of the entity table."""
        ent = self.m.entity
        if column == ent.anchor:
            return self
        if column not in self.anchored:
            self.anchored[column] = Data(replace(self.m, entity=replace(ent, anchor=column)), self.con, self.day)
            self.anchored[column].rows, self.anchored[column].made = self.rows, self.made      # the tables themselves are the same
            self.anchored[column].near = self.near
            self.anchored[column].instants = self.instants      # ... and their instants (shared with the rows they belong to)
            self.anchored[column].origin = self
        return self.anchored[column]

    def with_zone(self, zone: str) -> Data:
        """The same tables, every time of a zoned column read in another zone (a request's `timezone`); built once per
        zone, as with_anchor, so that a run of drawn requests does not label every fact again for each."""
        if zone == self.m.timezone:
            return self
        if zone not in self.zoned:
            self.zoned[zone] = Data(replace(self.m, timezone=zone), self.con)     # its own rows: a zoned column is read in the zone
            self.zoned[zone].shared = self
        return self.zoned[zone]

    def as_known(self, day: dt.date) -> Data:
        """The same tables, those of groups made of the rows known on the day, a value of the row beside read on a row known then (SEMANTICS sections 1, 2)."""
        if not (self.m.groups or any(f.looks_ahead or f.previous for f in self.m.facts.values())) or self.day is not None:
            return self
        if day not in self.known:
            self.known[day] = Data(self.m, self.con, day)
            self.known[day].base = self
        return self.known[day]

    def looks_ahead(self, physical: str) -> bool:
        """Whether a row of the table reads one that on an earlier day is not there yet: the row after it or, from a row without a date, which stands last, the row before."""
        return any(self.m.source(f.table) == physical and (f.looks_ahead or f.previous and f.date and any(r[f.date] is None for r in (self.base or self).table(physical)))
                   for f in self.m.facts.values())

    def moves(self, fact: str) -> bool:
        """Whether the labels of the fact's rows change with the day: its table, or one it reaches, is a table of groups."""
        if "moving" not in self.cache:
            out = {n for n, f in self.m.facts.items() if self.looks_ahead(self.m.source(f.table)) or any(self.m.grouped(t) is not None for t in (f.table, *self.m.routes.get(n, {})))}
            states = [x for x in self.m.dimensions.values() if x.state]
            while more := {n for n, f in self.m.facts.items() if n not in out and any(x.state in out and self.m.reachable(f, x) for x in states)}:
                out |= more
            self.cache["moving"] = out
        return fact in self.cache["moving"]

    def named(self, physical: str) -> str:
        """The table's name in the connection: a table of groups is made there as of the day, when it is first read."""
        g, u, q = self.m.grouped(physical), self.m.united(physical), self.m.queried(physical)
        if any(f.sessions for f in self.m.facts.values() if self.m.source(f.table) == physical):      # the same on every day: a later row changes none before it
            if self.base is not None:
                return self.base.named(physical)
            if physical not in self.made:
                self.made[physical] = with_sessions(self, physical, f"__sessions_{physical}_{next(NUMBER)}")
            return self.made[physical]
        if any(self.m.source(t) == physical for t in self.m.joined):      # the values of the rows it joins: the same on every day
            if self.base is not None:
                return self.base.named(physical)
            if physical not in self.made:
                self.made[physical] = with_joined(self, physical, f"__joined_{physical}_{next(NUMBER)}")
            return self.made[physical]
        if u is not None or q is not None:  # a union, a query is the same on every day (one of groups: NotImplementedError)
            if self.base is not None:
                return self.base.named(physical)
            if physical not in self.made:
                self.made[physical] = stack(self, u, f"__union_{u.table}_{next(NUMBER)}") if u is not None else asked(self, q, f"__asked_{q.table}_{next(NUMBER)}")
            return self.made[physical]
        if any(self.m.source(t) == physical for t in self.m.repeats):
            if self.base is not None:
                return self.base.named(physical)
            if physical not in self.made:
                self.made[physical] = merged(self, physical, f"__one_{physical}_{next(NUMBER)}")
            return self.made[physical]
        if self.m.columns.get(physical):       # the columns the model gives the rows: the same on every day
            if self.base is not None:
                return self.base.named(physical)
            if physical not in self.made:
                self.made[physical] = f"__given_{physical}_{next(NUMBER)}"
                given = ", ".join(f"({sql}) AS {n}" for n, sql in self.m.columns[physical])
                self.con.execute(f"CREATE TEMP TABLE {self.made[physical]} AS SELECT {given}, {physical}.* FROM {self.stored(physical)} AS {physical} ORDER BY {physical}.rowid")
            return self.made[physical]
        if g is None:
            return self.stored(physical)
        if physical not in self.made:
            self.made[physical] = make(self, g, self.day)
        return self.made[physical]

    def stored(self, physical: str) -> str:
        """The table's own name in the database: its `source`, each part in quotes."""
        name = self.m.physical.get(physical)
        return physical if name is None else ".".join('"' + part.strip('"') + '"' for part in name.split("."))

    def mark(self, fact: str) -> dt.date | None:
        """The fact's own last day of data (its `watermark`, an aggregate over its table or a constant): nothing of the fact is known
        after it. None without one, or where the data tell none (a table without rows, no load time on any)."""
        f = self.m.facts[fact]
        if f.watermark is None:
            return None
        k, t = ("mark", fact), self.m.marked(f)
        if k not in self.cache:
            source = self.shown(self.m.source(t)) if self.own_clocks(self.m.source(t)) else self.named(t)
            with session(self.con, self.zone_read(t)):
                rows = self.con.execute(f"SELECT CAST({f.watermark} AS DATE) FROM {source} AS {t}").fetchall()
                rows = rows or self.con.execute(f"SELECT CAST({f.watermark} AS DATE)").fetchall()          # a constant over a table without rows
                self.cache[k] = as_date(rows[0][0])
        return self.cache[k]

    def table(self, physical: str) -> list[dict]:
        """The table's rows; a column that holds instants (`zoned`) as its wall-clock time in the model's zone (SEMANTICS
        section 15), by Python's own time zone database. Another zone's copy reads an unzoned table from the data it was
        made from: the rows do not change with the zone."""
        if physical not in self.rows:
            if self.base is not None and self.m.grouped(physical) is None and not self.looks_ahead(physical):
                self.rows[physical] = self.base.table(physical)
                self.near[physical] = self.base.near[physical]
                self.instants[physical] = self.base.instants.get(physical, {})
                return self.rows[physical]
            if self.shared is not None and self.m.grouped(physical) is None and self.m.inputs(physical) is None and not any(self.m.source(t) == physical for t in self.m.zoned):
                self.rows[physical] = self.shared.table(physical)
                self.near[physical] = self.shared.near[physical]
                if physical in self.shared.instants:
                    self.instants[physical] = self.shared.instants[physical]
                return self.rows[physical]
            cur = self.con.execute(f"SELECT * FROM {self.answered(physical)} ORDER BY __rid")
            cols = [c[0] for c in cur.description]
            fetched, own = cur.fetchall(), self.own_clocks(physical)
            held = {c for t, cs in self.m.zoned.items() if self.m.source(t) == physical for c in cs}           # the columns of instants
            zones = zone_of_rows(self, physical, self.answered(physical)) if own else {}
            self.instants[physical] = {}

            def clock(rid: int, c: str, v: Any) -> Any:
                """A value of a column whose zone is known: what its clock shows, with the instant."""
                if v is None or c not in held and c not in own:
                    return v
                zone = zones[rid][c] if c in own else self.m.timezone or "UTC"
                at = v.astimezone(dt.UTC).replace(tzinfo=None) if c in held else None if zone is None else utc_of(v, zone)
                if at is not None:
                    self.instants[physical].setdefault(rid, {})[c] = at
                if c in held:
                    return None if zone is None else Clock.at(at, zone)
                return Clock.showing(instant(v), at, zone)
            self.rows[physical] = [{c: clock(r[0], c, v) for c, v in zip(cols, r)} for r in fetched]
            add_moments(self.rows[physical], [f for f in self.m.facts.values() if self.m.source(f.table) == physical],
                        lambda alias, sql: self.plain_column(physical, alias, sql))
            self.near[physical] = row_values(self, physical, self.rows[physical])
        return self.rows[physical]

    def instant_of(self, physical: str, rid: int, column: str | None) -> dt.datetime | None:
        """A zoned column's value on a row, its wall clock in UTC; none for a column without a zone (or SQL)."""
        if column and not NAME.fullmatch(column):          # SQL of a date, a time or an end
            v = self.of_text(physical, column).get(rid)
            return v.utc if isinstance(v, Clock) else None
        return self.instants.get(physical, {}).get(rid, {}).get(column) if column else None

    def of_text(self, physical: str, text: str) -> dict[int, Any]:
        """The values of SQL a fact's date, time or end is written as, on each row."""
        table = next(f.table for f in self.m.facts.values() if self.m.source(f.table) == physical and text in (f.date, f.time, f.end))
        self.table(physical)
        k = ("of text", physical, text)
        if k not in self.cache:
            self.cache[k] = self.plain_column(physical, table, qualify(text, table))
        return self.cache[k]

    def is_instant(self, table: str, column: str | None) -> bool:
        """Whether a column's values are instants. Asked for every row of a fact, so the answer is kept: it is the table's, not a request's."""
        k = ("is instant", table, column)
        if k not in self.cache:
            self.cache[k] = self._is_instant(table, column)
        return self.cache[k]

    def _is_instant(self, table: str, column: str | None) -> bool:
        if column and not NAME.fullmatch(column):
            return any(moment(v) for v in self.of_text(self.m.source(table), column).values())
        return bool(column) and (column in {c for t, cs in self.m.zoned.items() if self.m.source(t) == self.m.source(table) for c in cs}
                                 or column in self.own_clocks(self.m.source(table)))

    def own_clocks(self, physical: str) -> set[str]:
        """The columns of the table on clocks of their own."""
        return {z.column for z in self.m.row_zones.get(physical, ())}

    def whole(self, f: Any) -> bool:
        """Whether every hour of the fact's rows counts elapsed time (SEMANTICS section 15): its time or its `to` is an
        instant (a zoned column named alone)."""
        base = self.m.unzoned or self.m
        end = base.facts[f.name].end if f.name in base.facts else None
        return self.is_instant(f.table, f.time or f.date) or (f.until == "to" and self.is_instant(f.table, end))

    def elapsed(self, f: Any) -> list[str]:
        """The axes in hours whose hours count elapsed time on the fact's rows: all of them when every hour does, else
        those whose `since` is an instant (two wall clocks keep their difference)."""
        ent, base = self.m.entity, (self.m.unzoned or self.m)
        if ent is None or not f.entity or not (self.m.zoned or self.m.row_zones):
            return []
        hours = [a.name for a, u in self.m.axes.values() if u == "hour"]
        whole = self.whole(f)
        return [a for a in dict.fromkeys(hours) if whole or self.is_instant(ent.table, base.entity.axes[a].since)]

    def clock(self, f: Any, r: dict, erow: dict | None, row: dict, axes: list[str]) -> dict:
        """The row's time, its entity's anchor and the `since` of the axes whose hours are elapsed, on the clock of elapsed
        time: an instant as it is, a wall-clock time (the midnight of a row without its time) in the zone of these rows
        moved to UTC; `instant`: whether the time is one by its column, `whole` and `lived`: whether the fact's rows (these,
        or the anchor) make the hours of a life elapsed."""
        zone, ent, base = self.m.timezone or "UTC", self.m.entity, (self.m.unzoned or self.m)
        col = f.time or f.date
        known = self.instant_of(self.m.source(f.table), r["__rid"], col) if row["time"] is not None and self.is_instant(f.table, col) else None
        t = known if known is not None else utc_of(row["time"], own_zone(self, f, r["__rid"]) or "UTC") if row["time"] is not None else None
        first = self.instant_of(self.m.source(ent.table), erow["__rid"], ent.anchor) if erow is not None and ent.anchor else None
        out = {}
        for a in axes:
            raw = base.entity.axes[a].since
            at = self.instant_of(self.m.source(ent.table), erow["__rid"], raw) if erow is not None and self.is_instant(ent.table, raw) else None
            out[a] = at if at is not None else utc_of(row["axes"][a], zone)
        return {"time": t, "axes": out, "zone": zone, "instant": self.is_instant(f.table, col), "born": first if first is not None else utc_of(row["born"], zone),
                "whole": self.whole(f), "lived": self.whole(f) or bool(ent.anchor) and self.is_instant(ent.table, ent.anchor)}

    @staticmethod
    def time_of(f: Any, r: dict) -> Any:
        """Where a row lies on a clock (SEMANTICS section 5): at its `time`, a dated row without one at the midnight of its
        day; at its date for a fact without `time`; nowhere without a date."""
        day = r[f.date] if f.date else None
        if day is None or not f.time:
            return day
        return as_date(day) if r[f.time] is None else r[f.time]

    def by_key(self, table: str) -> dict[Any, dict]:
        key = self.m.tables[table]
        return {r[key]: r for r in self.table(self.m.source(table))}

    def zone_read(self, table: str) -> str | None:
        """The zone a session reads the table's instants in: that of these rows (a request's `timezone`); None for a table without any."""
        return (self.m.timezone or "UTC") if any(self.m.source(t) == self.m.source(table) for t in self.m.zoned) else None

    def shown(self, physical: str) -> str:
        """The table with what the clocks of its rows show in place of the moments, written into the connection."""
        rows, name = self.table(physical), f"shown_{physical}_{id(self)}"
        clocks = [c for c in rows[0] if any(isinstance(r[c], Clock) for r in rows)] if rows else []
        self.con.execute(f"CREATE OR REPLACE TEMP TABLE {name} (rid BIGINT, {', '.join(f'{c} TIMESTAMP' for c in clocks) or 'x INTEGER'})")
        if clocks:
            self.con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' for _ in ['rid', *clocks])})", [(r["__rid"], *(wall(r[c]) for c in clocks)) for r in rows])
        columns = f"t.* REPLACE ({', '.join(f'o.{c} AS {c}' for c in clocks)})" if clocks else "t.*"
        return f"(SELECT {columns} FROM {self.answered(physical)} AS t LEFT JOIN {name} AS o ON o.rid = t.__rid)"

    def column(self, physical: str, alias: str, expr: str) -> dict[int, Any]:
        """rowid -> the value of an SQL expression over one row of a table (its instants read in this zone: local)."""
        k = ("column", physical, alias, expr)
        if k not in self.cache:
            self.table(physical)
            near = self.near[physical]
            self.cache[k] = self.plain_column(physical, alias, expr) if near is None else self.over_rows(physical, alias, expr) if self.timed(physical, expr) or self.own_clocks(physical) else \
                dict(self.con.execute(f"SELECT __rid, ({expr}) FROM {near} AS {alias}").fetchall())
        return self.cache[k]

    def plain_column(self, physical: str, alias: str, expr: str) -> dict[int, Any]:
        """`column` over the table's own columns only: what the order of its rows is read from."""
        if self.timed(physical, expr):              # a moment is read in its row's zone
            return self.over_rows(physical, alias, expr)
        return dict(self.con.execute(f"SELECT {alias}.__rid, ({expr}) FROM {self.answered(physical)} AS {alias}").fetchall())

    def over_rows(self, physical: str, alias: str, expr: str) -> dict[int, Any]:
        """`column` from the values the rows are held with."""
        rows = self.rows[physical]
        names = [c for c in own_columns(rows[0]) if c in columns_in(expr)] if rows else []
        return dict(zip((r["__rid"] for r in rows), calc(self.con, expr, names, [tuple(r[c] for c in names) for r in rows], alias), strict=True))

    def timed(self, physical: str, expr: str) -> bool:
        """Whether the SQL reads a moment of the table's rows."""
        rows = self.rows.get(physical, [])
        return any(isinstance(next((v for r in rows if (v := r.get(c)) is not None), None), Clock) for c in columns_in(expr))

    def answered(self, physical: str) -> str:
        """The physical table with its rowid as __rid, the columns that have codes of missing answers empty where they hold one (SEMANTICS section 1):
        taken from the rows here, whatever the model's SQL does about them."""
        codes = {c: vs for t, cs in self.m.missing.items() if self.m.source(t) == physical for c, vs in cs.items()}
        empty = ", ".join(f"nullif({c}, {vs[0]!r}) AS {c}" if len(vs) == 1 else
                          f"CASE WHEN {' OR '.join(f'{c} = {v!r}' for v in vs)} THEN NULL ELSE {c} END AS {c}" for c, vs in codes.items())
        return f"(SELECT rowid AS __rid, *{f' REPLACE ({empty})' if empty else ''} FROM {self.named(physical)})"

    def unmarked(self, name: str) -> dict[Any, dict]:
        """The fact's labelled rows by __rid, those after its last day of data too; no dimension of a state."""
        self.facts(name, states=False)
        return {r["__rid"]: r for r in self.cache[("unmarked", name)]}

    def own_values(self, x: Dimension, f: Fact | None = None) -> dict[int, Any]:
        """A dimension of a table on each row of that table, by __rid: its expression, in bins when it has them (section 4); a
        dimension of facts on the rows of the fact `f`, by the expression it gives that fact (read by another date, the same rows)."""
        table, expr = x.table, x.expr
        if x.of_facts:
            exprs = dict(x.of_facts)
            if f is None or not (own := {f.name, f.of} & exprs.keys()):
                return {}
            table, expr = f.table, exprs[own.pop()]
        values = self.column(self.m.source(table), table, qualify(expr, table))
        if not x.bins:
            return {rid: wall(v) for rid, v in values.items()}
        return {rid: binned(x.bins, v if v is None or isinstance(v, int) else float(v)) for rid, v in values.items()}

    def in_force(self, d: str, entity: Any, at: dt.datetime | None, end_of: dt.date | None = None, at_end_of_own: bool = False) -> Any:
        """A dimension of a state: of the entity's rows of the interval fact that hold at `at` (or at the end of the day
        `end_of`), the value of the one that started latest (on a tie: a value before none, then the greater value).
        With `per`, `entity` is the row's value of that dimension, and the interval rows are those with that value.
        `at_end_of_own`: `at` is the moment a row of the dimension's own fact ends."""
        if self.base is not None and not self.moves(str(self.m.dimensions[d].state)):
            return self.base.in_force(d, entity, at, end_of, at_end_of_own)
        k = ("in force", d)
        if k not in self.cache:
            x = self.m.dimensions[d]
            f = self.m.facts[str(x.state)]
            raw = self.table(f.table)
            if x.table == f.table:
                vals = self.column(f.table, f.table, x.expr)
            else:                          # a table the interval's row reaches: the value on the row it reaches
                col = self.column(self.m.source(x.table), x.table, qualify(x.expr, x.table))
                route = self.m.route(f, x.table)
                vals = {r["__rid"]: None if (t := self.walk(r, route)) is None else col.get(t["__rid"]) for r in raw}
            if f.until == "until_next":
                groups: dict[Any, list] = {}
                at_ = placed(self, f, raw)
                for r in raw:
                    if r[f.end] is not None:         # a row without a value of the key is of no key: no row comes after it
                        groups.setdefault(r[f.end], []).append(r)
                to: dict[int, Any] = {}
                for rs in groups.values():
                    rs.sort(key=lambda r: at_[r["__rid"]])
                    to.update({a["__rid"]: instant(b[f.date]) for a, b in itertools.pairwise(rs)})
            elif f.until:
                col = self.column(f.table, f.table, f.end)
                to = {rid: None if v is None or (f.open and as_date(v) == f.open)
                      else instant(as_date(v) + dt.timedelta(days=1)) if f.until == "last_day" else instant(v) for rid, v in col.items()}
            else:
                to = {}
            caps = self.column(f.table, f.table, f.latest_end) if f.latest_end and not PLACEHOLDER.search(f.latest_end) else {}
            if f.latest_end and PLACEHOLDER.search(f.latest_end):        # a latest_end read through dimensions: on each row with its dimensions' values
                plain = self.unmarked(f.name)
                ds = list(dict.fromkeys(PLACEHOLDER.findall(f.latest_end)))
                text = PLACEHOLDER.sub(lambda mm: f"__p{ds.index(mm[1])}", f.latest_end)
                cols = own_columns(raw[0]) if raw else []
                got = calc(self.con, text, [*cols, *(f"__p{j}" for j in range(len(ds)))],
                           [(*(r[c] for c in cols), *(plain[r["__rid"]]["dims"].get(d) for d in ds)) for r in raw])
                caps = dict(zip((r["__rid"] for r in raw), got))
            keys = {rid: r["dims"].get(x.per) for rid, r in self.unmarked(f.name).items()} if x.per else {}
            rows: dict[Any, list] = {}
            for r in raw:
                end, cap = to.get(r["__rid"]), caps.get(r["__rid"])
                if cap is not None:
                    cap = instant(as_date(cap) + dt.timedelta(days=1))
                    end = cap if end is None else min(end, cap)
                if (whose := keys[r["__rid"]] if x.per else r[f.entity]) is not None:       # a subscription of nobody labels no guest's order
                    rows.setdefault(whose, []).append((instant(r[f.date]), end, vals[r["__rid"]]))
            self.cache[k] = rows
        state = self.m.facts[str(self.m.dimensions[d].state)]
        by_instants = self.is_instant(state.table, state.date) or state.until == "to" and self.is_instant(state.table, state.end)

        def stand(v: dt.datetime | None) -> dt.datetime | None:
            """A moment where one is told from another by instants: its own, or that of a clock without one in the zone of these rows."""
            return v if v is None or not by_instants else v.utc if moment(v) else None if isinstance(v, Clock) else utc_of(v, self.m.timezone or "UTC")
        if by_instants and (k := ("in force, instants", d)) not in self.cache:
            self.cache[k] = {whose: [(stand(a), stand(b), v) for a, b, v in rs] for whose, rs in self.cache["in force", d].items()}
        if end_of is not None:
            x = stand(instant(end_of + dt.timedelta(days=1)))
            held = [(a, v) for a, b, v in self.cache[k].get(entity, []) if a < x and (b is None or b >= x)]
        elif self.m.dimensions[d].before:     # just before `at`: from before it, until it or later
            if not at_end_of_own and at is not None and starts_on_days(self.m.facts[str(self.m.dimensions[d].state)], self.table):
                at = instant(at.date())       # its rows start on days: just before the day of `at`
            at = stand(at)
            held = [(a, v) for a, b, v in self.cache[k].get(entity, []) if at is not None and a < at and (b is None or b >= at)]
        else:
            at = stand(at)
            held = [(a, v) for a, b, v in self.cache[k].get(entity, []) if at is not None and a <= at and (b is None or b > at)]
        if self.m.dimensions[d].held:         # how many hold; a row without the entity (a value of `per`) has none to count
            return None if entity is None else len(held)
        return max(held, key=lambda h: (h[0], h[1] is not None, h[1]))[1] if held else None

    def follow(self, row: dict | None, hop: Hop) -> list[dict | None]:
        """The rows of the hop's table that a row reaches (several through a bridge); [None] when none, as a LEFT JOIN."""
        if row is None or row.get(hop.column) is None:
            return [None]
        k = ("many", hop.to, hop.key)
        if k not in self.cache:
            groups: dict[Any, list] = {}
            for r in self.table(self.m.source(hop.to)):
                groups.setdefault(r[hop.key], []).append(r)
            self.cache[k] = groups
        return self.cache[k].get(row[hop.column]) or [None]

    def walk(self, row: dict | None, route: tuple[Hop, ...]) -> dict | None:
        """The row of the last table on a route without a bridge."""
        for hop in route:
            row = self.follow(row, hop)[0]
        return row

    def variants(self, fact: Fact, row: dict, dims: list[str]) -> list[dict]:
        """The values of dimensions reached through bridges, one mapping per combination of the rows met on the way: per
        bridge, every row of it joined on with every row of the tables after it (as LEFT JOINs); across bridges, all pairs."""
        k = ("raw", fact.table)
        if k not in self.cache:
            self.cache[k] = {r["__rid"]: r for r in self.table(fact.table)}
        m, gates = self.m, {}
        row = row["__cols"] if "__cols" in row else self.cache[k][row["__rid"]]       # the table's own row (a labelled one has no columns; a dormant row its own columns)
        for d in dims:
            x = m.dimensions[d]
            route, n = m.route(fact, x.table), m.bridge(fact, x.table)
            gates.setdefault(route[:n + 1], []).append((d, route[n + 1:]))
        per_gate = []
        for prefix, items in gates.items():
            combos = [{prefix[-1].to: g} for g in self.follow(self.walk(row, prefix[:-1]), prefix[-1])]
            for hop in dict.fromkeys(h for _, after in items for h in after):
                combos = [{**c, hop.to: t} for c in combos for t in self.follow(c.get(hop.frm), hop)]
            cols = {d: self.own_values(m.dimensions[d]) for d, _ in items}
            per_gate.append([{d: None if (t := c.get(m.dimensions[d].table)) is None else cols[d].get(t["__rid"]) for d, _ in items} for c in combos])
        return [{k: v for part in combo for k, v in part.items()} for combo in itertools.product(*per_gate)]

    def regrouped(self, name: str, states: bool) -> list[dict]:
        """The rows of a fact on a table of the database, as labelled in the base, with the values that change with the day:
        the dimensions read through a table of groups, those over a value of the row beside, and those of a state whose rows change."""
        m, f = self.m, self.m.facts[name]
        ways = {d: () if x.of_facts else m.route(f, x.table) for d, x in m.dimensions.items() if not (x.measure or x.state or x.take or x.over)}
        moving = {d: way for d, way in ways.items() if way is not None and not m.many(f, m.dimensions[d])
                  and (any(m.grouped(h.to) is not None for h in way) or self.looks_ahead(m.source(way[-1].to if way else f.table)))}
        held = [d for d, x in m.dimensions.items() if states and x.state and self.moves(str(x.state)) and m.reachable(f, x)]
        cols = {d: self.own_values(m.dimensions[d], f) for d in moving}
        raw = {r["__rid"]: r for r in self.table(f.table)}

        def again(row: dict) -> dict:
            r = raw[row["__rid"]]
            dims = {**row["dims"], **{d: None if (t := self.walk(r, route)) is None else cols[d].get(t["__rid"]) for d, route in moving.items()}}
            for d in held:
                x = m.dimensions[d]
                dims[d] = self.in_force(d, dims.get(x.per) if x.per else row["entity"], instant(r[f.clock]))
            return {**row, "dims": dims}
        out = [again(row) for row in self.base.facts(name, states)]
        made = {row["__rid"]: row for row in out}
        self.cache[("unmarked", name)] = [made.get(row["__rid"]) or again(row) for row in self.base.cache[("unmarked", name)]]
        self.cache[("plain", name)] = out
        if states:
            self.labelled[name] = out
        return out

    def anchored_again(self, name: str, states: bool) -> list[dict]:
        """The rows of the data this is another anchor of, their labels the same objects: only what is read off the anchor is read again."""
        m, f, ent = self.m, self.m.facts[name], self.m.entity
        out = self.origin.facts(name, states)
        raw, route = {r["__rid"]: r for r in self.table(f.table)}, m.route(f, ent.table) if f.entity else None
        elapsed = self.elapsed(f)

        def again(row: dict) -> dict:
            if not f.entity:
                return row
            r = raw[row["__rid"]]
            erow = r if f.table == ent.table else self.walk(r, route)
            row = {**row, "anchor": as_date(erow[ent.anchor]) if erow is not None else None, "born": erow[ent.anchor] if erow is not None else None}
            return {**row, "clock": self.clock(f, r, erow, row, elapsed)} if "clock" in row else row
        made = {row["__rid"]: again(row) for row in self.origin.cache[("unmarked", name)]}
        self.cache[("unmarked", name)] = list(made.values())
        self.cache[("plain", name)] = out = [made[row["__rid"]] for row in out]
        if states:
            self.labelled[name] = out
        return out

    def facts(self, name: str, states: bool = True) -> list[dict]:
        """The fact's rows with their labels; without `states`, the dimensions of a state are not looked up yet."""
        if name in self.labelled:
            return self.labelled[name]
        if self.base is not None and not self.moves(name):       # the same rows on every day
            out = self.base.facts(name, states)
            self.cache[("unmarked", name)] = self.base.cache[("unmarked", name)]
            if states:
                self.labelled[name] = out
            return out
        if not states and ("plain", name) in self.cache:
            return self.cache[("plain", name)]
        if self.origin is not None:
            return self.anchored_again(name, states)
        if self.base is not None and self.m.grouped(self.m.facts[name].table) is None and not (self.m.entity and self.m.grouped(self.m.entity.table)):
            return self.regrouped(name, states)
        m, f, ent = self.m, self.m.facts[name], self.m.entity
        dim_cols = {d: self.own_values(x, f) for d, x in m.dimensions.items() if not x.measure and not x.state and not x.take and not x.over}
        elapsed = self.elapsed(f)
        ways = []                       # each dimension, the way to the row it is read on and its values there: asked of the model once, not for every row
        for d, x in m.dimensions.items():
            if x.measure or x.state or x.take or x.over:   # counted per request (as of its as_of): Evaluator.facts; states: below
                continue
            route = () if x.of_facts else m.route(f, x.table)          # a dimension of facts: on the fact's own row
            if route is None or not x.of_facts and m.many(f, x):       # through a bridge: several values, met in Evaluator.rows
                continue
            ways.append((d, route, dim_cols[d]))
        out = []
        for r in self.table(f.table):
            e = r[f.entity] if f.entity else None
            erow = (r if f.table == ent.table else self.walk(r, m.route(f, ent.table))) if ent and f.entity else None
            row = {"__rid": r["__rid"], "date": as_date(r[f.date]) if f.date else None, "entity": e,      # a fact without a date: on no day
                   "anchor": as_date(erow[ent.anchor]) if erow is not None and ent.anchor else None, "born": erow[ent.anchor] if erow is not None and ent.anchor else None, "dims": {}, "time": self.time_of(f, r),
                   "axes": {a.name: (self.column(m.source(ent.table), ent.table, a.since).get(erow["__rid"]) if erow is not None else None)
                            for a in ent.axes.values()} if ent else {}}
            if (m.zoned or m.row_zones) and ent and f.entity:
                row["clock"] = self.clock(f, r, erow, row, elapsed)
            for d, route, values in ways:
                target = self.walk(r, route)
                row["dims"][d] = values.get(target["__rid"]) if target is not None else None
            out.append(row)
        self.cache[("unmarked", name)] = out             # what a dimension of a state looks up in: a row in force is read whenever it was loaded
        if (mark := self.mark(name)) is not None:       # a row after the fact's last day of data is not read
            out = [row for row in out if row["date"] is None or row["date"] <= mark]
        self.cache[("plain", name)] = out
        if not states:
            return out
        raw = {r["__rid"]: r for r in self.table(f.table)}
        held = [(d, x) for d, x in m.dimensions.items() if x.state and m.reachable(f, x)]
        for row in out:      # the row in force at the row's time: of its entity, or of its value of `per`; written into the rows above, a second copy of them was half of a worker's memory
            for d, x in held:
                row["dims"][d] = self.in_force(d, row["dims"].get(x.per) if x.per else row["entity"], instant(raw[row["__rid"]][f.clock]))
        self.labelled[name] = out
        return out
