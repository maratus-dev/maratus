"""Calendar keys finer than a day: `hour` and `minute` of `by` (docs/design/hours.md). The key of a row is the start of the
hour (of the minute) its time is in, on the clock on the wall, a timestamp. It is the row's day, the one `day` reads (moved
by a shift), at the hour of the row's `time`, the one `hour_of_day` reads: so the hours of a day add up to the day."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence

from sqlglot import exp

from .. import sqltree as t
from ..allowed import Allowed
from ..dialect import DuckDB
from ..model import CLOCK_MINUTES, CLOCK_OF, PART_OF, UNIT_OF, Calendar, Fact
from ..model.refs import IDENT
from ..model.zones import UTC, WEST, Turn, now_in, turns_of
from ..notes import Note
from ..resolve import Inst, _show
from ..sqltree import Piece
from .core import _Core
from .parts import date_key_t, date_key_values, part_sql_t, passes
from .sql import count_to_t

DAY = 24 * 60      # the minutes of a day on the clock on the wall
SHOWN = 3          # hours that come twice named in a note


def own_day(f: Fact) -> bool:
    """Whether the day of a row of the fact is that of its time: one column is both."""
    return f.time is None or f.time == f.date


def of_instants(f: Fact) -> bool:
    """Whether the fact's rows are at instants, whose clock on the wall skips an hour in spring and repeats one in autumn."""
    return bool(f.zoned) and (f.clock in f.zoned or not IDENT.fullmatch(str(f.clock)))


