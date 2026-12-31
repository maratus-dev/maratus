"""The grammar of references and their modifiers: aggregates, reads, grains, life windows (D7, life(7, 13)), shifts, windows over dates, @total/@by/@ignore."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Container, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeAlias

if TYPE_CHECKING:
    from .calendars import Calendar

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
AGGS = ("sum", "count", "count_distinct", "min", "max", "avg", "median", "stddev", "quantile(q)")
NESTED_AGGS = ("sum", "count", "min", "max", "avg", "median", "stddev", "quantile(q)", "mix", "rate")   # over the values of a measure per entity or dimension value
Split = Literal["mix", "rate"]      # ... the last two: the parts of a ratio's change, added up over the groups (splits.py)
SPLITS: dict[str, Split] = {"mix": "mix", "rate": "rate"}
QUANTILE = re.compile(r"quantile\(\s*(0?\.\d+)\s*\)")


def quantile_of(agg: object) -> float | None:
    """quantile(0.9) -> 0.9; None for another aggregate. The median is quantile(0.5)."""
    m = QUANTILE.fullmatch(agg) if isinstance(agg, str) else None
    return float(m[1]) if m and 0 < float(m[1]) < 1 else None


def known_agg(agg: object, aggs: tuple[str, ...]) -> str | None:
    """The aggregate's name as stored (quantile(0.9) written plainly), or None when it is not one of `aggs`."""
    if (q := quantile_of(agg)) is not None:
        return f"quantile({q!r})"
    return str(agg) if agg in aggs and agg != "quantile(q)" else None
ENTITY = "entity"                                                  # `per: entity`
RANKABLE = ("sum", "count")
Read = Literal["closing", "opening", "touching", "average", "each_day", "duration", "started", "ended"]
ON: tuple[Read, ...] = ("closing", "opening", "touching", "average", "each_day", "duration", "started", "ended")   # how a measure of an interval fact reads its rows
STATES: tuple[Read, ...] = ("closing", "opening", "touching", "average", "each_day", "duration")      # ... on the days of each answer row (not as events)
Kind = Literal["flow", "stock", "rate"]                          # what a base measure's value is (Lenz and Shoshani 1997): over a period, a level on a day, a value per unit
KINDS: tuple[Kind, ...] = ("flow", "stock", "rate")
KIND_OF: dict[str, Kind] = {k: k for k in KINDS}
STOCK_READS: tuple[Read, ...] = ("closing", "opening", "average")    # the reads of a state that give a level on a day (or its average over days): a stock
EndedBy = Literal["latest_end", "itself"]                        # a measure read on its rows' ends: those its fact's latest_end ended, or their own end
ENDED_BY: tuple[EndedBy, ...] = ("latest_end", "itself")
Grain = Literal["day", "week", "month", "quarter", "year"]       # a calendar period: a key of `by`, a unit of a shift or a window
GRAINS: tuple[Grain, ...] = ("day", "week", "month", "quarter", "year")
GRAIN_OF: dict[str, Grain] = {g: g for g in GRAINS}               # a grain from its name (a checked text)
FiscalGrain = Literal["fiscal_quarter", "fiscal_year"]          # periods of a fiscal year that starts in another month (calendar.fiscal_year_start)
RetailGrain = Literal["retail_week", "retail_month", "retail_quarter", "retail_year"]   # periods of a retail calendar of weeks (calendar.retail)
Unit = Grain | FiscalGrain | RetailGrain                         # a calendar period of the model's calendar: a key of `by`, a unit of a shift or a window
FISCAL_GRAINS: tuple[FiscalGrain, ...] = ("fiscal_quarter", "fiscal_year")
RETAIL_GRAINS: tuple[RetailGrain, ...] = ("retail_week", "retail_month", "retail_quarter", "retail_year")
UNIT_OF: dict[str, Unit] = {**GRAIN_OF, **{g: g for g in FISCAL_GRAINS}, **{g: g for g in RETAIL_GRAINS}}   # every unit by its name; the model's calendar says which it has
DAYS_IN: dict[Unit, int] = {"day": 1, "week": 7, "retail_week": 7, "month": 30, "retail_month": 30, "quarter": 91, "fiscal_quarter": 91, "retail_quarter": 91,
                            "year": 365, "fiscal_year": 365, "retail_year": 365}       # about how many days a period has: which of two is the coarser
