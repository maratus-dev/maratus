"""Life windows, cohorts and steps of life: the anchor, the cohort keys, the cells lived, the spine of keys."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Iterable, Sequence
from itertools import chain, combinations
from typing import NamedTuple, assert_never

from sqlglot import exp

from .. import sqltree as t
from ..dates import MAX_SPINE, _move, _next_start, _periods, _start, _whole
from ..life_steps import MONTHS_IN, meet_t
from ..model import FIXED, LIFECYCLE, PART_OF, Fact, life_name, lived_day
from ..model.entities import no_life
from ..notes import Note, Partly
from ..recorded import record
from ..request import Key, inner_key
from ..resolve import Inst, _show
from ..rows_differ import anchor_told
from ..sqltree import Piece
from .calendar_steps import step_lived_t, step_t
from .core import _Core
from .dormant import DORMANT
from .listed import grid_t, listed_keys, with_listed_t
from .parts import spine_of_date_t
from .sql import spine_days_t, spine_together_t


class Late(NamedTuple):
    """The rows whose date or cohort key starts after as_of: `test`, SQL true on one; `rows`, the answer may have them
    (no `period` or `cohort` ends before them); `filled`, the spine may add them (`period` or `cohort` reaches past as_of)."""
    test: exp.Expr
    rows: bool
    filled: bool


class _Cohorts(_Core):
    """Life windows, cohorts and steps of life: the anchor, the cohort keys, the cells lived, the spine of keys."""
    tail_steps: int = 0         # projected(x, tail, n): the spine's numbered steps reach n past the largest one found (survival.projection)

    def uses_anchor(self, i: Inst) -> bool:
        """Whether the instance's rows need their entity's anchor (its cohort date, its day of life)."""
        used = (self.role(i) == "entity" and bool(i.life or self.q.cohort or self.cohort_by(i) or self.life_keys(i) or self.stage_keys(i))
                or bool(self.fact(i).entity and (self.axis_keys(i) or self.on_axes(i) or self.q.on_lifecycles)))   # a second time axis, a lifecycle filter
        for text in anchor_told(self.m) if used else ():
            record(text)
        return used

    def lifeless(self, i: Inst) -> str | None:
        """Why the instance cannot read a life when the model's entity declares no anchor (model/lives.py); None when it reads
        none, when its lives start on events (each.py; who was active in a period, the lifecycle, is the entity's own all the
        same), or for a fact without the entity, whose rows are their own cohort."""
        ent = self.m.entity
        if ent is None or ent.anchor is not None or self.nest(i) or not self.fact(i).entity:
            return None
        cycle = next((k.name for k in (self.by[j] for j in self.stage_keys(i)) if k.name.startswith(LIFECYCLE)),
                     next((f"{LIFECYCLE}{g}" for g, _ in self.q.on_lifecycles), None))
        what: str | None = cycle
        if what is None and self.role(i) == "entity" and ent.each is None:
            keys = [self.by[j].name for j in self.kept(i) if self.by[j].kind in ("cohort", "life", "stage")]
            what = f"the life window {life_name(i.life)}" if i.life else keys[0] if keys else "`cohort`" if self.q.cohort else None
        if what is not None:
            return no_life(what, ent)
        return self.lifeless(i.trim[1]) if i.trim else None

    def cohort_by(self, i: Inst) -> bool:
        return any(self.by[j].kind == "cohort" for j in self.kept(i))

    def stage_keys(self, i: Inst) -> list[int]:
        """Positions of the stage dimensions (stage_month: new or returning) the instance is broken down by."""
        return [j for j in self.kept(i) if self.by[j].kind == "stage"]

    def life_keys(self, i: Inst) -> list[int]:
        """Positions of the life dimensions (life_day, life_week, life_month) the instance is broken down by."""
        return [j for j in self.kept(i) if self.by[j].kind == "life"]

    def axis_keys(self, i: Inst) -> list[int]:
        """Positions of the keys of second time axes (course_week) the instance is broken down by."""
        return [j for j in self.kept(i) if self.by[j].kind == "axis"]

    def axis_key_t(self, i: Inst, name: str) -> exp.Expr:
        """SQL: where a row lies on a second time axis, in whole units since its entity's date (or time), floored: days
        between the row's date and that date (0 on it, -1 the day before), weeks as days // 7 (-1 for days -7..-1), hours
        as whole hours between the row's time (`time`, else `date`) and that moment. A shift moves the dates a row is
        counted on, not its place on the axis (as it keeps its day of life): the row's own date is read."""
        axis, unit = self.m.axes[name]
        d, since = self.d, t.col(f"__ax_{axis.name}")

        def day() -> exp.Expr:
            return t.col("__date0" if i.shift and not self.state(i) else "__date", quoted=False)
        match unit:
            case "day":
                return d.days_t(day(), d.as_date_t(since))
            case "week":
                return t.cast(t.func("floor", t.div(t.cast(d.days_t(day(), d.as_date_t(since)), "DOUBLE"), t.lit(7))), "INTEGER")
            case "hour" if self.on(i) == "ended":      # the hour of the moment the row ends (end_cte)
                return t.col(f"__eh_{axis.name}")
            case "hour":        # elapsed hours when one of the two is an instant (elapsed.py)
                f = self.fact(i)
                return t.cast(t.func("floor", t.div(d.seconds_t(self.hour_at_t(f, axis.name, t.col("__time", quoted=False)),
                                                                   self.hour_since_t(f, axis.name)), t.lit(3600.0))), "INTEGER")
            case _:
                assert_never(unit)

    def from_cohort(self, i: Inst, j: int) -> bool:
        """Whether the calendar key at j is the cohort date truncated, not the row's own date."""
        k = self.by[j]
        return k.kind == "cohort" or (k.kind == "date" and (bool(i.life) or self.m.is_anchor_fact(self.fact(i))))

    def filled(self) -> tuple[dt.date, dt.date] | None:
        """The days whose periods `fill` adds rows for by a date key: `period`, reaching `fill_to` (the periods a forecast
        fills) when that is later. Rows only: every measure still reads `period`, so its value is the one it has alone."""
        p, to = self.q.period, self.q.fill_to
        return p if p is None or to is None or to <= p[1] else (p[0], to)

    def filled_parts(self, span: tuple[dt.date, dt.date]) -> tuple[dt.date, dt.date]:
        """The days whose parts (month_of_year) `fill` adds rows for: those known by as_of; with a forecast every day its periods reach, as for a
        date key, and no value but the forecast there (late_row_t)."""
        return self.filled() or span if self.q.fill_to is not None else (span[0], min(span[1], self.as_of))

    def spine_t(self, g: str, beyond: bool = False, facts: Iterable[Fact | None | tuple[Fact, ...]] = ()) -> tuple[exp.Expr, bool] | None:
        """SELECT of the keys the answer adds to the rows of `g`: every period of `period` (of `cohort` for a cohort
        dimension) for a calendar dimension, every step of life found for every cohort found, where the cohort has lived
        it (`beyond`: every cohort that has lived the first step, also in the steps it has not lived, the cells a
        projection fills); crossed with the other keys found. A key of an axis: every value between the smallest and the
        largest found with the same other keys (axis_upto). None when nothing is added. The flag: the spine has rows
        even if g has none. `facts`: those of the measures that make the cells; a cell is lived once one of them has data
        for it (by its own last day of data, when before as_of). The declared values of the dimensions `fill` names are taken as found (listed.py)."""
        q, listed = self.q, listed_keys(self)
        if q.spine_keys is not None:           # a feature spine: its keys of the day, the request's one key (features_spine.py)
            body = t.subquery(q.spine_keys.query.copy(), "__sk")
            return t.select([t.alias(t.col("k0", "__sk", quoted=False), "k0", quoted=False)], body), True
        cal: dict[int, tuple[dt.date, dt.date]] = {}
        steps: list[int] = []
        rest: list[int] = []
        # an axis key next to another key of the row's time (a calendar key of its date, a step of life, another axis) is
        # not filled: an entity's day fixes its value there, and the values between those of other entities are no series
        # (thousands of empty hours)
        timed = [j for j, k in enumerate(self.by) if k.kind in ("date", "life", "axis", "part", "clock")]
        axes = {j: self.axis_bounds(self.by[j].name) for j in timed if self.by[j].kind == "axis"} if len(timed) == 1 else {}
        if self.curve_axis is not None and axes.get(self.curve_axis) is None:       # its steps are filled as those of a life, below
            axes = {}
        long: set[str | None] = set()                     # the dates (Key.of_date) with a key of too many periods: no key of theirs is filled
        for j, k in enumerate(self.by):
            span = self.filled() if k.kind == "date" else (q.cohort or q.period) if k.kind == "cohort" else None
            if k.kind == "part" and q.period and q.period[0] <= self.as_of:    # the values the days of `period` known by as_of have
                cal[j] = self.filled_parts(q.period)
                continue
            if k.kind == "clock":                      # ... and the hours of those days, with the other keys of their date or none of them
                if q.period and q.period[0] <= self.as_of:
                    cal[j] = (q.period[0], min(q.period[1], self.as_of))
                    if (n := self.clock_rows(cal[j])) > MAX_SPINE:
                        self.notes.append(Note("SPINE_TOO_LONG", f"{k.name}: {n:,} periods, more than {MAX_SPINE}: only the rows with data are shown"))
                        long.add(k.of_date)
                else:
                    rest.append(j)
                continue
            if span:
                days = _periods(k.grain, span, self.m.calendar)
                if len(days) > MAX_SPINE:
                    self.notes.append(Note("SPINE_TOO_LONG", f"{k.name}: {len(days)} periods, more than {MAX_SPINE}: only the rows with data are shown"))
                    long.add(k.of_date)
                cal[j] = span
            elif k.kind == "life" or j == self.curve_axis:
                steps.append(j)
            else:
                rest.append(j)
        for j in [j for j in cal if self.by[j].of_date in long]:
            del cal[j]
            rest.append(j)
        found = t.subquery(with_listed_t(self, g, listed), "gl") if listed else t.table(g)       # the rows found, the declared values among them
        out = [self.axis_upto_t(j, g, bounds, found) for j, bounds in axes.items()]
        flag = len(self.by) == 1 and bool(axes) and all(b is not None for b in axes.values())
        alone = bool(listed) and all(j in listed for j in rest)          # the declared values are rows whatever is found
        if listed and len(self.by) > 1:
            out.append(with_listed_t(self, g, listed))
        if not cal and not steps:
            out += [grid_t(self, g, listed)] if alone else []
            return (t.union(out), flag or alone) if out else None
        parts: list[exp.Expr] = []
        if rest:
            others = t.select([t.col(f"k{j}", quoted=False) for j in rest], found.copy(), distinct=True)
            parts.append(t.subquery(t.union([others, grid_t(self, g, {j: listed[j] for j in rest})]) if alone else others, "r"))
        parts += [t.subquery(self.axis_steps_t(j, g) if j == self.curve_axis else self.steps_upto_t(j, g), f"l{j}") for j in steps]
        # the calendar keys of one date (the row's own, the cohort's) are filled together: the periods a day is in
        dates = sorted(js for date in ("date", "cohort") if (js := [j for j in cal if self.by[j].of_date == date]))
        parts += [self.periods_t(js, cal[js[0]], f"c{js[0]}") for js in dates]
        of = {j: js[0] for js in dates for j in js}
        cols: list[exp.Expr] = [t.col(f"k{j}", "r" if j in rest else f"l{j}" if j in steps else f"c{of[j]}", quoted=False)
                                for j in range(len(self.by))]
        where: list[exp.Expr] = []
        if steps:                                  # a cell is there once its whole cohort has lived through it
            where = [*self.cell_lived_t(cols, beyond, facts, latest=True), *self.one_life_t(steps, cols), *[t.not_(t.is_null(t.fresh(cols[j]))) for j in steps],
                     *[a.sql_t(t.fresh(cols[j]), self.d) for name, a in q.on_axes for j in steps if name == self.by[j].name]]
        select = t.select([t.alias(c, f"k{j}", quoted=False) for j, c in enumerate(cols)], parts[0],
                          joins=[t.join(p, how="CROSS") for p in parts[1:]], where=t.and_(*where) if where else None)
        return t.union([select, *out]), ((not rest or alone) and not steps) or flag

    def axis_bounds(self, name: str) -> tuple[int, int] | None:
        """The values of a key of an axis that the request's filters on it bound on both sides (`between`, `gt` and `lt`,
        values listed), all of them at once: the spine fills them as it fills the periods of `period`. None when no
        filter bounds both sides, or when they hold more than MAX_SPINE values (a note: only those between the values
        found are filled)."""
        lows, highs = [], []
        for _, a in (x for x in self.q.on_axes if x[0] == name):
            if a.one_of is not None:
                lows.append(min(a.one_of))
                highs.append(max(a.one_of))
            lo, hi = a.between or (None, None)
            lows += [v for v in (lo, None if a.above is None else a.above + 1) if v is not None]
            highs += [v for v in (hi, None if a.below is None else a.below - 1) if v is not None]
        if not lows or not highs or max(lows) > min(highs):
            return None
        if min(highs) - max(lows) + 1 > MAX_SPINE:
            self.notes.append(Note("SPINE_TOO_LONG", f"{name}: {min(highs) - max(lows) + 1:,} values, more than {MAX_SPINE}: only those between the "
                                   "values found are filled"))
            return None
        return max(lows), min(highs)

    def axis_upto_t(self, j: int, g: str, bounds: tuple[int, int] | None, rows: exp.Expr) -> exp.Expr:
        """SELECT of the keys of `by` the spine adds for the key of an axis at j: for the other keys of each row of `g`,
        every whole number from the smallest to the largest value found with them (a week no entity has rows in,
        between others, is a row too: a series has no gaps, as Tableau's missing values of a range; at most MAX_SPINE
        values; `rows`: those of `g`, with the declared values of listed.py), and those the request's filters bound the key to on both sides (as `period` adds its months); only the
        values its filters keep."""
        d, k, keys = self.d, f"k{j}", [f"k{x}" for x in range(len(self.by))]
        others = [c for c in keys if c != k]
        found_cols = [*(t.col(c, quoted=False) for c in others),
                      t.alias(t.agg("min", t.col(k, quoted=False)), "__lo", quoted=False),
                      t.alias(t.agg("max", t.col(k, quoted=False)), "__hi", quoted=False)]
        found = t.select(found_cols, rows.copy(), where=t.not_(t.is_null(t.col(k, quoted=False))),
                         group_by=[t.col(c, quoted=False) for c in others] if others else ())
        widest = t.select([t.plus(t.minus(t.agg("max", t.col(k, quoted=False)), t.agg("min", t.col(k, quoted=False))), t.lit(1))], t.table(g))
        widest_scalar = t.scalar(widest)

        def cols_b() -> list[exp.Expr]:
            out_cols: list[exp.Expr] = []
            for c in keys:
                if c != k:
                    out_cols.append(t.col(c, "b", quoted=False))
                else:
                    out_cols.append(t.alias(t.cast(t.minus(t.plus(t.col("__lo", "b", quoted=False), t.col("n", "s", quoted=False)), t.lit(1)), "INTEGER"),
                                            c, quoted=False))
            return out_cols

        upto = t.func("least", t.func("coalesce", widest_scalar, t.lit(0)), t.lit(MAX_SPINE))
        parts: list[exp.Select] = [t.select(cols_b(), t.subquery(found, "b"),
                                             joins=[t.join(t.subquery(d.sequence_t(upto), "s"), how="CROSS")],
                                             where=t.compare(t.col("n", "s", quoted=False), "<=",
                                                             t.plus(t.minus(t.col("__hi", "b", quoted=False), t.col("__lo", "b", quoted=False)), t.lit(1))))]
        if bounds:
            lo, n = bounds[0] - 1, bounds[1] - bounds[0] + 1

            def cols_r() -> list[exp.Expr]:
                out_cols: list[exp.Expr] = []
                for c in keys:
                    if c != k:
                        out_cols.append(t.col(c, "r", quoted=False))
                    else:
                        out_cols.append(t.alias(t.cast(t.plus(t.lit(lo), t.col("n", "s", quoted=False)), "INTEGER"), c, quoted=False))
                return out_cols
            if others:
                source: exp.Expr = t.subquery(t.select([t.col(c, quoted=False) for c in others], rows.copy(), distinct=True), "r")
                parts.append(t.select(cols_r(), source, joins=[t.join(t.subquery(d.sequence_t(t.lit(n)), "s"), how="CROSS")]))
            else:
                parts.append(t.select(cols_r(), t.subquery(d.sequence_t(t.lit(n)), "s")))
        kept = [a.sql_t(t.col(k, "x", quoted=False), d) for name, a in self.q.on_axes if name == self.by[j].name]
        cols_x = [t.alias(t.col(c, "x", quoted=False), c, quoted=False) for c in keys]
        return t.select(cols_x, t.subquery(t.union(parts), "x"), where=t.and_(*kept) if kept else None)

    def periods_t(self, js: list[int], span: tuple[dt.date, dt.date], as_: str) -> exp.Expr:
        """Subquery: the periods `fill` adds for the calendar keys at `js`, keys of one date: every period of the key that a
        day of `span` is in; of several keys (month and week) every combination a day of it makes, no other."""
        if any(self.by[j].kind == "clock" for j in js):       # the hours of those days
            return t.subquery(self.clock_spine_t([(j, self.by[j].grain if self.by[j].kind == "date" else self.by[j].name) for j in js],
                                                 (span[0], min(span[1], self.as_of))), as_)
        if any(self.by[j].kind == "part" for j in js):        # day_of_week, alone or with the calendar keys of the row's date: the
            span = self.filled_parts(span)          # days known by as_of (no 0 for a day of the month not yet lived)
        if any(self.by[j].kind == "part" for j in js) or self.q.on_parts and self.by[js[0]].kind == "date":     # ... or only the days kept
            return t.subquery(spine_of_date_t(self.d, [(j, PART_OF[self.by[j].name] if self.by[j].kind == "part" else self.by[j].grain) for j in js], span,
                                              self.m.calendar, self.q.on_parts), as_)
        if len(js) == 1:
            return t.subquery(spine_days_t(self.d, js[0], _periods(self.by[js[0]].grain, span, self.m.calendar)), as_)
        return t.subquery(spine_together_t(self.d, [(j, self.by[j].grain) for j in js], span, self.m.calendar), as_)

    def one_life_t(self, steps: Sequence[int], cols: Sequence[Piece]) -> list[exp.Expr]:
        """SQL over the keys the spine makes: each two of the steps of life at `steps` have a day in common (the week 5 is in no month of life but the
        second, the month 3 in the second quarter): crossed, the others would be rows of 0 no life has."""
        out = []
        for i, j in combinations([j for j in steps if self.by[j].kind == "life"], 2):
            a, b = self.m.steps[self.by[i].name], self.m.steps[self.by[j].name]
            finer = min((s for s in (a, b) if isinstance(s, str)), key=lambda s: MONTHS_IN[s], default=None)
            start = next((cols[n] for n, k in enumerate(self.by) if finer and k.kind == "cohort" and _whole(k.grain, finer, self.m.calendar)), None)
            out += meet_t(a, cols[i], b, cols[j], start)
        return out

    def steps_upto_t(self, j: int, g: str) -> exp.Expr:
        """SELECT of the steps of life at j the spine fills: every step from the first up to the largest found in `g`, not
        only those found (a week no cohort has rows in, between others, is a row too); numbered steps up to MAX_SPINE
        (steps found beyond it are kept), brackets every bracket up to the largest found."""
        top = t.agg("max", t.col(f"k{j}", quoted=False))
        spec = self.m.steps[self.by[j].name]
        if not isinstance(spec, tuple):
            count = t.scalar(t.select([t.plus(top, t.lit(1))], t.table(g)))       # the steps up to the largest found: from 0
            n = self.tail_steps        # a tail: n steps more, none when nothing is found
            upto: exp.Expr = (t.plus(t.func("least", t.func("coalesce", count, t.lit(-n)), t.lit(MAX_SPINE)), t.lit(n)) if n
                              else t.func("least", t.func("coalesce", count, t.lit(0)), t.lit(MAX_SPINE)))
            first = t.select([t.col(f"k{j}", quoted=False)], t.table(g), where=t.not_(t.is_null(t.col(f"k{j}", quoted=False))))
            second = t.select([t.alias(t.minus(t.col("n", quoted=False), t.lit(1)), f"k{j}", quoted=False)], t.subquery(self.d.sequence_t(upto), "s"))
            return t.union([first, second])
        return self.d.values_upto_t([a for a, _ in spec], f"k{j}", t.scalar(t.select([top], t.table(g))))

    def old_enough(self, i: Inst) -> dt.date | None:
        """The last cohort day old enough for the instance's life window by as_of (as_of - b), as the answer's rows
        date it (a shift forward reads later cohorts: that day moved back); None without a life window."""
        if not i.life:
            return None
        old = self.as_of - dt.timedelta(days=lived_day(i.life))
        return self.moved_to(i, old) if self.later(i) else old

    def old_by(self, i: Inst, j: int, old: dt.date) -> dt.date:
        """The last cohort day old enough as the key at j reads it: a `cohort_` key of a shifted instance reads the rows'
        own cohorts, which the shift does not move (own_coh), so the day moves back by the shift (a week back: the
        cohorts whose anchor a week later is old enough); a calendar key reads the moved cohort dates, as `old` is."""
        return self.own_old(i, old) if self.by[j].kind == "cohort" else old

    def own_old(self, i: Inst, old: dt.date) -> dt.date:
        """The last cohort day old enough in the rows' own cohort dates (`cohort`, a `cohort_` key), as old_by."""
        if self.later(i):          # not after the last cohort old enough (as_of, of a day past it)
            limit = self.old_enough(i)
            return min(self.own_day(i, old), self.own_last(i) if limit is not None and old <= limit else self.as_of)
        if not self.keeps_cohort(i):
            return old
        assert i.shift is not None
        n, unit, cal, day = i.shift.n, i.shift.unit, self.m.calendar, dt.timedelta(days=1)
        return _move(old, n, unit, cal) if unit in FIXED else max(_move(old, n, unit, cal), _move(old + day, n, unit, cal) - day)

    def keeps_cohort(self, i: Inst) -> bool:
        """Whether the instance's `cohort_` keys read cohort dates a shift did not move (own_coh differs from coh): its
        rows are moved (not a state's) and they keep their own anchor, or each row is its own cohort (`life: false`)."""
        if not i.shift:
            return False
        if self.nest(i):      # an inner statement's rows: its own instances say it, but for the cohorts of another anchor (@anchor, @each)
            return i.anchor is not None and not self.m.measures[i.measure].nested
        return not self.state(i) and (self.role(i) != "entity" or self.moves_cohort(i))

    def old_by_t(self, i: Inst, j: int, last: exp.Expr) -> exp.Expr:
        """old_by of a day in SQL (`last`: the last cohort day old enough, by a fact's last day of data too)."""
        if self.by[j].kind == "cohort" and self.later(i):       # not after the end of the later period the row comes from
            return t.func("least", self.d.date_t(self.own_day(i, span[1])), self.own_last_t(i)) if (span := self.span(i)) else self.own_last_t(i)
        if self.by[j].kind != "cohort" or not self.keeps_cohort(i):
            return t.fresh(last)
        return self.moved_day_t(last, i, True)

    def complete_t(self, i: Inst) -> exp.Expr:
        """SQL over an answer row's keys (k<j>): whether every cohort day the row counts for the instance has lived its life
        window by as_of, as Amplitude and Mixpanel leave an asterisk off a cell: the row's last cohort day (the end of its
        cohort keys, of `period` and `cohort`, as_of) is not after the last one old enough. TRUE without a life window;
        FALSE when the row's cohorts reach past that day whatever its keys (no cohort key, `period` ending later); empty
        in a row without a cohort key's value."""
        old = self.old_enough(i)
        if old is None or not i.life:
            return t.lit(True)
        if self.later(i):
            return self.complete_later_t(i)
        own = self.q.cohort[1] if self.q.cohort and self.keeps_cohort(i) else None         # in the rows' own cohort dates, which the shift does not move
        end = min([s[1] for s in (self.span(i), self.q.cohort if own is None else None) if s] + [self.as_of])
        d, keys = self.d, self.cohort_keys(i)
        both = [d.period_last_t(start, x.key.grain) for x, start in self.told_together() if x.key.kind == "date" and x.of <= set(self.kept(i)) and x.of & set(keys)]
        if self.marked(i):     # old enough by the fact's own last day of data, read in the statement
            last = self.known_of_t(i, old, lived_day(i.life))
            terms = [t.compare(d.date_t(end), "<=", t.fresh(last)), *([t.compare(d.date_t(own), "<=", self.moved_day_t(last, i, True))] if own is not None else []),
                     *(t.compare(d.period_last_t(t.col(f"k{j}", quoted=False), self.by[j].grain), "<=", self.old_by_t(i, j, last)) for j in keys),
                     *(t.compare(e, "<=", t.fresh(last)) for e in both)]
            return t.paren(t.or_(*terms))
        if end <= old or (own is not None and own <= self.own_old(i, old)):
            return t.lit(True)
        ends = [t.compare(d.period_last_t(t.col(f"k{j}", quoted=False), self.by[j].grain), "<=", d.date_t(self.old_by(i, j, old))) for j in keys]     # a retail month: 4 to 6 weeks
        ends += [t.compare(e, "<=", d.date_t(old)) for e in both]
        return t.paren(t.or_(*ends)) if ends else t.lit(False)

    def partly_lived(self, live: list[Inst]) -> dict[Note, list[Inst]]:
        """A note for every life window whose answer has a row only part of whose cohort has lived it (a marketplace: the June
        cohort's arpu@D90 as of 31 August counts 495 of its 5,940 customers): the row of the cohort period that holds the
        last day old enough, or the whole answer when `period` (`cohort`) reaches past that day and no cohort key splits it.
        The value is kept, as Amplitude and Mixpanel show such a cell with an asterisk; complete(x) marks the rows. Returns the notes, each with the
        instances it speaks of."""
        out: dict[Note, list[Inst]] = {}
        q, said, marked = self.q, dict[str, list[Inst]](), dict[str, list[Inst]]()
        for i in live:
            old = self.old_enough(i)
            if old is None or not i.life or i.windowed or (not self.nest(i) and self.missing(i)[1]):
                continue
            if not self.nest(i) and self.knows(i):       # the last cohort day old enough is read in the statement: no row to name
                marked.setdefault(self.fact(i).name, []).append(i)
                continue
            later = self.later(i)       # shifted forward: `cohort` and as_of as the answer's rows date them
            cohort = (self.moved_to(i, q.cohort[0]), self.moved_to(i, q.cohort[1])) if later and q.cohort else q.cohort
            spans = [s for s in (self.span(i), cohort) if s]
            end = min([s[1] for s in spans] + [self.moved_to(i, self.as_of) if later else self.as_of])
            if old >= end or any(old < s[0] for s in spans):        # every cohort old enough, or none: AFTER_AS_OF says so
                continue
            keys = self.cohort_keys(i)
            cal = self.m.calendar
            olds = {j: self.old_by(i, j, old) for j in keys}       # a cohort_ key of a shifted instance: its own cohort days
            rows = [f"{_start(self.by[j].grain, olds[j], cal)} of {self.by[j].name}" for j in keys
                    if olds[j] < min(_next_start(olds[j], self.by[j].grain, cal) - dt.timedelta(days=1), self.old_by(i, j, end))]
            if not rows and (keys or not spans):     # no row of a cohort key holds that day; without one nor `period`, the
                continue                             # cohorts are every one up to as_of, by definition only those old enough
            where = f"in the row {', '.join(rows)}" if rows else f"in every row ({'`period`' if self.span(i) else '`cohort`'} ends on {end})"
            upto = ", ".join(dict.fromkeys(str(olds[j]) for j in keys if f"{_start(self.by[j].grain, olds[j], cal)} of {self.by[j].name}" in rows)) or str(old)
            own = f"{_show(i)}: " if upto != str(old) else ""     # its own cohorts, a shift back: said apart
            dated = f", moved forward to {self.own_last(i)}" if later and upto != str(self.own_last(i)) else ""
            said.setdefault(f"{own}{life_name(i.life)} {where} counts the cohort days up to {upto}{dated}", []).append(i)
        if said:
            shown = list(dict.fromkeys(_show(i) for insts in said.values() for i in insts))
            parts = [p.removeprefix(f"{shown[0]}: ") for p in said] if len(shown) == 1 else list(said)     # one instance: named once
            entity = self.m.entity
            since = f" of the life of {entity.name}, counted from {entity.anchor}," if entity and entity.anchor and all(i.anchor is None for i in chain(*said.values())) else ""
            out[Partly("PARTLY_LIVED", f"not finished: {'; '.join(parts)}, the only ones that have lived the days{since} by as_of ({self.as_of}): do not read a "
                                   f"change against other rows as a rise or a fall ({', '.join(shown)}); complete(...) in a formula marks such rows")] = [i for insts in said.values() for i in insts]
        for fact, insts in marked.items():
            out[Note("PARTLY_LIVED", f"{', '.join(dict.fromkeys(_show(i) for i in insts))}: a row whose cohorts have not all lived the "
                                   f"life window by as_of ({self.as_of}) or by the last day of data of {fact}, the earlier, counts only those that "
                                   f"have: complete(...) in a formula marks such rows")] = insts
        if hourly := [i for i in live if i.life and i.life.hours is not None and self.events_off_the_day(i.anchor)]:
            out[Note("PARTLY_LIVED", f"{', '.join(dict.fromkeys(_show(i) for i in hourly))}: the time of an event is another column than its date, and an event "
                                   f"whose hours after that time are not over by as_of ({self.as_of}) is not counted, though its date may be old enough")] = hourly
        self.notes.extend(out)
        return out

    def lifecycle_refused(self, i: Inst) -> str | None:
        """Why the instance cannot read a lifecycle key (in `by` or in a filter): a fact of intervals (who was active in a
        period is a question of rows on dates, not of what holds on days; not built); None when it can."""
        keys = [self.by[j].name for j in self.stage_keys(i) if self.by[j].name.startswith(LIFECYCLE)]
        keys += [f"{LIFECYCLE}{g}" for g, _ in self.q.on_lifecycles if f"{LIFECYCLE}{g}" not in keys]
        if keys and self.fact(i).interval:
            return f"a fact of intervals ({self.fact(i).name}) is not broken down by {keys[0]} (not built: activity in a period is a row of a fact on a date in it)"
        return self.lifecycle_refused(i.trim[1]) if i.trim else None       # outliers ranked by a state in each lifecycle row

    def keys_refused(self, i: Inst) -> str | None:
        """Why the instance cannot be broken down by the request's keys of life or of an axis (not built yet); None when it can."""
        q = self.q
        if why := self.axis_refused(i):            # a state by an axis key, under a filter on one (axis_states.py)
            return why
        if i.window and self.life_keys(i):
            return f"a window over dates does not go with a breakdown by {', '.join(q.by[j] for j in self.life_keys(i))} yet"
        return self.clock_refused(i) or self.parts_refused(i)

    def lifecycle_t(self, f: Fact, anchor: Piece) -> tuple[list[exp.Alias], list[str], list[exp.Join]]:
        """The columns of a fact's rows for the lifecycle keys of the breakdown (lifecycle_month: PostHog's lifecycle), and
        the joins they read: a row is new in the period of its entity's anchor, returning when the entity has a row of the
        fact in the period before (any row of the fact's table up to as_of: the request's filters do not change who was
        active, as `previous` reads the whole table), resurrecting when it has none there; none before the anchor or
        without an entity. (columns, their names, the joins.)"""
        grains = list(dict.fromkeys([*(k.grain for k in self.by if k.kind == "stage" and k.name.startswith(LIFECYCLE)),
                                     *(g for g, _ in self.q.on_lifecycles)]))
        if not grains:
            return [], [], []
        d, tbl = self.d, f.table
        names = [f'"__lc_{g}"' for g in grains]
        if not f.entity:
            cols: list[exp.Alias] = [t.alias(t.cast(exp.Null(), "VARCHAR"), f"__lc_{g}") for g in grains]
            return cols, names, []
        day = d.as_date_t(f.start(tbl))
        cols = []
        joins: list[exp.Join] = []
        end = self.as_of + dt.timedelta(days=1)
        dormant = self.dormant_markers(f)
        for g in grains:
            seen_cols: list[exp.Expr] = [t.alias(t.col(f.entity, "__a", quoted=False), "__k", quoted=False),
                                         t.alias(d.trunc_t(g, d.as_date_t(f.start("__a"))), "__p", quoted=False)]
            seen = t.select(seen_cols, self.rel_t(tbl, "__a"),
                            where=t.compare(t.piece(f.start("__a")), "<", d.date_t(end)), distinct=True)
            alias = f"__lc_{g}"
            on = t.and_(
                t.compare(t.col("__k", alias, quoted=False), "=", t.col(f.entity, tbl, quoted=False)),
                t.compare(t.col("__p", alias, quoted=False), "=", d.shift_t(d.trunc_t(g, t.fresh(day)), -1, g)),
            )
            joins.append(t.join(self.lookup_t(seen, alias), on, "LEFT"))
            branch: list[tuple[exp.Expr, exp.Expr]] = []         # a row of a dormant entity first (the union of the fact's rows)
            if g in dormant:
                branch.append((t.not_(t.is_null(t.col(f"__dm_{g}", tbl))), t.lit(DORMANT)))
            branch += [
                (t.or_(t.is_null(t.fresh(anchor)), t.compare(t.fresh(day), "<", t.fresh(anchor))), exp.Null()),
                (t.compare(d.trunc_t(g, t.fresh(day)), "=", d.trunc_t(g, t.fresh(anchor))), t.lit("new")),
                (t.not_(t.is_null(t.col("__k", alias, quoted=False))), t.lit("returning")),
            ]
            cols.append(t.alias(t.case(branch, t.lit("resurrecting")), alias))
        return cols, names, joins

    def lifecycle_key_t(self, i: Inst, name: str) -> exp.Expr:
        """The lifecycle key `name` (lifecycle_month) on a row of the instance: none without a cohort (a row before its
        anchor or without one), the fact's column (lifecycle_t) else: new, returning, resurrecting, or dormant for a row
        of a dormant entity."""
        return t.case([(t.not_(t.is_null(self.coh_t(i))), t.col(f"__lc_{name[len(LIFECYCLE):]}"))])

    def late_for_t(self, i: Inst, row_alias: str, kept: Collection[int] | None = None) -> Late | None:
        """late_row_t for one measure: of a fact dated ahead (a plan), known after as_of, the rows a forecast adds past `period` alone."""
        if not self.ahead(i):
            return self.late_row_t(row_alias, kept)
        return self.late_row_t(row_alias, kept, self.q.period[1]) if self.span(i) and self.q.period and self.filled() != self.q.period else None

    def late_row_t(self, row_alias: str, kept: Collection[int] | None = None, known: dt.date | None = None) -> Late | None:
        """The rows of `t` whose date or cohort key (the day of an hour) starts after as_of: nothing is known about them yet, so a sum or a
        count without rows there is empty, not 0, whether `fill` added the row or another measure's rows made it (DAX
        shows a future month blank; decided 7 Dec 2026, and 11 Dec 2026 for a request without `period`
        too: one rule). None without such keys. `kept`: the positions of the keys to judge by, those of a measure read by fewer (`@total(region)`
        beside a plan: the month is its own still). `known`: the last day known, as_of when not given."""
        known = known or self.as_of
        keys = [(j, k) for j, k in enumerate(self.by) if k.kind in ("date", "cohort", "clock") and (kept is None or j in kept)]
        if not keys:
            return None
        spans = [self.filled() if k.kind == "date" else self.q.period if k.kind == "clock" else self.q.cohort or self.q.period for _, k in keys]
        # the rows a forecast adds past `period` are no days counted: empty there too, before as_of or after
        last = {j: min(known, self.q.period[1]) if k.kind == "date" and self.q.period and self.filled() != self.q.period else known for j, k in keys}
        past = [k.kind for (j, k), span in zip(keys, spans) if span and _next_start(last[j], k.grain, self.m.calendar) <= span[1]]
        told = [(x.key, day) for x, day in self.told_together(row_alias) if x.key.kind == "date" and (kept is None or x.of <= set(kept))]       # a year and a number of a month: the month
        ends, span = min(known, self.q.period[1]) if self.q.period and self.filled() != self.q.period else known, self.filled()
        two = any(span and _next_start(ends, k.grain, self.m.calendar) <= span[1] for k, _ in told)
        # an hour after as_of is not added, nor the other keys of its date: a plan's row may be there
        filled = any(kind == "cohort" or not any(k.kind == "clock" for k in self.by) for kind in past) or (two and self.q.fill_to is not None)      # by a part `fill` ends at as_of (filled_parts)
        starts = [(self.key_day_t(j, t.col(f"k{j}", row_alias, quoted=False)), last[j]) for j, _ in keys]
        starts += [(day, ends) for _, day in told]
        test = t.or_(*(t.compare(day, ">", self.d.date_t(end)) for day, end in starts))
        return Late(test, bool(past) or not all(spans) or self.lifted or two, filled)     # `period` ends no rows where every measure lifts it

    def lived_t(self, i: Inst) -> exp.Expr:
        """A row counts only in a cell its whole cohort has lived through by as_of: the last cohort day of the row's cohort
        keys (and of `period`, `cohort`, `as_of`) plus the last day of its step of life is not after as_of. The cohort keys
        of the answer the instance leaves out (@total(cohort_month)) too: each row is judged in the cell of its own cohort,
        so the cohorts together are the sum of those that have lived the step, not 0 until the youngest has."""
        known, last = self.known_t(self.fact(i)), self.cell_end_t(i)       # as of the fact's own last day of data, when before
        # a row in no bracket has no step: NULL, and the condition keeps none of them
        terms = [self.step_lived_t(j, e, known, last) for j, e in self.keys_t(i) if j in self.life_keys(i)]
        return t.and_(*terms) if terms else t.piece("")

    def cell_end_t(self, i: Inst, left: bool = True) -> exp.Expr:
        """SQL on a row: the last cohort day of its cell. Shifted forward, the later cohorts' own (later.py): the end of
        `period` and of a calendar key read from the cohort date, moved forward."""
        d, q, later = self.d, self.q, self.later(i)
        span = None if i.window else self.span(i)
        ends = [*([self.own_day(i, span[1]) if later else span[1]] if span else []), *([q.cohort[1]] if q.cohort else []), self.as_of]
        last = self.known_t(self.fact(i), min(ends))
        for j, e in self.keys_t(i):
            if self.from_cohort(i, j):
                day = d.period_last_t(e, self.by[j].grain)
                last = t.func("least", self.moved_day_t(day, i, True) if later and self.by[j].kind != "cohort" else day, last)
        for k in self.left_cohorts(self.kept(i)) if left else ():
            last = t.func("least", d.period_last_t(d.trunc_t(k.grain, self.own_coh_t(i)), k.grain), last)
        return last

    def left_cohorts(self, kept: Sequence[int]) -> list[Key]:
        """The cohort keys of the answer that a measure broken down by the keys at `kept` leaves out: of this statement's
        `by`, and of the statements around it (Query.cells)."""
        return [*(k for j, k in enumerate(self.by) if k.kind == "cohort" and j not in kept), *(inner_key(self.m, n) for n in self.q.cells)]

    def step_lived_t(self, j: int, k: Piece, known: Piece, last: Piece) -> exp.Expr:
        """SQL: the cohort whose last day is `last` has lived step k of the step of life at j by the day `known`: `last` plus
        the step's last day of life (of steps of n days n k + n - 1; a bracket's last day, an open one's first) is not after it."""
        d, spec = self.d, self.m.steps[self.by[j].name]
        if isinstance(spec, str):
            return step_lived_t(d, spec, k, known, last)
        s = (t.plus(t.times(t.paren(k), t.lit(spec)), t.lit(spec - 1)) if isinstance(spec, int)
             else t.case_of(k, [(t.lit(a), t.lit(a if b is None else b)) for a, b in spec]))
        return t.compare(s, "<=", d.days_t(t.fresh(known), t.fresh(last)))

    def step_key_t(self, j: int, own: bool = False) -> exp.Expr:
        """SQL: the step of life a row falls in, from 0: ⌊days since the anchor / size⌋, or by the periods of the calendar
        (calendar_steps.py); for brackets of days, the first day of the bracket that holds the row's day of life (none: in
        no bracket). `own`: by the row's own dates, before a shift moved them."""
        spec = self.m.steps[self.by[j].name]
        date, anchor = ("__date0", "__anchor0") if own else ("__date", "__anchor")
        if isinstance(spec, str):
            return step_t(spec, t.col(date, quoted=False), t.col(anchor, quoted=False))

        def days() -> exp.Expr:
            return self.d.days_t(t.col(date, quoted=False), t.col(anchor, quoted=False))
        if isinstance(spec, int):
            return t.cast(t.func("floor", t.div(days(), t.lit(spec))), "INTEGER")
        when_then: list[tuple[exp.Expr, exp.Expr]] = []
        for a, b in spec:
            cond = t.compare(days(), ">=", t.lit(a))
            if b is not None:
                cond = t.and_(cond, t.compare(days(), "<=", t.lit(b)))
            when_then.append((cond, t.lit(a)))
        return t.case(when_then)