class _Clock(_Core):
    """The keys `hour` and `minute`: their SQL on an instance's rows, the hours `fill` adds, what is refused, what is noted."""

    def clock_keys(self, i: Inst) -> list[int]:
        """Positions of the keys finer than a day the instance is broken down by."""
        return [j for j in self.kept(i) if self.by[j].kind == "clock"]

    def wall_t(self, f: Fact) -> exp.Expr:
        """SQL: the time on the wall of a row of the fact's table (`__wall` of its CTE): its `time`, else its date."""
        return self.placed_t(f, t.piece(f.moment(f.table)), False)

    def placed_t(self, f: Fact, moment: exp.Expr, utc: bool) -> exp.Expr:
        """`moment`, a row's time, as the place of the row on a clock (`utc`: the clock is UTC's), for every key and window
        that asks where a row is: the hours of the day, of an axis and of a life. A row with a date and no value in `time`
        is at the midnight of its day, as a date alone is: not in an empty hour (the hours of a day add up to it), and not
        at the clock of the date's column, another moment. A row without a date is at no place."""
        if own_day(f) and utc and f.own_zone(f.date) is not None:       # an instant whose zone is not known is on no day
            return t.case([(t.not_(t.is_null(t.piece(f.start(f.table)))), moment)])
        if own_day(f):
            return moment
        date = t.piece(f.start(f.table))
        midnight = self.d.clock_t(self.d.as_date_t(t.fresh(date)), t.lit(0))
        return t.case([(t.not_(t.is_null(date)), t.func("coalesce", moment, self.midnight_utc_t(f, midnight) if utc else midnight))])

    def clock_key_t(self, i: Inst, name: str) -> exp.Expr:
        """SQL: the start of the hour (minute) of a row. A state, and the rows that end, are read on a day: they are refused
        (clock_refused()), and a trim ranked by one labels it at the midnight of the day it is read on, as hour_of_day does."""
        size, f = CLOCK_MINUTES[CLOCK_OF[name]], self.fact(i)
        day, wall = t.col("__date", quoted=False), t.col("__wall", quoted=False)
        if self.state(i) or self.on(i) == "ended":
            return self.d.clock_t(day, t.lit(0))
        if self.d.name == "duckdb" and own_day(f) and not i.shift and not self.arrives(i):     # 20 million rows by hour: 0.6 s -> 0.2 s (4 threads)
            return t.func("date_trunc", t.lit(name), t.cast(wall, "TIMESTAMP"))
        gone = t.cast(t.func("floor", t.div(self.d.seconds_t(wall, self.d.as_date_t(wall.copy())), t.lit(60.0 * size))), "INTEGER")
        return self.d.clock_t(day, gone if size == 1 else t.times(gone, t.lit(size)))

    def clock_refused(self, i: Inst) -> str | None:
        """Why the instance cannot be broken down by hours or minutes; None when it can."""
        names = [self.by[j].name for j in self.clock_keys(i)]
        if not names:
            return None
        by, drop = " and ".join(names), f"@total({', '.join(names)})"
        if self.state(i):
            return (f"a state (read: {self.on(i)}) is read on days, and by {by} it would be read at the end of each: not built; break it down by day, "
                    f"or keep its value of the whole day beside the {by}s ({drop})")
        if i.life:
            return f"a life window counts each cohort from the day of its anchor, which has no {names[0]}: by {by} it is not built (break it down by day)"
        if self.on(i) == "ended":
            return f"the rows that end are read on the day they end, which has no {names[0]}: by {by} they are not built (break it down by day)"
        if i.window:
            return (f"a window over dates ends at the end of a row's day, so in a row of {by} it would count {names[0]}s that come after it: not built; "
                    f"break it down by day, or read it for the whole day ({drop} next to day)")
        return None

    def key_day_t(self, j: int, k: Piece) -> exp.Expr:
        """The day of an answer row's key `k` at j: the first day of its period, or the day an hour is in."""
        return self.d.as_date_t(k) if self.by[j].kind == "clock" else t.piece(k)

    # ---- the hours of the period

    def clock_spine_t(self, keys: Sequence[tuple[int, str]], span: tuple[dt.date, dt.date]) -> exp.Expr:
        """A subquery of the keys of one date, an hour or a minute among them, in the columns k{j}: those `fill` adds."""
        return spine_of_clock_t(self.d, keys, span, self.q.on_parts, self.skipped(span), self.filled_until())

    def clock_rows(self, span: tuple[dt.date, dt.date]) -> int:
        """How many rows `fill` would add for the hours (minutes) of these days."""
        size = min(CLOCK_MINUTES[CLOCK_OF[k.name]] for k in self.by if k.kind == "clock")
        return len(_days(span, self.q.on_parts, self.m.calendar)) * len(_slots(size, self.q.on_parts))

    def skipped(self, span: tuple[dt.date, dt.date]) -> list[Turn]:
        """The hours the clocks skip in these days, when the answer counts rows at instants: none otherwise (a column without a
        zone is a clock nobody turns)."""
        return [x for x in turns_of(self.m.timezone, *span) if not x.twice] if self.instants else []

    def filled_until(self) -> dt.datetime | None:
        """The latest time an hour `fill` adds may start at: now, when as_of is today, whose later hours have not come yet
        (a 0 there would be a fall in sales nobody saw); None when every hour up to as_of's end is over."""
        now = now_in(self.m.timezone)
        return now if now.date() == self.as_of else None

    def hour_of_day_read(self, i: Inst) -> bool:
        """Whether the instance's rows are broken down by `hour_of_day` or cut by a filter on it."""
        return any(self.by[j].name == "hour_of_day" for j in self.part_keys(i)) or any(p == "hour_of_day" for p, _ in self.on_parts(i))

    def _midnight_notes(self, live: Iterable[Inst]) -> None:
        """HOUR_OF_DATE: hours or minutes read from the date of a fact that names no `time`; a fact read both ways is noted once."""
        seen: set[str] = set()
        for i in live:
            keys = [self.by[j].name for j in self.clock_keys(i)]
            if not keys and not self.hour_of_day_read(i):
                continue
            for f in self.facts_of(i):
                if f.time is not None or not f.date or of_instants(f) or f.own_zone(f.date) is not None or f.name in seen:
                    continue
                seen.add(f.name)
                at = (f"put on the {keys[0]}s of their date, {f.date}" if keys else f"read at the hour of the day of their date, {f.date}")
                all_at = ("every row of a day is at 00:00, a peak at midnight that is no measurement" if keys else
                          "every row is at hour 0 and none at 1 to 23, in a breakdown as in a filter: no measurement of the hours")
                self.notes.append(Note("HOUR_OF_DATE", f"{f.name}: its rows are {at} (the fact names no `time`): where that column holds days alone, {all_at}"))

    def _row_clock_notes(self, live: Iterable[Inst]) -> None:
        """ROW_CLOCKS: a fact whose rows are each on a day of their own zone, asked in a zone of the request, or as of a day that is not over in every zone."""
        base, asked = self.m.unzoned, self.m.timezone
        ends = dt.datetime.combine(self.as_of + dt.timedelta(days=1), dt.time()) + dt.timedelta(hours=WEST)        # the last midnight of the day, in UTC
        moved, open_ = base is not None and base.timezone != asked, now_in(UTC) < ends
        for f in {f.name: f for i in live for f in self.facts_of(i) if f.own_zone(f.date) is not None}.values() if moved or open_ else ():
            said = [*([f"the request's timezone, {asked}, does not move them"] if moved else []),
                    *([f"{self.as_of}, the last day read, is not over in every zone before {ends:%Y-%m-%d %H:%M} UTC: until then some of its rows are still to come"] if open_ else [])]
            self.notes.append(Note("ROW_CLOCKS", f"{f.name}: its days are those of each row's own zone (`zone.{f.date}` of {f.table}); {'; '.join(said)}"))

    def clock_notes(self, live: Sequence[Inst]) -> None:
        """What an answer by hours or minutes cannot show: rows whose date has no time, an hour that came twice, today's hours to come."""
        self._midnight_notes(live)
        self._row_clock_notes(live)
        insts = [i for i in live if self.clock_keys(i)]
        if not insts:
            return
        name = self.by[self.clock_keys(insts[0])[0]].name
        span = self.q.period
        zoned = list(dict.fromkeys(_show(i) for i in insts if i in self.instants))
        if zoned:
            back = [x for x in turns_of(self.m.timezone, *(span or (self.as_of - dt.timedelta(days=400), self.as_of))) if x.twice and x.start.date() <= self.as_of]
            if back:
                shown = ", ".join(f"{x.start:%Y-%m-%d %H:%M} to {x.end:%H:%M}" for x in back[-SHOWN:]) + (" and others" if len(back) > SHOWN or not span else "")
                self.notes.append(Note("HOUR_TWICE", f"{', '.join(zoned)}: when the clocks of {self.m.timezone} go back an hour comes twice, and its row counts both "
                                       f"({shown}): it is twice as long as its neighbours"))
        if self.q.fill and span and span[0] <= self.as_of <= span[1] and (now := self.filled_until()) is not None:
            self.notes.append(Note("HOURS_SO_FAR", f"as_of, {self.as_of}, is today: no row is added after now, {now:%H:%M}, and the row of now counts a part of its {name}"))