UNSHIFTED: tuple[Unit, ...] = ("retail_month", "retail_quarter")    # periods of unequal weeks: no shift or last(n, unit) by them (not built)
FIXED: tuple[Unit, ...] = ("day", "week", "retail_week")          # units that move every date by the same days (nothing to clamp at a month's end)
UNIT_WORDS = "|".join(UNIT_OF)                                   # in the grammar of shift(n, unit), last(n, unit), to_date(unit)
Role = Literal["entity", "event"]                                # whose rows a measure counts: of an entity's life, or events by their own date
ModifierKind = Literal["filter", "trim", "cap"]
Unranked = Literal["keep", "drop"]                             # what a trim does with the rows it cannot rank: no entity, no value of its `per`
SavedKind = Literal["view", "table", "xlsx", "parquet"]
StepUnit = Literal["day", "week", "month", "quarter", "year"]       # the periods whose last days a saved feature request moves by
Until = Literal["to", "last_day", "until_next"]                  # how a row of an interval fact ends
Within = Literal["minute", "hour", "day"]                        # the unit of a funnel's time limit
FunnelOrder = Literal["ordered", "strict", "any"]                # a funnel's steps: in order, in order with nothing between, in any order
FUNNEL_ORDERS: tuple[FunnelOrder, ...] = ("ordered", "strict", "any")
FUNNEL_ORDER_OF: dict[str, FunnelOrder] = {o: o for o in FUNNEL_ORDERS}
TimeUnit = Literal["second", "minute", "hour", "day"]            # the unit of a funnel's time to convert
TIME_UNITS: dict[TimeUnit, int] = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}   # ... in seconds
TIME_UNIT_OF: dict[str, TimeUnit] = {u: u for u in TIME_UNITS}
TIME_AGGS = ("avg", "median", "min", "max", "quantile(q)")       # how a funnel's times to convert are aggregated
ScopeKind = Literal["total", "by", "ignore"]
Counted = Literal["as_of", "request"]                            # the rows a dimension from a measure counts: every one up to as_of, or the request's period
COUNTED: tuple[Counted, ...] = ("as_of", "request")
COUNTED_OF: dict[str, Counted] = {c: c for c in COUNTED}
LIFE_GRAINS = {"day": 1, "week": 7, "month": 30, "quarter": 90}   # life_day … life_quarter: days of life in one step
AgeUnit = Literal["month", "quarter", "year"]                    # a step of life that ends with the calendar's month (quarter, year)
CALENDAR_STEPS: dict[str, AgeUnit] = {"calendar_month": "month", "calendar_quarter": "quarter", "calendar_year": "year"}   # life_calendar_month ...
Step: TypeAlias = int | AgeUnit | tuple[tuple[int, int | None], ...]  # days in a step, a unit of the calendar, or brackets of days of life (first, last | None)
COHORT = "cohort_"                                              # + a calendar period: the key of the cohort date (cohort_month)
Take = Literal["first", "last"]                                  # a dimension of the first or the last value per entity
DatePart = Literal["hour_of_day", "day_of_week", "day_of_month", "month_of_year"]   # a part of a row's date or time: a key of `by`
DATE_PARTS: tuple[DatePart, ...] = ("hour_of_day", "day_of_week", "day_of_month", "month_of_year")
PART_OF: dict[str, DatePart] = {p: p for p in DATE_PARTS}       # ... from its name (a checked text)
PART_RANGE: dict[DatePart, tuple[int, int]] = {"hour_of_day": (0, 23), "day_of_week": (1, 7), "day_of_month": (1, 31), "month_of_year": (1, 12)}
ClockUnit = Literal["hour", "minute"]                          # a calendar key finer than a day: the start of the hour of the row's time
CLOCK_UNITS: tuple[ClockUnit, ...] = ("hour", "minute")
CLOCK_OF: dict[str, ClockUnit] = {u: u for u in CLOCK_UNITS}     # ... from its name (a checked text)
CLOCK_MINUTES: dict[ClockUnit, int] = {"hour": 60, "minute": 1}  # the minutes of one
AxisUnit = Literal["hour", "day", "week"]                       # the unit of a second time axis of the entity (`entity.axes`)
AXIS_UNITS: tuple[AxisUnit, ...] = ("hour", "day", "week")
AXIS_UNIT_OF: dict[str, AxisUnit] = {u: u for u in AXIS_UNITS}
BRACKET = re.compile(r"(0|[1-9]\d{0,3})(?:-([1-9]\d{0,3})|(\+))?")   # a bracket of days of life: 0, 1-6, 30+
LIFE = re.compile(r"(DAY|D(?!0))(0|[1-9]\d{0,3})(\+?)", re.IGNORECASE)   # D7: a length, the first 7 days; DAY7: a day; DAY30+: day 30 or later
MAX_LIFE_DAYS = 9999                                   # the most days a life window (D9999: days 0 to 9998) or a step has
LIFE_ARGS = re.compile(r"life\((0|-?[1-9]\d{0,3}), (0|-?[1-9]\d{0,3})(, hour)?\)", re.IGNORECASE)   # life(-28, -1): the 28 days before the anchor day
WITH_ARGS = ("life", "shift", "total", "by", "ignore", "last", "to_date", "anchor", "each", "before", "after", "delta", "relative_change", "same_entities", "version")   # built-in modifiers: names a model cannot take
EVERY = "*"                                            # @total without arguments: every dimension of the breakdown
PERIOD = "period"                                      # @ignore(period): the request's period does not cut the measure
SCOPE = re.compile(r"(total|by|ignore)(?:\((.*)\))?", re.IGNORECASE | re.DOTALL)


