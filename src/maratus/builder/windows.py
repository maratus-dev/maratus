"""Windows over dates (last(n, unit), to_date): the rows of each answer row's window."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlglot import exp

from .. import sqltree as t
from ..dates import MAX_SPINE, _end, _periods
from ..model import (
    FIXED,
    GRAIN_OF,
    Unit,
)
from ..resolve import Inst
from ..savings import saves
from ..sqltree import Piece
from .core import _Core
from .rollups import grand_mean_t
from .sql import DAILY, REAGG, agg_t, count_to_t, spine_days_t, spine_together_t

OF_MONTHS: tuple[Unit, ...] = ("month", "quarter", "year", "fiscal_quarter", "fiscal_year")        # periods made of whole months


def _token(s: str) -> tuple[str, bool]:
    """A name written in SQL text as a column or alias: (its name, quoted)."""
    if len(s) > 1 and s[0] == s[-1] == '"':
        return s[1:-1], True
    return s, False


def _as(x: Piece, token: str) -> exp.Alias:
    n, quoted = _token(token)
    return t.alias(x, n, quoted=quoted)


def _col(token: str, table: str | None = None) -> exp.Column:
    n, quoted = _token(token)
    return t.col(n, table, quoted=quoted)


class _Windows(_Core):
    """Windows over dates (last(n, unit), to_date): the rows of each answer row's window."""

    def last_start_t(self, end: Piece, n: int, unit: Unit) -> exp.Expr:
        d = self.d
        start = d.shift_t(d.shift_t(t.fresh(end), -n, unit), 1, "day")
        if unit in FIXED:
            return start
        return t.func("greatest", start, d.shift_t(d.shift_t(t.fresh(end), 1, "day"), -n, unit))

    def window_days(self, i: Inst) -> tuple[exp.Expr | None, exp.Expr, bool]:
        """The first (None: no limit) and the last day of the window of an answer row w, and whether they are the rows' own days: by months, a shift
        reads the window back on the dates the rows have before it moves them."""
        d = self.d
        kind, n, unit = i.window or ("", None, None)
        cal = self.window_ends(i)
        cap = self.last_read_t(i, self.window_cap(i))   # by the fact's own last day of data too

        def cap_t() -> exp.Expr:
            return t.fresh(cap)

        end = cap_t()
        for j in cal:              # the last day of the row's period
            end = t.func("least", d.period_last_t(t.col(f"k{j}", "w", quoted=False), self.by[j].grain), end)
        # a state is not moved: its days are read shifted (moved_day), its rows dated by the day of the answer's calendar
        read = i.shift if i.shift and i.shift.unit not in FIXED and not self.state(i) else None
        if read:           # moved by months, the rows of 30 and 31 October meet on 30 November: the window is read back on the
            m, by = read.n, read.unit    # rows' own dates instead, ending on the day the shift reads (30 November: 31 October)
            end = t.func("greatest", d.shift_t(t.fresh(end), m, by),
                         d.shift_t(d.shift_t(d.shift_t(t.fresh(end), 1, "day"), m, by), -1, "day"))
            if self.later(i):      # moved forward, not after the last day known (28 February a month ahead is not 31 March on the 30th)
                end = t.func("least", end, self.own_last_t(i))
        if unit is None:
            start: exp.Expr | None = None
        elif kind == "last":
            start = self.last_start_t(t.fresh(end), int(n or 0), unit)
        else:
            start = d.trunc_t(unit, t.fresh(end))
        return start, end, read is not None

    def window_frame(self, i: Inst) -> tuple[list[int], list[tuple[int, exp.Expr]], exp.Expr, exp.Expr]:
        """(positions of the calendar keys, the other keys, the condition that puts a row r in the window of an answer row
        w, the date of r it reads): over a life window the cohort date, as `period` picks cohort days for it."""
        d = self.d
        cal = self.window_ends(i)
        other = [(j, e) for j, e in self.keys_t(i) if j not in cal]
        cap = self.last_read_t(i, self.window_cap(i))

        def cap_t() -> exp.Expr:
            return t.fresh(cap)
        start, end, read = self.window_days(i)
        if self.state(i) and self.on(i) == "closing":      # a state read on one day ranks a trim on the window's last day: never
            cond = t.compare(t.col("__t", "r", quoted=False), "=", end)     # added up over its days (the closing balance of DAX's DATESYTD)
        else:
            cond = t.compare(t.col("__t", "r", quoted=False), "<=", end)
            if start is not None:
                cond = t.and_(cond, t.compare(t.col("__t", "r", quoted=False), ">=", start))
        for j in cal:     # a row that starts after as_of or the period has no window
            cond = t.and_(cond, t.compare(t.col(f"k{j}", "w", quoted=False), "<=", cap_t()))
        if (self.q.frame is not None or self.ending) and (span := self.span(i)):    # ... nor has any when `period` starts after the last day
            cond = t.and_(cond, t.compare(d.date_t(span[0]), "<=", cap_t()))     # read: no row, no group of a nested measure comes of it (calcs._reach)
        if read:
            read_date = self.own_coh_t(i) if i.life else t.col("__date0", quoted=False)
        else:
            read_date = self.coh_t(i) if i.life else t.col("__date", quoted=False)
        return cal, other, cond, read_date

    def step_day_t(self, i: Inst, cal: list[int]) -> exp.Expr:
        """The day a row r stands for among the windows of the instance: its own (`__t`) or, where every window starts and ends with a month, the first of
        its month, so that a month of rows is one before it meets the windows. The one window that ends inside a month is the last, on the last day read
        (`cap`): the days it takes of the month it starts in, and those after the cap, stand apart."""
        own = t.col("__t", "r", quoted=False)
        kind, n, unit = i.window or ("", None, None)
        if not saves("months_first") or not cal or self.state(i) or self.marked(i) or any(self.by[j].grain not in OF_MONTHS for j in cal) or (unit is not None and unit not in OF_MONTHS) or (
                i.shift and i.shift.unit not in FIXED):
            return own
        d, cap = self.d, self.window_cap(i)
        month = d.trunc_t("month", own)
        if (cap + dt.timedelta(days=1)).day == 1:
            return month
        steps = [(t.compare(t.fresh(own), ">", d.date_t(cap)), t.fresh(own))]
        if kind == "last" and unit is not None:
            start = self.last_start_t(d.date_t(cap), int(n or 0), unit)
            steps.append((t.compare(t.fresh(own), ">=", start), t.func("greatest", t.fresh(month), t.fresh(start))))
        return t.case(steps, month)

    def window_ends(self, i: Inst) -> list[int]:
        """Positions of the calendar keys whose periods the instance's windows end in: its calendar keys; among the groups
        of a nested measure (Query.frame), those of the answer's rows only, not the periods `per` groups by."""
        frame = self.q.frame
        return self.calendar(i) if frame is None else [j for j in self.calendar(i) if j in frame[1]]

    def first_end(self, i: Inst, first: dt.date, last: dt.date) -> dt.date:
        """The earliest day a window of the instance ends on in the rows of the days `first` to `last`: every row holds one of them, so its window ends with
        the period that holds the first at the earliest (a year's row: 31 December), and without a calendar key on the last. Where the data say the last day
        known (a `watermark`), it may be any day."""
        keys, fact = [self.by[j] for j in self.window_ends(i)], self.fact(i)
        last = min(last, self.mark_day(fact) or last)
        if self.state(i) or fact.watermark is not None or any(k.kind != "date" or k.grain is None for k in keys):
            return min(first, last)
        return min([last, *(_end(k.grain, first, self.m.calendar) for k in keys if k.grain is not None)])

    def window_rows(self, i: Inst, values: Sequence[tuple[Piece, str]], cal: list[int], other: list[tuple[int, exp.Expr]],
                    cond: Piece, t_: Piece) -> exp.Subquery:
        """FROM-clause: the instance's rows r (other keys, __t, `values` as (expression, name)) in the windows of the
        answer's calendar keys w; the condition follows (" WHERE ...")."""
        rows: list[exp.Expr] = [*(_as(e, f"k{j}") for j, e in other), _as(t_, "__t"), *(_as(e, nm) for e, nm in values)]
        conds = self.conds_t(i)
        select = t.select(rows, self.source_t(i, self.fact(i).table), where=t.and_(*conds) if conds else None)
        return t.subquery(select, "r")

    def window_keys(self, i: Inst, cal: list[int]) -> exp.Expr:
        """The calendar keys of the answer's rows, whose windows are read: the small side, on the right (ClickHouse keeps it in memory).
        Of a part that makes rows itself, the periods its windows can end in (window_ends.py): the rows are not known yet.
        On a database that inlines every CTE (ClickHouse), the calendar keys are not read from g: windows reading the
        answer's rows, which read every part again, made a statement ClickHouse took 20 s to plan (or refused, error 572).
        Several keys of the date (day and month) are the pairs a day of `period` makes (_spine_together; 14 Dec 2026:
        four windows by day and month read g four times, error 572 again).
        With `period`, of an instance that follows it, they are its periods (an answer row's date is in it, or empty: no
        window), written out; without it, or of an instance that ignores it,
        the periods from the first one a row of the instance can be in the window of, up to the last day read
        (keys_from_rows; 14 Dec 2026: such a window was 0 or empty on ClickHouse in the rows past `period` that a forecast
        or another measure makes). Not elsewhere: DuckDB computes g once, and the days written out took it 10 % longer by day over
        three months."""
        if not cal:
            return t.subquery(t.select([t.alias(t.lit(1), "__one", quoted=False)]), "w")
        if self.drill_w is not None:      # a drill's one answer row: its window (drill_window.py)
            return self.drill_w.copy()
        if self.ending:
            return t.subquery(self.ends_t(i, cal), "w")
        span = self.span(i)
        if self.d.inlines and span and len(cal) > 1 and all(len(_periods(self.by[j].grain, span, self.m.calendar)) <= MAX_SPINE for j in cal):
            return t.subquery(spine_together_t(self.d, [(j, self.by[j].grain) for j in cal], span, self.m.calendar), "w")     # day and month: the pairs a day makes
        if self.d.inlines and len(cal) == 1:
            if span and len(days := _periods(self.by[cal[0]].grain, span, self.m.calendar)) <= MAX_SPINE:
                return t.subquery(spine_days_t(self.d, cal[0], days), "w")
            if self.by[cal[0]].grain in GRAIN_OF:        # a plain period (not fiscal, not retail): generated
                return t.subquery(self.keys_from_rows(i, cal[0]), "w")
        rows = "g" if self.q.frame is None else self.q.frame[0]        # the groups of a nested measure: the answer's rows around it
        cols = [t.alias(t.col(f"k{j}", rows, quoted=False), f"k{j}", quoted=False) for j in cal]
        return t.subquery(t.select(cols, t.table(rows), distinct=True), "w")

    def keys_from_rows(self, i: Inst, j: int) -> exp.Select:
        """Subquery: the periods of the calendar key k{j} from the one of the instance's earliest row up to the last day
        its windows read. A window holds rows up to its row's last day, so an earlier period's window is empty, as is the
        window of a period that is no row of the answer's: its values are not joined to any row. The earliest date of the
        fact's table bounds its rows' from below, and is read without the joins of the fact's CTE (inlined again at each
        reference); rows dated otherwise (cohort days, moved by a shift, a rollup's, a state's) are read as the window reads
        them. Rows read back by months (a shift) are in the windows of periods `m` months away: the first period is moved
        back by as much, and one more."""
        d, grain, f = self.d, self.by[j].grain, self.fact(i)
        if i.life or i.shift or i in self.rolled or self.state(i):
            first: exp.Expr = t.func("min", t.col("__t", "r", quoted=False))
            if i.shift and i.shift.unit not in ("day", "week"):
                first = d.shift_t(d.shift_t(first, -i.shift.n, i.shift.unit), -1, grain)
            rows: Piece = self.window_rows(i, [], [], [], "", self.window_frame(i)[3])
        else:
            first, rows = t.func("min", d.as_date_t(f.start(f.table))), self.rel_t(f.table, f.table)
        months = {"month": 1, "quarter": 3, "year": 12}.get(grain)

        def key() -> exp.Expr:
            part: exp.Expr
            if months:
                part = t.interval_expr(t.times(t.col("n", "x", quoted=False), t.lit(months)), "MONTH")
            else:
                part = t.times(t.lit(7 if grain == "week" else 1), t.col("n", "x", quoted=False))
            return t.cast(t.plus(t.col("lo", "b", quoted=False), part), "DATE")

        most = {"day": 1, "week": 7, "month": 28, "quarter": 89, "year": 365}[grain]       # the fewest days a period has
        digits = {"day": 5, "week": 4, "month": 4}.get(grain, 3)       # periods enough for 270 years and more
        numbers = d.numbers_t(digits) or count_to_t(digits)
        inner = t.select([t.alias(d.trunc_t(grain, first), "lo", quoted=False)], rows)
        low = t.col("lo", "b", quoted=False)
        where = t.compare(t.col("n", "x", quoted=False), "<=",
                          t.div(d.days_t(d.date_t(self.window_cap(i)), low), t.lit(most)))
        return t.select([t.alias(key(), f"k{j}", quoted=False)], t.subquery(numbers, "x"),
                        joins=[t.join(t.subquery(inner, "b"), how="CROSS")], where=where)

    def windowed_rows_t(self, i: Inst, values: Sequence[tuple[Piece, str]], key: exp.Column | None = None) -> exp.Select:
        """Subquery: every (answer row's calendar keys, row of the instance in its window): the keys k{j} of the instance,
        __entity, `values` (expression, name) and, when a trim ranks something else (`key`, the value of its `per`), __unit."""
        cal, other, cond, t_ = self.window_frame(i)
        unit: list[tuple[Piece, str]] = [] if key is None or key.name == "__entity" else [(key, "__unit")]
        vals: list[tuple[Piece, str]] = [(_col("__entity"), "__entity"), *unit, *values]
        r = self.window_rows(i, vals, cal, other, cond, t_)
        cols: list[exp.Expr] = [*(_as(t.col(f"k{j}", "w", quoted=False), f"k{j}") for j in cal),
                                *(_as(t.col(f"k{j}", "r", quoted=False), f"k{j}") for j, _ in other),
                                _as(t.col("__entity", "r", quoted=False), "__entity"),
                                *(_as(_col(nm, "r"), nm) for _, nm in [*unit, *values])]
        return t.select(cols, r, joins=[t.join(self.window_keys(i, cal), how="CROSS")], where=cond)

    def trimmed_rows_t(self, i: Inst, values: Sequence[tuple[Piece, str]], kept: list[str], outliers: tuple[str, Inst], entity: bool = False) -> exp.Select:
        """Subquery: the rows of each answer row's window (windowed_rows, with `values`), that window's outliers left out
        (a cap: the `kept` values scaled down to the threshold); the keys k{j}, with `entity` __entity, __per (of a nested
        measure), the `kept` values."""
        x, rank = outliers
        cal, other, _, _ = self.window_frame(i)
        names = [*(f"k{j}" for j in cal), *(f"k{j}" for j, _ in other)]
        capped = self.m.modifiers[i.trim[0]].kind == "cap" if i.trim else False
        rs = [j for j in sorted([*cal, *(j for j, _ in other)]) if j in self.kept(rank)]
        key = self.trim_key_t(i.trim[0]) if i.trim else None
        terms: list[exp.Expr] = []
        if sk := self.same_keys_t("x", "y", rs, keyed=True):
            terms.append(sk)
        terms.append(t.compare(t.col("__entity", "x", quoted=False), "=",
                               t.col("__entity" if key is None or key.name == "__entity" else "__unit", "y", quoted=False)))
        on = t.and_(*terms)
        keep: list[exp.Expr] = [*(_as(_col(nm, "y"), nm) for nm in names),
                                *([_as(t.col("__entity", "y", quoted=False), "__entity")] if entity else []),
                                *([_as(t.col("__per", "y", quoted=False), "__per")] if any(nm == "__per" for _, nm in values) else []),
                                *(_as(t.times(_col(v, "y"), t.func("coalesce", t.col("__f", "x", quoted=False), t.lit(1))), v)
                                  if capped else _as(_col(v, "y"), v) for v in kept)]
        select = t.select(keep, t.subquery(self.windowed_rows_t(i, values, key), "y"),
                          joins=[t.join(t.table(x, "x"), on, "LEFT")],
                          where=None if capped else t.is_null(t.col("__hit", "x", quoted=False)))
        return select

    def window_part_t(self, name: str, i: Inst, members: list[Inst], insts: dict[Inst, str],
                      outliers: tuple[str, Inst] | None = None) -> tuple[exp.CTE, list[int]]:
        """A part whose rows are the answer's calendar keys: for each, the instance's rows on the days of its window. With a
        trim, the outliers of each row's window (`outliers`: their CTE and the ranking instance) are left out, or capped."""
        d = self.d
        cal, other, cond, t_ = self.window_frame(i)
        has_per = i.per is not None
        per: exp.Expr | None = self.per_t(i) if has_per else None
        stats = {m: self.stats_of(m) for m in members}
        std = [m for m in members if self.rolled_stddev(m)]
        vals: list[tuple[Piece, str]] = [*([(per, "__per")] if per is not None else []),
                                         *((self.value_t(m), f'"v{insts[m]}"') for m in members),
                                         *((t.col(col), f'"{suf}{insts[m]}"') for m in members for col, suf in stats[m])]
        merged = False
        # a rollup's values are added up again (an average's sums too; a standard deviation merges its groups)
        aggs_of = {m: "sum" if self.m.measures[m.measure].agg == "avg" and m in self.rolled else "stddev" if m in std
                   else REAGG[a] if m in self.rolled else a for m in members for a in [str(self.m.measures[m.measure].agg)]}
        names = [*(f"k{j}" for j in cal), *(f"k{j}" for j, _ in other)]
        js = sorted([*cal, *(j for j, _ in other)])
        joins: list[exp.Join] = []
        where: exp.Expr | None = None
        if outliers:       # the rows in each row's window, then the window's outliers left out (a cap: scaled down to the threshold)
            from_: exp.Expr = t.subquery(self.trimmed_rows_t(i, vals, [f'"v{insts[m]}"' for m in members], outliers), "r")
            keys = [t.col(nm, "r", quoted=False) for nm in names]
            if self.m.modifiers[i.trim[0]].kind == "cap" if i.trim else False:     # a capped count is the sum of its rows' factors
                aggs_of = {m: "sum" for m in members}
        else:
            r = self.window_rows(i, vals, cal, other, cond, t_)
            if not has_per and not std and set(aggs_of.values()) <= set(DAILY):
                # rows of one day (of one month: step_day_t) are one row before they meet the window: a distinct value stays in the key, the rest is summed up
                # (a 30-day window then multiplies days, not events); of approximate counts, a sketch of the day's values where
                # the database adds sketches up: the window reads one row a day, not the day's values
                merged = d.sketches.merges and all("counts" in self.sketches_of(m) for m in members)
                day: list[tuple[exp.Expr, str]] = [*((t.col(f"k{j}", "r", quoted=False), f"k{j}") for j, _ in other),
                                                   (self.step_day_t(i, cal), "__t"),
                                                   *((t.col(f"v{insts[m]}", "r"), f'"v{insts[m]}"') for m in members if aggs_of[m] == "count_distinct" and not merged)]
                part = [_as(d.day_sketch_t(t.col(f"v{insts[m]}", "r")) if a == "count_distinct" else agg_t(a, t.col(f"v{insts[m]}", "r"), d), f'"v{insts[m]}"')
                        for m, a in aggs_of.items() if merged or a != "count_distinct"]
                part += [_as(t.agg("sum", t.col(f"{suf}{insts[m]}", "r")), f'"{suf}{insts[m]}"') for m in members for _, suf in stats[m]]
                group_by = [t.fresh(e) for e, _ in day]
                day_cols = [_as(e, alias) for e, alias in day] + part
                r = t.subquery(t.select(day_cols, r, group_by=group_by), "r")
                aggs_of = {m: DAILY[a] for m, a in aggs_of.items()}
            keys = [t.col(f"k{j}", "w", quoted=False) for j in cal] + [t.col(f"k{j}", "r", quoted=False) for j, _ in other]
            from_ = r
            joins = [t.join(self.window_keys(i, cal), how="CROSS")]
            where = cond
            if std:
                ordered = [*cal, *(j for j, _ in other)]
                window_cols: list[exp.Expr] = [*(_as(t.fresh(k), f"k{j}") for k, j in zip(keys, ordered)),
                                               *(_as(t.col(f"v{insts[m]}", "r"), f'"v{insts[m]}"') for m in members),
                                               *(_as(t.col(f"{suf}{insts[m]}", "r"), f'"{suf}{insts[m]}"') for m in members for _, suf in stats[m])]
                def partition() -> list[exp.Expr]:
                    return [t.fresh(k) for k in keys]
                for m in std:
                    inst = insts[m]
                    mg = grand_mean_t(t.col(f"n{inst}", "r"), t.col(f"v{inst}", "r"), partition)
                    window_cols.append(_as(mg, f'"__mg_{inst}"'))
                inner = t.select(window_cols, from_, joins=joins, where=where)
                from_ = t.subquery(inner, "r")
                joins, where = [], None
                keys = [t.col(f"k{j}", "r", quoted=False) for j in [*cal, *(j for j, _ in other)]]
        aggs: list[exp.Alias] = []
        for m in members:
            if m in self.rolled:
                qcol = t.col(f"q{insts[m]}", "r") if self.rolled_stddev(m) else None
                mgcol = t.col(f"__mg_{insts[m]}", "r") if self.rolled_stddev(m) else None
                value = self.reagg_t(m, t.col(f"v{insts[m]}", "r"), t.col(f"n{insts[m]}", "r"), qcol, mgcol)
            elif merged and aggs_of[m] == "count_distinct":
                value = d.merged_t(t.col(f"v{insts[m]}", "r"))
            else:
                value = agg_t(aggs_of[m], t.col(f"v{insts[m]}", "r"), d, self.sketches_of(m))
            aggs.append(t.alias(value, f"{insts[m]}"))
        if per is not None:
            group_by = [*(t.fresh(k) for k in keys), t.col("__per", "r", quoted=False)]
            inner_cols: list[exp.Expr] = [*(_as(k, nm) for k, nm in zip(keys, names)),
                                         _as(t.col("__per", "r", quoted=False), "__per"),
                                         *(t.alias(agg_t(aggs_of[m] if outliers else self.m.measures[m.measure].agg, t.col(f"v{insts[m]}", "r"), d, self.sketches_of(m)),
                                                   f"v{insts[m]}") for m in members)]
            inner = t.select(inner_cols, from_, joins=joins, where=where, group_by=group_by)
            from_ = t.subquery(inner, "r")
            joins, where = [], None
            keys = [t.col(nm, "r", quoted=False) for nm in names]
            aggs = [t.alias(agg_t(m.per[1], t.col(f"v{insts[m]}", "r"), d, self.sketches_of(m)), f"{insts[m]}") for m in members if m.per]
        group_cols = [t.fresh(k) for k in keys]
        cols = [*(_as(k, nm) for k, nm in zip(keys, names)), *aggs, _as(t.agg("count"), "__h")]   # __h: rows (sum: 0 or empty)
        select = t.select(cols, from_, joins=joins, where=where, group_by=group_cols)
        return t.cte(name, select), js
