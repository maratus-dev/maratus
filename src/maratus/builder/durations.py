"""The time the rows of a fact of intervals hold inside the days read (`read: duration`, docs/design/durations.md): each row
cut to the days of its piece of the answer, and with `merge_overlaps` the time several rows of one key hold at once counted a
single time. Everything here is in whole seconds from the midnight that starts 1970, so that no date is compared with a
moment (ClickHouse puts a date's midnight in the server's zone): of the clock on the wall, or, where an end of the rows is
an instant, of UTC (elapsed.py: the day the clocks go forward has 23 hours)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlglot import exp

from .. import sqltree as t
from ..formula import fill, qualify
from ..model import ENTITY, Fact
from ..model.durations import COVERED, COVERING, seconds_in, written_agg
from ..model.zones import UTC
from ..orphans import Emptied
from ..resolve import Inst
from ..row_order import order_t
from ..sqltree import Piece
from .elapsed import _Elapsed
from .sql import Source

EPOCH = dt.date(1970, 1, 1)
DAY_SECONDS = 86400
STARTS, ENDS = "__sec_from", "__sec_till"       # columns of a fact's rows: the seconds a row starts at, and those it ends at (empty: open)
SECONDS_HELD = (STARTS, ENDS)
CLIPPED = ("__s0", "__s1")                      # ... and of the rows held on the days read: both cut to those days
ROW = "__row"                                   # ... the number of the row they are cut from, where a longest time is asked of parts of rows
NEXT_AT = "__next_at"                           # the next row's start as an instant, beside __next


def _c(name: str, table: str | None = None) -> exp.Column:
    return t.col(name, table, quoted=False)


class _Durations(_Elapsed):
    """The seconds a row holds inside the days it is read on, and their union per key."""

    def seconds_columns(self, i: Inst) -> list[str]:
        """The columns of the fact's rows a duration reads."""
        return list(SECONDS_HELD) if self.on(i) == "duration" else []

    def _by_instants(self, f: Fact) -> bool:
        """Whether the rows' time is elapsed time: a zone whose clocks may change, and an end of the rows that is an instant."""
        return self._zone() != UTC and (f.utc(f.table, f.date) is not None or self._end_at_t(f) is not None)

    def of_moments(self, name: str) -> bool:
        """Whether a row of the state a dimension is of starts or ends at an instant."""
        f = self.m.facts[str(self.m.dimensions[name].state)]
        return f.utc(f.table, f.date) is not None or f.end_instant is not None

    def in_utc(self, name: str) -> bool:
        """Whether the spans of a dimension of a state are of instants, in UTC: elsewhere the clock on the wall tells which row is in force."""
        return self._by_instants(self.m.facts[str(self.m.dimensions[name].state)])

    def _seconds_t(self, moment: Piece) -> exp.Expr:
        return t.cast(self.d.seconds_t(moment, self.d.date_t(EPOCH)), "BIGINT")

    def _start_at_t(self, f: Fact, alias: str) -> exp.Expr:
        """The row's `from` on the clock its time is counted on."""
        if not self._by_instants(f):
            return t.piece(f.start(alias))
        at = f.utc(alias, f.date)
        return t.piece(at) if at is not None else self._utc_t(f.start(alias))

    def next_start_t(self, f: Fact, alias: str) -> exp.Expr | None:
        """The start of a row that ends the one before it (`until_next`), as an instant: None where the clock on the wall says it."""
        return self._start_at_t(f, alias) if self._by_instants(f) else None

    def no_time_t(self, f: Fact) -> exp.Expr | None:
        """SQL on a row of the fact's table, a condition: it ends when it starts, or before, where that is told by instants (from 02:30 to 02:30 in
        the night the clocks go back is an hour); None where the clock on the wall says it."""
        if not self._by_instants(f):
            return None
        end = _c(NEXT_AT, f.table) if f.until == "until_next" else self._end_at_t(f)
        return t.compare(end if end is not None else self._utc_t(self.uncapped_end_t(f)), "<=", self._start_at_t(f, f.table))

    def next_row_t(self, f: Fact, alias: str) -> list[exp.Expr]:
        """The columns a row that holds until the next of its key has of that one: its start (`__next`), and beside it the instant where one tells."""
        def next_(start: Piece) -> exp.Expr:
            return t.window(t.func("lead", start), [t.column(str(f.end), alias)], order_t(f, alias))
        at = self.next_start_t(f, alias)
        return [t.aliased(next_(t.piece(f.start(alias))), "__next"), *([t.aliased(next_(at), NEXT_AT)] if at is not None else [])]

    def held_second_t(self, f: Fact, column: str) -> exp.Expr:
        """SQL on a row of the fact's table of a column in SECONDS_HELD: the end is the earlier of the row's own and the
        midnight after the day of its `latest_end`; empty while the row is open."""
        if column == STARTS:
            return self._seconds_t(self._start_at_t(f, f.table))
        elapsed = self._by_instants(f)
        own: exp.Expr = t.cast(t.lit(None), "BIGINT")
        if f.until == "until_next" and elapsed:
            own = self._seconds_t(_c(NEXT_AT, f.table))
        elif f.until:
            end = self._end_at_t(f) if elapsed else None
            wall = self.uncapped_end_t(f)
            own = self._seconds_t(end if end is not None else self._utc_t(wall) if elapsed else wall)
        if not f.latest_end:
            return own
        value = self.d.moment_t(qualify(fill(f.latest_end, lambda x: f"({self.m.dimensions[x].sql})"), f.table))
        cap = self._midnight_t(f, self.d.shift_t(self.d.as_date_t(value), 1, "day"))
        return t.case([(t.is_null(own), cap), (t.or_(t.is_null(t.fresh(cap)), t.compare(t.fresh(own), "<", t.fresh(cap))), t.fresh(own))], t.fresh(cap))

    def _midnight_t(self, f: Fact, day: exp.Expr) -> exp.Expr:
        """The second a day starts at, on the clock the rows' time is counted on."""
        if self._by_instants(f):
            return self._seconds_t(self._utc_t(day))
        return t.times(t.cast(self.d.days_t(day, self.d.date_t(EPOCH)), "BIGINT"), t.lit(DAY_SECONDS))

    def clipped_t(self, f: Fact, sql: Piece, names: list[str]) -> exp.Expr:
        """The rows held on days (`sql`, with the first and the last day of each, __a .. __b; `names` end with __w), each with
        the seconds it holds from and to inside those days, and their number as its weight."""
        def first() -> exp.Expr:
            return self._midnight_t(f, _c("__a", "q"))

        def after() -> exp.Expr:
            return self._midnight_t(f, self.d.shift_t(_c("__b", "q"), 1, "day"))

        starts, ends = _c(STARTS, "q"), _c(ENDS, "q")
        lo = t.case([(t.compare(starts, "<", first()), first())], t.fresh(starts))
        hi = t.case([(t.or_(t.is_null(ends), t.compare(t.fresh(ends), ">", after())), after())], t.fresh(ends))
        kept = [*names[:-1], *(["__a", "__b"] if self.drilling else [])]        # the rows behind a cell show the days of each
        cut = t.select([*(t.aliased(t.column(c, "q"), c) for c in kept), t.alias(lo, CLIPPED[0], quoted=False), t.alias(hi, CLIPPED[1], quoted=False)],
                       t.subquery(t.piece(sql), "q"))
        return t.select([*(t.aliased(t.column(c, "c"), c) for c in kept), *(t.alias(_c(c, "c"), c, quoted=False) for c in CLIPPED),
                         t.alias(t.minus(_c(CLIPPED[1], "c"), _c(CLIPPED[0], "c")), "__w", quoted=False)], t.subquery(cut, "c"))

    def union_key_t(self, i: Inst) -> exp.Expr | None:
        """The value a union of the rows' time is taken per (the entity, or a dimension of the row); None without `merge_overlaps`."""
        key = self.m.measures[i.measure].merge_overlaps
        if key is None:
            return None
        return _c("__entity") if key == ENTITY else t.col(f"__d_{key}")

    def unkeyed(self, i: Inst, conds: Sequence[exp.Expr], table: str) -> Emptied | None:
        """The rows a union per a dimension leaves out for having no value of it (PER_EMPTY_LEFT_OUT), counted among the rows of
        the fact, each once however many days it holds: the conditions on the days read are not among theirs."""
        x, rows = self.m.measures[i.measure], f"f_{self.fact(i).name}"
        if (key := self.union_key_t(i)) is None or x.merge_overlaps is None or x.merge_overlaps == ENTITY or not self.d.counts_orphans:
            return None
        have = {c.strip('"') for c in self.names.get(rows, [])} - {"__date", "__anchor"}
        keep = [c for c in conds if c != t.not_(t.is_null(key)) and {n.name for n in t.columns_in(c)} <= have]
        held = t.or_(t.is_null(_c("__last")), t.compare(_c("__last"), ">=", _c("__date")))
        return Emptied(t.table(rows), t.and_(*map(t.fresh, keep), t.paren(held), t.is_null(key)), x.name, str(written_agg(x)), (x.merge_overlaps,), table)

    def longest_row(self, i: Inst) -> bool:
        """Whether the instance is the longest time one row holds."""
        return self.on(i) == "duration" and self.m.measures[i.measure].agg == "max"

    def number_rows_t(self, sql: exp.Expr) -> exp.Select:
        """The rows of a state numbered before a stage or a dimension of a state cuts them by days: another measure of the request may read
        the dimension that cuts them, so the parts of a row in one group are put together again, as a union of the row's own time."""
        return t.select([t.star("q"), t.alias(t.window(t.func("row_number")), ROW, quoted=False)], t.subquery(sql, "q"))

    def covers(self, i: Inst) -> bool:
        """Whether a part's rows are put together per key before they are aggregated: a union, or the parts of a row."""
        return self.m.measures[i.measure].agg in COVERING or self.longest_row(i) and self.origin(i) in self.whole_rows

    def covering_columns(self, members: list[Inst], insts: dict[Inst, str]) -> list[tuple[exp.Expr, str]]:
        """What a part's rows carry for its unions, under the names covered_t reads: the seconds, and the key of each union."""
        of = [i for i in members if self.covers(i)]
        keys = [(self.union_key_t(i) or _c(ROW), f"__u{insts[i]}") for i in of]
        return [*((_c(c), c) for c in CLIPPED), *keys] if of else []

    def covered_t(self, src: Source, keys: list[str], kept: list[str], members: list[Inst], insts: dict[Inst, str]) -> Source:
        """A part's rows with the value of each union in them: of the rows of one group (`keys`) and one value of the union's
        key, in the order they start, each adds the time none before it covers, so that their sum is the time covered; for the
        longest stretch each has the length of the stretch it is in so far, so that their maximum is the longest. `kept`:
        the columns read as they are."""
        of = [i for i in members if self.covers(i)]
        every = [*kept, *(f'"v{insts[i]}"' for i in members if i not in of)]

        def lo() -> exp.Expr:
            return _c(CLIPPED[0], "r")

        def hi() -> exp.Expr:
            return _c(CLIPPED[1], "r")

        def over(i: Inst, value: exp.Expr, before: bool) -> exp.Expr:
            return t.window(t.agg("max", value), partition=[*(t.column(k, "r") for k in keys), _c(f"__u{insts[i]}", "r")],
                            order=[t.ordered(lo()), t.ordered(hi())], frame="before" if before else None)

        reached = [t.alias(over(i, hi(), True), f"__m{insts[i]}", quoted=False) for i in of]
        rows = t.subquery(src.select([*(t.aliased(t.column(c, "r"), c) for c in every), *(t.alias(_c(c, "r"), c, quoted=False) for c in CLIPPED),
                                      *(t.alias(_c(f"__u{insts[i]}", "r"), f"__u{insts[i]}", quoted=False) for i in of), *reached]), "r")

        def value(i: Inst) -> exp.Expr:
            def before() -> exp.Expr:           # the latest end of the rows started before
                return _c(f"__m{insts[i]}", "r")
            if self.m.measures[i.measure].agg != COVERED:      # (rows that start together are peers: the default frame reads them all)
                opened = t.case([(t.or_(t.is_null(before()), t.compare(lo(), ">", before())), lo())])
                seconds: exp.Expr = t.minus(t.case([(t.compare(before(), ">", hi()), before())], hi()), over(i, opened, False))
            else:
                seconds = t.case([(t.or_(t.is_null(before()), t.compare(lo(), ">=", before())), t.minus(hi(), lo())),
                                  (t.compare(hi(), ">", before()), t.minus(hi(), before()))], t.lit(0))
            return t.div(t.cast(seconds, "DOUBLE"), t.lit(float(seconds_in(self.m.measures[i.measure]))))
        return Source(t.subquery(t.select([*(t.aliased(t.column(c, "r"), c) for c in every), *(t.alias(value(i), f"v{insts[i]}") for i in of)], rows), "r"))