class Life(NamedTuple):
    """A life window: the first and the last day of life kept (None: up to as_of, DAY30+). A day of life is the number of days
    since the anchor day: 0 the anchor day itself, -1 the day before it. In hours (life(-24, -1, hour)): `hours`, and the days
    that hold them for an anchor at any time of its day."""
    first: int
    last: int | None
    hours: tuple[int, int] | None = None


class Shift(NamedTuple):
    """A shift: the fact's dates moved by n units; (-1, month) counts last month's rows in this month. `whole`: the days
    read are whole units (parallel(n, unit), DAX's PARALLELPERIOD): a row cut by as_of or `period` reads the whole
    periods its days move to, not the same part of them."""
    n: int
    unit: Unit
    whole: bool = False


class Dates(NamedTuple):
    """A window over the dates up to a row's last day: last(7, day) (`n` units), to_date(month), to_date (`unit` None)."""
    kind: Literal["last", "to_date"]
    n: int | None
    unit: Unit | None


class Cut(NamedTuple):
    """The days a measure's rows are cut to, besides `period`: before(d) keeps the days up to d's eve, after(d) from d on
    (Looker's `before` and `after`: before is not inclusive, after is); None: no bound on that side."""
    first: dt.date | None
    last: dt.date | None


CUT_ARGS = re.compile(r"(before|after)\((.*)\)", re.IGNORECASE | re.DOTALL)
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class CutWords(NamedTuple):
    """before(...) or after(...) as written: the side, and a date or a relative period ("last 3 months", "this week"),
    whose first day is the date."""
    side: Literal["before", "after"]
    day: dt.date | None
    period: str | None


def cut_words(mod: str) -> CutWords | None:
    """A before() or after() modifier read, None for another modifier. ValueError when its argument is neither a date nor a
    relative period (the words of `period`)."""
    from ..request_periods import RELATIVE  # request_periods reads the model package

    m = CUT_ARGS.fullmatch(mod)
    if not m:
        return None
    side: Literal["before", "after"] = "before" if m[1].lower() == "before" else "after"
    text = m[2].strip()
    if ISO_DAY.fullmatch(text):
        try:
            return CutWords(side, dt.date.fromisoformat(text), None)
        except ValueError:
            raise ValueError(f"{mod}: {text} is not a date") from None
    if RELATIVE.fullmatch(text) is None:
        raise ValueError(f"{mod}: expected a date, e.g. {side}(2000-03-11), or a period counted back from as_of, e.g. {side}(this month), "
                         f"{side}(last 7 days)")
    return CutWords(side, None, text)


