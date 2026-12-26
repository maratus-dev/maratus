"""The moment a dimension of a state is read at: in force at a row's time, or just before it (`before`); an interval's
row that ends is labelled at the moment it ends (what ended it)."""
from __future__ import annotations

from dataclasses import replace

from sqlglot import exp

from .. import sqltree as t
from ..formula import dimensions_of, fill, qualify
from ..model import DAY, LIFECYCLE, UNSHIFTED, Fact, Unit
from ..model.days_only import a_day
from ..model.zones import UTC
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core
from .durations import NEXT_AT


def _col(spec: str, table: str | None = None) -> exp.Column:
    """A column by its spec: a plain name (unquoted), or one quoted with double quotes."""
    if len(spec) > 1 and spec[0] == spec[-1] == '"':
        return t.col(spec[1:-1], table)
    return t.col(spec, table, quoted=False)


def _alias(x: Piece, spec: str) -> exp.Alias:
    """x AS the name a column spec gives it."""
    if len(spec) > 1 and spec[0] == spec[-1] == '"':
        return t.alias(x, spec[1:-1], quoted=True)
    return t.alias(x, spec, quoted=False)


class _Moments(_Core):
    """The moment a dimension of a state is read at: in force at a row's time, or just before it (`before`); an
    interval's row that ends is labelled at the moment it ends."""

    def reads_day(self, i: Inst) -> bool:
        """Whether the instance's value reads {day}, the day its state is read on: then it is not a running total nor a
        sum of groups (the value changes with the day), and read day by day on several days."""
        return self.state(i) and DAY in dimensions_of(self.m.measures[i.measure].expr)

    def day_read(self, i: Inst) -> str:
        """The column of a state's rows that {day} stands for: the day read (`closing`: the last day, `opening`: the day before
        the first, moved by a shift), or each day a row holds (`each_day`, `average`)."""
        return "__rd" if self.on(i) in ("closing", "opening") else "__day"

    def stage_days(self, i: Inst) -> tuple[Unit, ...]:
        """The grains of the stages (`stage_month`) a state read on several days (`touching`, `each_day`, `average`) is broken down
        by: then each day of a piece is labelled by the entity's own stage on that day, as a dimension of a state labels
        each day by the value in force on it (split_days): DAX's and Kimball's row of a daily snapshot keyed to the
        version of that day (docs/design/states-in-context.md). Not in a life window, by a step of life or an axis
        (their days are the entity's own), nor shifted or in a window over dates (the stage stays the answer row's)."""
        if (self.on(i) not in ("touching", "each_day", "average", "duration") or i.shift or i.window or self.life_keys(i) or i.life
                or any(self.by[j].kind == "axis" for j in self.kept(i))):
            return ()
        return tuple(dict.fromkeys(self.by[j].grain for j in self.stage_keys(i) if not self.by[j].name.startswith(LIFECYCLE)))

    def split_stages_t(self, sql: Piece, names: list[str], grains: tuple[Unit, ...], on: str) -> exp.Expr:
        """The rows of a state read on several days (`sql`, with the days touched __a .. __b of the piece __ps .. __pe and
        the entity's __anchor) cut where its stage changes for each grain: the days before the anchor (no stage), those
        of the anchor's period (new), those after it (returning); each part's weight counted over its own days and its
        last day kept as __sd, the day its stage is read on. `names` end with __w."""
        d = self.d
        keep = [*names[:-1], "__ps", "__pe"]

        def anchor() -> exp.Expr:
            return t.col("__anchor", "q", quoted=False)

        for g in grains:
            def after(grain: Unit = g) -> exp.Expr:
                if grain in UNSHIFTED:
                    return d.shift_t(d.period_last_t(d.trunc_t(grain, anchor()), grain), 1, "day")
                return d.shift_t(d.trunc_t(grain, anchor()), 1, grain)

            def lo(grain: Unit = g) -> exp.Expr:
                return t.case([(t.compare(t.col("n", "n", quoted=False), "=", t.lit(1)), anchor()),
                               (t.compare(t.col("n", "n", quoted=False), "=", t.lit(2)), after(grain))])

            def hi(grain: Unit = g) -> exp.Expr:
                return t.case([(t.compare(t.col("n", "n", quoted=False), "=", t.lit(0)), d.day_before_t(anchor())),
                               (t.compare(t.col("n", "n", quoted=False), "=", t.lit(1)), d.day_before_t(after(grain)))])

            cut = [*(_alias(_col(c, "q"), c) for c in keep), _alias(t.col("n", "n", quoted=False), "__part"),
                   _alias(t.case([(t.compare(lo(), ">", t.col("__a", "q", quoted=False)), lo())], t.col("__a", "q", quoted=False)), "__a"),
                   _alias(t.case([(t.compare(hi(), "<", t.col("__b", "q", quoted=False)), hi())], t.col("__b", "q", quoted=False)), "__b")]
            inner = t.select(cut, t.subquery(t.piece(sql), "q"), joins=[d.numbers_to_t(t.lit(2))])
            sql = t.select([*(_alias(_col(c, "p"), c) for c in keep),
                            _alias(t.col("__a", "p", quoted=False), "__a"), _alias(t.col("__b", "p", quoted=False), "__b")],
                           t.subquery(inner, "p"),
                           where=t.and_(t.paren(t.or_(t.compare(t.col("__part", "p", quoted=False), "=", t.lit(0)),
                                                       t.not_(t.is_null(t.col("__anchor", "p", quoted=False))))),
                                        t.compare(t.col("__a", "p", quoted=False), "<=", t.col("__b", "p", quoted=False))))
        held = t.plus(d.days_t(t.col("__b", "q", quoted=False), t.col("__a", "q", quoted=False)), t.lit(1))
        weight = held if on == "each_day" else t.div(t.cast(held, "DOUBLE"), t.paren(t.plus(
            d.days_t(t.col("__pe", "q", quoted=False), t.col("__ps", "q", quoted=False)), t.lit(1)))) if on == "average" else t.lit(1)
        cols = [*(_alias(_col(c, "q"), c) for c in names[:-1]), _alias(t.col("__b", "q", quoted=False), "__sd"),
                _alias(weight, "__w"), _alias(t.col("__a", "q", quoted=False), "__a"), _alias(t.col("__b", "q", quoted=False), "__b"),
                _alias(t.col("__ps", "q", quoted=False), "__ps"), _alias(t.col("__pe", "q", quoted=False), "__pe")]
        return t.select(cols, t.subquery(t.piece(sql), "q"))

    def by_day_t(self, sql: Piece, names: list[str]) -> exp.Expr:
        """The rows of a state read on several days (`sql`, with the days touched __a .. __b) one per day (__day), each
        weighted by its own day: 1 for `each_day`, its share of the piece's days for `average`."""
        d = self.d

        def days() -> exp.Expr:
            return d.days_t(t.col("__b", "q", quoted=False), t.col("__a", "q", quoted=False))

        cols = [_alias(t.div(t.col("__w", "q", quoted=False), t.paren(t.plus(days(), t.lit(1)))), "__w") if c == "__w" else _alias(_col(c, "q"), c)
                for c in names]
        day = t.cast(t.plus(t.col("__a", "q", quoted=False), t.col("n", "n", quoted=False)), "DATE")
        return t.select([*cols, _alias(day, "__day")], t.subquery(t.piece(sql), "q"), joins=[d.numbers_to_t(days())])

    def by_days(self, name: str) -> bool:
        """Whether a dimension of a state read just before a moment is read just before that moment's day: its rows start
        on days written without a time (`from: CAST(started_at AS DATE)`), and one that starts on the day of the moment
        would hold from midnight, before the event that started it."""
        dim = self.m.dimensions[name]
        return dim.before and a_day(self.m.facts[str(dim.state)].date)

    def moment_of_t(self, name: str, f: Fact, tab: str) -> exp.Expr | None:
        """The time of a row of a fact (its table as `tab`) as an instant, in UTC, for a dimension of a state whose rows are held between instants: None where
        the clock on the wall says it (a row on a clock without a zone; every row where the clocks never change)."""
        own = f.own_zone(f.clock)
        if not self.of_moments(name) or self._zone() == UTC and own is None or (at := f.utc(tab, f.clock)) is None:
            return None
        return t.piece(at) if own is None else t.case([(t.not_(t.is_null(t.piece(f.moment(tab)))), t.piece(at))])      # an instant of no known zone is on no day

    def end_of_t(self, name: str, f: Fact) -> exp.Expr | None:
        """The moment a row of a fact of intervals stops holding, as moment_of_t gives its time."""
        if not self.of_moments(name) or not self._by_instants(f):
            return None
        def own() -> exp.Expr | None:
            return t.col(NEXT_AT, f.table, quoted=False) if f.until == "until_next" else self._end_at_t(f) if f.end_instant is not None else None
        if not f.latest_end:
            return own()
        cap = self.end_moment_t(replace(f, until=None, end=None), f.table)
        assert cap is not None
        capped = self._utc_t(cap)
        if f.until is None:
            return capped
        def end() -> exp.Expr:
            x = own()
            return x if x is not None else self._utc_t(self.uncapped_end_t(f))
        return t.case([(t.is_null(end()), capped), (t.or_(t.is_null(t.fresh(capped)), t.compare(end(), "<", t.fresh(capped))), end())], t.fresh(capped))

    def held_at_t(self, name: str, s: str, moment: Piece, by_days: bool = False, instant: exp.Expr | None = None) -> exp.Expr:
        """The span `s` of the dimension `name` of a state (in_force) holds at `moment` (F <= m < T), or, `before`, just before it
        (F < m <= T): the plan a cancellation left, the plan an upgrade came from; `by_days`, just before its day. `instant`: the moment in UTC, where it is one."""
        before = self.m.dimensions[name].before

        def m() -> exp.Expr:
            if instant is not None and not by_days:
                return t.fresh(instant)
            wall = self.d.as_date_t(t.fresh(moment)) if by_days else t.fresh(moment)
            return self._utc_t(wall) if self.in_utc(name) else wall

        f, e = t.col("__f", s, quoted=False), t.col("__t", s, quoted=False)
        if before:
            return t.and_(t.compare(f, "<", m()), t.paren(t.or_(t.is_null(e), t.compare(t.col("__t", s, quoted=False), ">=", m()))))
        return t.and_(t.compare(f, "<=", m()), t.paren(t.or_(t.is_null(e), t.compare(t.col("__t", s, quoted=False), ">", m()))))

    def census_before_t(self, x: Piece, minutes: int, first: bool) -> exp.Expr:
        """census() for a dimension read just before the time of day: the first day whose time `minutes` is after x
        (`first`), else the last day whose time is not after x. A span [x, y) holds just before that time of day d when
        the first for x <= d <= the last for y."""
        day = self.d.as_date_t(self.d.minutes_before_t(x, minutes))
        return self.d.shift_t(day, 1, "day") if first else day

    def end_moment_t(self, f: Fact, t_: str) -> exp.Expr | None:
        """SQL over a row `t_` of an interval fact's table (with __next for `until_next`): the moment it stops holding (the
        value of `to`, midnight after its `last_day`, the next row's `from`, midnight after the day of its `latest_end`, the earlier);
        none while it is open."""
        d = self.d

        def raw() -> exp.Expr:
            assert f.end is not None
            return d.moment_t(qualify(f.end, t_))

        def opened() -> exp.Expr:
            if f.open:
                return t.or_(t.is_null(raw()), t.compare(d.as_date_t(raw()), "=", d.date_t(f.open)))
            return t.is_null(raw())

        def plain() -> exp.Expr | None:
            if f.until == "until_next":
                return t.col("__next", t_, quoted=False)
            if f.until and f.end:
                if f.until == "last_day":
                    result: exp.Expr = d.shift_t(d.as_date_t(raw()), 1, "day")
                else:
                    result = raw()
                return t.case([(opened(), exp.Null())], result)
            return None

        def cap() -> exp.Expr:
            assert f.latest_end is not None
            value = qualify(fill(f.latest_end, lambda x: f"({self.m.dimensions[x].sql_at(f.table)})"), t_)
            return t.cast(d.shift_t(d.as_date_t(d.moment_t(value)), 1, "day"), "TIMESTAMP")

        end = plain()
        if not f.latest_end:
            return end
        if end is None:
            return cap()

        def cast_end() -> exp.Expr:
            x = plain()
            assert x is not None
            return t.cast(x, "TIMESTAMP")

        return t.case([(t.is_null(cast_end()), cap()),
                       (t.or_(t.is_null(cap()), t.compare(cast_end(), "<", cap())), cast_end())], cap())

    def end_labels_t(self, f: Fact, states: list[str], entity: Piece) -> tuple[list[exp.Alias], list[exp.Join]]:
        """For an interval fact whose ends are read by a dimension of a state (`ended`): the columns "__e_<d>", the value
        of each in force at the moment the row ends (a paid stretch ended by a downgrade: the free plan that follows; just
        before it, with `before`, the row's own), and the joins that look them up."""
        if f.name not in self.ended or not states:
            return [], []
        moment = self.end_moment_t(f, f.table)
        assert moment is not None, f"{f.name}: rows that never end are not `ended`"     # statement.py marks only facts that end
        cols: list[exp.Alias] = []
        joins: list[exp.Join] = []
        for d in states:
            dim = self.m.dimensions[d]
            key: Piece = t.paren(self.m.dimensions[dim.per].sql_at(f.table)) if dim.per else t.fresh(entity)
            cols.append(t.alias(self.held_value_t(d, f"__u_{d}", t.piece(key)), f"__e_{d}", quoted=True))
            on = t.and_(t.compare(t.col("__k", f"__u_{d}", quoted=False), "=", key),
                        self.held_at_t(d, f"__u_{d}", t.fresh(moment), self.by_days(d) and dim.state != f.name, self.end_of_t(d, f)))     # its own end: at its time
            joins.append(t.join(self.lookup_t(self.in_force_t(d), f"__u_{d}"), on, "LEFT"))
        return cols, joins