def _days(span: tuple[dt.date, dt.date], kept: Sequence[tuple[str, Allowed]], cal: Calendar) -> list[dt.date]:
    """The days of `span` the request's filters on parts and periods of a date keep (weekends only, March only)."""
    on_day = [(p, a) for p, a in kept if p != "hour_of_day"]
    every = [span[0] + dt.timedelta(days=n) for n in range((span[1] - span[0]).days + 1)]
    return [x for x in every if all(passes(a, date_key_values(p, x, cal)[0]) for p, a in on_day)]


def _slots(size: int, kept: Sequence[tuple[str, Allowed]]) -> list[int]:
    """The minutes of a day its periods of `size` minutes start at, those a filter on hour_of_day keeps."""
    return [m for m in range(0, DAY, size) if all(passes(a, m // 60) for p, a in kept if p == "hour_of_day")]


def spine_of_clock_t(d: DuckDB, keys: Sequence[tuple[int, str]], span: tuple[dt.date, dt.date], kept: Sequence[tuple[str, Allowed]],
                     skipped: Sequence[Turn], until: dt.datetime | None) -> exp.Expr:
    """A subquery of the keys of one date in the columns k{j}, an hour or a minute among them: the combinations a time of the
    days of `span` makes, no other (every hour under its own day), without the hours the clocks skip (`skipped`) and those
    after `until`, and only where the request's filters on parts of a date hold: the days of `span`, counted from the first,
    by the minutes of a day, whole numbers all, so that every database counts them alike."""
    size = min(CLOCK_MINUTES[CLOCK_OF[k]] for _, k in keys if k in CLOCK_OF)
    gone = [(x.start, x.end - dt.timedelta(minutes=size)) for x in skipped]     # the first and the last start of a period all inside

    count = (span[1] - span[0]).days + 1
    minute = t.column("m", "h") if size == 1 else t.times(t.column("m", "h"), t.lit(size))
    hour = t.column("m", "h") if size == 60 else t.cast(t.func("floor", t.div(t.column("m", "h"), t.lit(60.0))), "INTEGER")

    def day() -> exp.Expr:
        return t.cast(t.plus(d.date_t(span[0]), t.column("n", "x")), "DATE")

    def col(key: str) -> exp.Expr:
        if key in CLOCK_OF:
            whole = CLOCK_MINUTES[CLOCK_OF[key]]
            return d.clock_t(day(), minute.copy() if whole == size else t.times(hour.copy(), t.lit(whole)))
        if (part := PART_OF.get(key)) is not None:
            return hour.copy() if part == "hour_of_day" else part_sql_t(d, part, day())
        return d.trunc_t(UNIT_OF[key], day())

    def later(at: dt.datetime, op: t.Compare) -> exp.Expr:
        """Whether a period starts after the time `at` (`>`) or not before it (`>=`): by the number of its day, then of its period."""
        n, m = (at.date() - span[0]).days, at.hour * 60 + at.minute
        slot = -(-m // size) if op == ">=" else m // size
        return t.paren(t.or_(t.compare(t.column("n", "x"), ">", t.lit(n)), t.and_(t.compare(t.column("n", "x"), "=", t.lit(n)), t.compare(t.column("m", "h"), op, t.lit(slot)))))
    conds = [t.compare(t.column("n", "x"), "<", t.lit(count)),
             *(a.sql_t(date_key_t(d, p, day()), d) if p != "hour_of_day" else a.sql_t(hour.copy(), d) for p, a in kept),
             *(t.not_(t.paren(t.and_(later(a, ">="), t.not_(later(b, ">"))))) for a, b in gone if a <= b),
             *([t.not_(later(until, ">"))] if until is not None else [])]
    digits, of_day = len(str(count - 1)), len(str(DAY // size - 1))
    numbers = t.select([t.alias(t.column("n", "y"), "m", quoted=False)], t.subquery(d.numbers_t(of_day) or count_to_t(of_day), "y"),
                       where=t.compare(t.column("n", "y"), "<", t.lit(DAY // size)))
    return t.select([t.alias(col(k), f"k{j}", quoted=False) for j, k in keys], t.subquery(d.numbers_t(digits) or count_to_t(digits), "x"),
                    joins=[t.join(t.subquery(numbers, "h"), how="CROSS")], where=t.and_(*conds), distinct=True)