def date_cut(mod: str, as_of: dt.date, cal: Calendar) -> Cut | None:
    """The days a before() or after() modifier keeps, None for another modifier. A relative period stands for its first day,
    counted back from as_of as `period` counts it: before(this month) is the days before it, after(last 7 days) its first
    day and every later one."""
    from ..request_periods import relative_span

    words = cut_words(mod)
    if words is None:
        return None
    day = words.day
    if day is None:
        assert words.period is not None
        try:
            day = relative_span(words.period, as_of, cal)[0]
        except ValueError as e:                    # "this day"
            raise ValueError(f"{mod}: {words.period} is not a period to count back from as_of") from e
    return Cut(None, day - dt.timedelta(days=1)) if words.side == "before" else Cut(day, None)


def cut_and(a: Cut | None, b: Cut) -> Cut:
    """Both cuts at once: the later first day, the earlier last day."""
    if a is None:
        return b
    firsts, lasts = [x for x in (a.first, b.first) if x], [x for x in (a.last, b.last) if x]
    return Cut(max(firsts) if firsts else None, min(lasts) if lasts else None)


def cut_names(cut: Cut) -> list[str]:
    """How the modifiers that make a cut are written: after(d), before(d)."""
    return ([f"after({cut.first.isoformat()})"] if cut.first else []) + ([f"before({(cut.last + dt.timedelta(days=1)).isoformat()})"] if cut.last else [])


SCOPE_OF: dict[str, ScopeKind] = {"total": "total", "by": "by", "ignore": "ignore"}


def scope(mod: str) -> tuple[ScopeKind, tuple[str, ...]] | None:
    """("total" | "by" | "ignore", dimension names) of a scope modifier, None for another modifier. `total(month, country)`:
    the measure is not broken down by these; `total`: by none of the breakdown; `by(country)`: by these only (of the
    breakdown); `ignore(country)`: the request's filter on country does not cut it. ValueError when the arguments are
    not names."""
    m = SCOPE.fullmatch(mod)
    if not m:
        return None
    kind = SCOPE_OF[m[1].lower()]
    if m[2] is None:
        if kind == "ignore":
            raise ValueError(f"{mod}: name the dimensions whose filters to ignore, e.g. ignore(country)")
        if kind == "by":
            raise ValueError(f"{mod}: name the dimensions to break the measure down by, e.g. by(country); by none is total")
        return kind, (EVERY,)
    names = [a.strip() for a in m[2].split(",")]
    if not all(IDENT.fullmatch(n) for n in names):
        raise ValueError(f"{mod}: expected dimension names separated by commas")
    return kind, tuple(sorted(set(names)))


def scope_name(kind: str, names: tuple[str, ...]) -> str:
    return kind if names == (EVERY,) else f"{kind}({', '.join(names)})"


ANCHOR = re.compile(r"anchor\(([A-Za-z_][A-Za-z0-9_]*)\)", re.IGNORECASE)


def anchor_of(mod: str) -> str | None:
    """The anchor an @anchor(name) modifier names (a name of entity.anchors), None for another modifier."""
    m = ANCHOR.fullmatch(mod)
    return m[1] if m else None


def hours_life(first: int, last: int, clocks: bool = False) -> Life:
    """The life window of hours first..last from the anchor's moment (hour 0 starts there, hour -1 ends there), with the
    days of life that hold them: hour h of an anchor at 23:59 may lie a day further than hours / 24 says. `clocks`: the
    hours may be elapsed time across a change of the clocks, so a window that ends at midnight may end an hour after it."""
    early = first if first == 0 else first - 1            # the clocks may put the first hour an hour earlier on the wall
    over = last + 1 + (1 if clocks and last >= 0 else 0)  # the hours from the anchor's moment to the end of the last one
    return Life(early // 24, -(-over // 24), (first, last))


EACH = re.compile(r"each\(([A-Za-z_][A-Za-z0-9_]*)\)", re.IGNORECASE)


def each_of(mod: str) -> str | None:
    """The measure whose rows are the events an @each(measure) modifier counts lives from, None for another modifier."""
    m = EACH.fullmatch(mod)
    return m[1] if m else None


def start_name(anchor: str) -> str:
    """The modifier an instance's anchor is written as: anchor(name) of entity.anchors, or each(measure) (each.py)."""
    return anchor if each_of(anchor) else f"anchor({anchor})"


def life_window(mod: str, clocks: bool = False) -> Life | None:
    """Days of life (first, last) a life-window modifier keeps, None for another modifier: D7 = the first 7 days, 0..6 (the
    one modifier that gives a length: here it becomes a day), DAY7 = day 7, life(7, 13) = days 7..13, DAY30+ = day 30 and
    every later day up to as_of (last None); life(-24, -1, hour): hours (hours_life). ValueError when the first day comes
    after the last."""
    m = LIFE.fullmatch(mod)
    if m:
        n = int(m[2])
        if m[3] and m[1].upper() != "DAY":
            raise ValueError(f"{mod}: only DAY{n}+ is open (day {n} or later); D{n} is the first {n} days")
        if m[1].upper() == "DAY":
            return Life(n, None if m[3] else n)
        return Life(0, n - 1)
    m = LIFE_ARGS.fullmatch(mod)
    if m:
        first, last = int(m[1]), int(m[2])
        if first > last:
            raise ValueError(f"{mod}: the first {'hour' if m[3] else 'day'} of life comes after the last")
        return hours_life(first, last, clocks) if m[3] else Life(first, last)
    return None


SHIFT_ARGS = re.compile(rf"shift\((-?[1-9]\d{{0,3}}), ({UNIT_WORDS})\)", re.IGNORECASE)
PARALLEL_ARGS = re.compile(rf"parallel\((-?[1-9]\d{{0,3}}), ({UNIT_WORDS})\)", re.IGNORECASE)
PERIOD_SHIFT = re.compile(r"shift\((-?[1-9]\d{0,3}), period\)", re.IGNORECASE)


def time_shift(mod: str) -> Shift | None:
    """(n, unit) of a shift modifier, None for another modifier: shift(-1, month) is the previous month. A unit of a
    calendar the model may not have (fiscal_quarter) is parsed: the resolver says so."""
    m = SHIFT_ARGS.fullmatch(mod)
    if m:
        return Shift(int(m[1]), UNIT_OF[m[2].lower()])
    m = PARALLEL_ARGS.fullmatch(mod)        # parallel(-1, month): the whole previous month, however as_of cuts this one
    return Shift(int(m[1]), UNIT_OF[m[2].lower()], True) if m else None


SAME = "same_entities"                               # the modifier of a like-for-like comparison
SAME_ARGS = re.compile(rf"same_entities(?:\((-?[1-9]\d{{0,3}}), ({UNIT_WORDS}|period)\)|\(\s*all\s*\))?", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class LikeAll:
    """@same_entities(all): the entities present in every period (cell of the date key) of the answer, one set for all rows."""


def like_of(mod: str) -> tuple[int, str] | Literal[True] | LikeAll | None:
    """@same_entities: True bare (the other period is the shift of the @delta or @relative_change beside it), (n, unit or
    "period") for @same_entities(-1, month), LikeAll for @same_entities(all); None for another modifier. Like-for-like:
    only the entities present in the compared periods are counted (retail's same-store sales, DAX Patterns' like-for-like
    comparison); `all`: one set for every period of the answer, so the rows make one series."""
    m = SAME_ARGS.fullmatch(mod)
    if m is None:
        return None
    if m[1]:
        return int(m[1]), m[2].lower()
    return LikeAll() if "all" in mod.lower() else True


VersionWord = Literal["last", "first", "previous"]     # which publication of a record (a fact's `versions`)
VERSION_WORDS: dict[str, VersionWord] = {"last": "last", "first": "first", "previous": "previous"}
VERSION_ARGS = re.compile(r"version\((last|first|previous)\)", re.IGNORECASE)


def version_of(mod: str) -> VersionWord | None:
    """version(first): the publication of each record a measure reads (a fact's `versions`); None for another modifier."""
    m = VERSION_ARGS.fullmatch(mod)
    return VERSION_WORDS[m[1].lower()] if m else None


def period_shift(mod: str) -> int | None:
    """n of shift(n, period), None for another modifier: the measure n periods of the request's `period` away, each as
    long as `period` (shift(-1, period): the period of the same length just before it, Rill's and MAQL's previous period)."""
    m = PERIOD_SHIFT.fullmatch(mod)
    return int(m[1]) if m else None


def period_length(period: tuple[dt.date, dt.date]) -> Shift:
    """The shift of one `period`: whole months when it is whole calendar months (a quarter: 3 months, so shift(-1, period)
    of the first quarter is the last quarter of the year before), else its days (1-20 March: 20 days, so 9-28 February)."""
    first, last = period
    if first.day == 1 and (last + dt.timedelta(days=1)).day == 1:
        return Shift((last.year - first.year) * 12 + last.month - first.month + 1, "month")
    return Shift((last - first).days + 1, "day")


LAST_ARGS = re.compile(rf"last\(([1-9]\d{{0,3}}), ({UNIT_WORDS})\)", re.IGNORECASE)
TO_DATE = re.compile(rf"to_date(?:\(((?!day\))(?:{UNIT_WORDS}))\))?", re.IGNORECASE)


def time_window(mod: str) -> Dates | None:
    """A window over the dates before a row's last day, None for another modifier: last(7, day) is the 7 days up to it,
    to_date(month) the days from the start of its month, to_date every day up to it."""
    m = LAST_ARGS.fullmatch(mod)
    if m:
        return Dates("last", int(m[1]), UNIT_OF[m[2].lower()])
    m = TO_DATE.fullmatch(mod)
    if m:
        return Dates("to_date", None, UNIT_OF[m[1].lower()] if m[1] else None)
    return None


def window_name(w: Dates) -> str:
    kind, n, unit = w
    return f"last({n}, {unit})" if kind == "last" else f"to_date({unit})" if unit else "to_date"


def shift_name(shift: Shift) -> str:
    return f"{'parallel' if shift.whole else 'shift'}({shift.n}, {shift.unit})"


Compare = Literal["delta", "relative_change"]    # a measure against itself shifted: the difference, the relative change
COMPARE_OF: dict[str, Compare] = {"delta": "delta", "relative_change": "relative_change"}
NAMED_COMPARE = re.compile(rf"(delta|relative_change)\(\s*(-?[1-9]\d{{0,3}})\s*,\s*({UNIT_WORDS}|period)\s*\)", re.IGNORECASE)
NAMED_COMPARE_LIKE = re.compile(r"(delta|relative_change)\(.*\)", re.IGNORECASE | re.DOTALL)


def compare_args(mod: str) -> tuple[Compare, int, str] | None:
    """(delta | relative_change, n, unit) of a named comparison delta(n, unit) / relative_change(n, unit), None for another modifier:
    unit a Unit of the model's calendar or "period". ValueError when it looks like one and is malformed."""
    m = NAMED_COMPARE.fullmatch(mod)
    if m:
        return COMPARE_OF[m[1].lower()], int(m[2]), m[3].lower()
    if NAMED_COMPARE_LIKE.fullmatch(mod):
        raise ValueError(f"{mod}: expected delta(n, unit) or relative_change(n, unit), e.g. relative_change(-1, month)")
    return None


def compare_of(mod: str) -> Compare | None:
    """The kind of a comparison delta(n, unit) or relative_change(n, unit) (any case), None for another modifier: the measure compared with
    itself shifted."""
    m = NAMED_COMPARE.fullmatch(mod)
    return COMPARE_OF[m[1].lower()] if m else None


def life_name(window: Life) -> str:
    first, last, hours = window
    if hours is not None:
        return f"life({hours[0]}, {hours[1]}, hour)"
    if last is None:
        return f"DAY{first}+"
    if first == 0 and last < MAX_LIFE_DAYS:
        return f"D{last + 1}"
    return f"DAY{last}" if first == last and first >= 0 else f"life({first}, {last})"


def lived_day(window: Life) -> int:
    """The day of life a cohort must have reached by as_of to be counted in a life window: its last day, the first of an
    open one; a window that ends before the anchor day (life(-28, -1)) has been lived once the anchor is known: day 0."""
    return max(window.last if window.last is not None else window.first, 0)


def lived(window: Life) -> int:
    """How many days that is, the anchor's day the first of them: 7 for D7 (its last day is day 6), 8 for DAY7."""
    return lived_day(window) + 1


def before_anchor(window: Life | None) -> bool:
    """A life window that reaches before the anchor day (life(-28, -1), life(-6, 0)): the rows of its days before the
    anchor belong to the anchor's cohort, where a row dated before its anchor has none otherwise."""
    return window is not None and window[0] < 0
SHARE = "share"
SHARE_ARGS = re.compile(r"share\((.*)\)", re.IGNORECASE | re.DOTALL)
SHARE_NAMES = "share names one modifier (share(paid), share(D7), share(shift(-1, month))) or dimensions (share(country))"


def share_arg(mod: str) -> str | None:
    """What share(...) names, one modifier or dimensions (share_dims tells which), None for another modifier. ValueError when it names nothing."""
    m = SHARE_ARGS.fullmatch(mod)
    if m is None:
        if re.fullmatch(r"share\(.*", mod.strip(), re.IGNORECASE | re.DOTALL):
            raise ValueError(f"{mod}: {SHARE_NAMES}")
        return None
    arg = m[1].strip()
    if not arg or "@" in arg:
        raise ValueError(f"{mod}: {SHARE_NAMES}")
    return arg


def built_in(word: str) -> bool:
    """Whether a plain word is a built-in modifier, or the word of one (D7, total, to_date, share)."""
    return LIFE.fullmatch(word) is not None or word.lower() in (SHARE, *WITH_ARGS)


def share_dims(arg: str, modifiers: Container[str]) -> tuple[str, ...] | None:
    """The dimensions share(country) or share(country, city) names: plain names that are no modifier. None for a modifier (paid, D7, shift(-1, month));
    a model has no modifier with the name of a dimension (load_modifiers)."""
    names = [a.strip() for a in arg.split(",")]
    if not all(IDENT.fullmatch(n) for n in names) or (len(names) == 1 and (names[0] in modifiers or built_in(names[0]))):
        return None
    return tuple(sorted(set(names)))


def inverse_said(arg: str, by: Sequence[str] = ()) -> str | None:
    """Why share(total(country)) and share(by(channel)) are refused: the measure broken down by fewer keys over the measure is the part of the row
    upside down, 1 or more, where everyone who writes it means the part. None for any other X. `by`: the breakdown of the request, whose other
    keys a total by the named ones is over."""
    m = SCOPE.fullmatch(arg)
    if m is None or m[1].lower() == "ignore" or (m[1].lower() == "by" and not m[2]):
        return None
    said = f"{SHARE}({arg}) would be the total over the row, 1 or more; the part of the row in the total is "
    if m[1].lower() == "total":
        return said + (f"{SHARE}({m[2].strip()})" if m[2] else f"{SHARE}(country), naming the dimensions the total is over")
    kept = {n.strip() for n in m[2].split(",")}
    others = [k for k in by if k not in kept]
    return said + (f"{SHARE}({', '.join(others)}), the total over the other keys of `by`" if others else
                   f"{SHARE}(...) of the other keys of `by`, the ones the total is over")


def is_share(mod: str) -> bool:
    """A share modifier: share(X) naming one modifier or dimensions."""
    return SHARE_ARGS.fullmatch(mod) is not None


def named_mods(mods: tuple[str, ...], modifiers: Container[str]) -> tuple[str, ...]:
    """The modifiers with what each share names added: what a reference reads of the model (its filters, trims; `total(country)` of share(country))."""
    out: list[str] = []
    for m in mods:
        out.append(m)
        try:
            arg = share_arg(m)
        except ValueError:
            continue
        if arg is not None:
            dims = share_dims(arg, modifiers)
            out.append(arg if dims is None else scope_name("total", dims))
    return tuple(out)


BARE = (SHARE, *COMPARE_OF)       # the words that name what they compare with in brackets, never without them


def with_brackets(mods: Sequence[str]) -> tuple[str, ...] | None:
    """The modifiers of a reference with a bare share, delta or relative_change written with the brackets that say what stood right before it:
    paid@share -> share(paid), shift(-1, month)@delta -> delta(-1, month). None when no word is bare, or nothing before one says it."""
    out: list[str] = []
    for m in mods:
        if m.lower() not in BARE:
            out.append(m)
            continue
        last = out.pop() if out else ""
        moved = SHIFT_ARGS.fullmatch(last) or PERIOD_SHIFT.fullmatch(last)
        if m.lower() == SHARE and last and not is_share(last) and compare_of(last) is None and inverse_said(last) is None:
            out.append(f"{SHARE}({last})")
        elif m.lower() != SHARE and moved:
            out.append(f"{m.lower()}({moved[1]}, {moved[2].lower() if moved.re is SHIFT_ARGS else PERIOD})")
        else:
            return None
    return tuple(out) if len(out) < len(mods) else None


def bare_said(name: str, mods: Sequence[str], by: Sequence[str] = ()) -> str | None:
    """Why a reference with a bare share, delta or relative_change is refused, with the same reference in brackets when what stands before the
    word says it; None when no word is bare. `by`: the breakdown of the request, for the example of a share with nothing before it."""
    bare = next((m for m in mods if m.lower() in BARE), None)
    if bare is None:
        return None
    word = bare.lower()
    said = f"{name}@{'@'.join(mods)}: @{word} says in brackets " + ("what the share is of" if word == SHARE else "which shift it compares with")
    if (now := with_brackets(mods)) is not None:
        return f"{said}: write {name}@{'@'.join(now)}"
    if word == SHARE and (at := mods.index(bare)) and (why := inverse_said(mods[at - 1], by)):
        return f"{said}; {why}"

    def example(form: str) -> str:
        return "@".join([name, *(form if m == bare else m for m in mods)])
    if word != SHARE:
        unit = next((k for k in by if k in GRAIN_OF), "month")
        return f"{said}: write {example(f'{word}(-1, {unit})')}"
    if by:
        return f"{said}: write {example(f'{SHARE}({by[0]})')} for the part of each row in the total over {by[0]}, or name a modifier ({SHARE}(D7))"
    return f"{said}: a dimension, the part of each row in the total over it, or a modifier ({SHARE}(D7))"


def calendar_name(name: str) -> bool:
    return (name in UNIT_OF or name in PART_OF or name in CLOCK_OF or (name.startswith(("cohort_", "stage_")) and name.split("_", 1)[1] in UNIT_OF) or bool(life_grain(name))
            or name.startswith(LIFECYCLE) and name[len(LIFECYCLE):] in GRAIN_OF)


def stage_grain(name: str) -> Grain | None:
    """stage_month -> month: a dimension of the stage of life a row falls in: new (the anchor's month) or returning;
    lifecycle_month -> month: new, returning (the entity had rows of the fact in the month before) or resurrecting."""
    return GRAIN_OF.get(name[6:]) if name.startswith("stage_") else GRAIN_OF.get(name[10:]) if name.startswith(LIFECYCLE) else None


LIFECYCLE = "lifecycle_"            # the prefix of the lifecycle keys (PostHog's lifecycle)


def cohort_grain(name: str) -> Unit | None:
    """cohort_month -> month: a key of a nested measure's `per`, the period of the cohort date (the average cohort); of the model's fiscal year or
    retail calendar too (cohort_fiscal_quarter), which the model was checked to have when it was loaded."""
    return UNIT_OF.get(name[len(COHORT):]) if name.startswith(COHORT) else None


def life_grain(name: str) -> str | None:
    """life_week -> week, life_calendar_month -> calendar_month: a dimension of the step of life (0 is the first) a row falls in."""
    return name[5:] if name.startswith("life_") and (name[5:] in LIFE_GRAINS or name[5:] in CALENDAR_STEPS) else None


def check_scope(kind: str, names: tuple[str, ...], dimensions: Any, steps: Any = (), axes: Any = ()) -> str | None:
    """Why a scope modifier's dimensions are wrong, or None. `steps`: the model's own steps of life; `axes`: the keys of
    its axes, whose filters `ignore` lifts too."""
    for n in names:
        if n == EVERY:
            continue
        if (n not in dimensions and not (kind in ("total", "by") and (calendar_name(n) or n in steps))
                and not (kind == "ignore" and (n == PERIOD or n in axes or n in PART_OF))):
            what = ("a dimension of the model or of the calendar" if kind in ("total", "by") else
                    "a dimension of the model, a key of an axis or a part of a date (filters take no calendar periods) or period")
            return f"{kind}({', '.join(names)}): {n} is not {what}"
    return None
