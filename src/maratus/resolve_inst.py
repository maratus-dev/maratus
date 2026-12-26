"""A base measure in a resolved context (Inst), the context modifiers build (_Ctx), and how an instance is named back."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from .model import EVERY, PERIOD, SAME, Cut, Dates, Life, LikeAll, Shift, cut_names, life_name, scope_name, shift_name, start_name, window_name
from .model.refs import VersionWord
from .sample_spec import Stratum
from .sketches import UNCUT

GUARDED = "guarded"     # meta of the CASE that shows a measure where its guard holds (a sample's guard reads the sample as it is)
AVERAGE_PARTS = {"sum": "__values_sum", "count": "__values_n"}      # an average's sum and number of values as measures of their own


def average_part(measure: str, agg: str) -> str:
    """The name of the measure that is an average's sum (agg sum) or number of values (count): builder/strata.py."""
    return measure + AVERAGE_PARTS[agg]


Moment = Literal[0, 1, 2, 3]       # Inst.moment: the power of the entities' totals summed (0: the number of those other than 0)


@dataclass(frozen=True, slots=True)
class Inst:
    """A base measure in a resolved context: the unit that gets its own aggregated column."""
    measure: str
    filters: tuple[str, ...] = ()
    life: Life | None = None                  # life window: the first and the last day of life kept
    trim: tuple[str, Inst] | None = None    # (modifier, the ranking measure in its context)
    shift: Shift | None = None                # the fact's dates moved: (-1, "month") counts last month's rows in this month
    whole: tuple[str, ...] = ()               # @total: breakdown dimensions it is not broken down by; ("*",): none of them
    ignore: tuple[str, ...] = ()              # @ignore: dimensions whose request filters do not cut it
    per: tuple[str, str, str] | None = None   # nested: (the nested measure, its agg, entity or a dimension) over this one's values
    window: Dates | None = None               # last(7, day), to_date(month), to_date: dates up to a row's last day
    keep: tuple[str, ...] | None = None       # @by: the only dimensions of the breakdown it is broken down by; None: no such limit
    anchor: str | None = None                 # @anchor(name): its lives start on another anchor than the request's (an inner statement)
    cut: Cut | None = None                    # @before(d), @after(d): the days its rows are cut to, besides `period`
    square: bool = False                      # in a sampled answer: the sum over entities of each one's value squared (its interval)
    raw: bool = False                         # in a sampled answer: the value on the sample as it is, not scaled nor emptied (what a guard reads)
    moment: Moment | None = None              # in a sampled answer, over the entities' totals in the cell: their number (0), sum, squares, cubes (is_few_sampled)
    framed: bool = False                      # a nested measure counted by an inner statement, with a window over dates in its formula
    rolling: bool = False                     # ... with windows in its formula that end at its groups' own periods (`per` a calendar grain)
    own_days: bool = False                    # ... shifted, over a state or such windows: counted per day without the shift, each day then moved to its row
    still: bool = False                       # ... with the windows written under it left out: the rows a windowed one stands in for
    pool: tuple[Shift | None, ...] = ()       # in a comparison, a trim's ranking (a nested measure with a trim in its formula): the other side's
                                              # shift, whose scores the threshold is read over too
    like: Shift | LikeAll | None = None       # @same_entities: entities present in both periods, or (LikeAll) in every period of the answer
    version: VersionWord | None = None        # @version(first): the publication of each record it reads (None: the one the fact's `versions` reads)
    stratum: Stratum | None = None            # in a sample with entities kept whole: these alone (big), or the sampled others (rest)

    @property
    def windowed(self) -> bool:
        """Read on the days of each row's window: a window over dates on it, or (a nested measure) in its formula."""
        return self.window is not None or self.framed

    @property
    def over_dates(self) -> bool:
        """Whether a window over dates is read anywhere in it: at the row's last day (windowed), or at its groups' own (rolling)."""
        return self.windowed or self.rolling

    @property
    def outside_period(self) -> bool:
        """Whether the instance reads rows of its fact outside the request's `period`: a shift, a window over dates,
        @ignore(period) or a life window."""
        return self.shift is not None or self.over_dates or self.life is not None or PERIOD in self.ignore or self.like is not None


@dataclass(frozen=True, slots=True)
class _Ctx:
    filters: frozenset[str] = frozenset()
    life: Life | None = None
    trim: tuple[str, Inst] | None = None
    shift: Shift | None = None
    whole: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()
    window: Dates | None = None
    keep: tuple[str, ...] | None = None
    anchor: str | None = None                 # @anchor(name), as written (moved() says whether it differs from the request's)
    cut: Cut | None = None
    still: bool = False                       # windows over dates written under it are left out (Inst.still)
    pool: tuple[Shift | None, Shift | None] | None = None    # inside @delta, @relative_change: the shifts of the two sides compared (a trim's pooled threshold)
    like: Shift | LikeAll | None = None       # @same_entities (Inst.like)
    version: VersionWord | None = None        # @version(first) (Inst.version)
    periods: tuple[str, ...] = ()             # `per` of the nested measure right above the window over dates: its periods are groups, read apart
    split: str | None = None                  # the nested measure right above whose `of` is read as a group's part of the change it names (Measure.split)


def _union(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    return (EVERY,) if EVERY in a or EVERY in b else tuple(sorted({*a, *b}))


def _meet(a: tuple[str, ...] | None, b: tuple[str, ...] | None) -> tuple[str, ...] | None:
    """@by twice keeps the dimensions both keep: `x@by(a, b)@by(b, c)` is broken down by b only."""
    return b if a is None else a if b is None else tuple(sorted(set(a) & set(b)))


def context(i: Inst, pers: tuple[str, ...] = ()) -> _Ctx:
    """The context an instance was resolved in (of a nested measure over a formula: the one `of` is resolved in, `pers` its `per`), without
    its anchor: an instance of another anchor is counted by an inner statement under that anchor (statement_inner._nest_part)."""
    return _Ctx(frozenset(i.filters), i.life, i.trim, None if i.own_days and pers else i.shift, i.whole, i.ignore, i.window, i.keep, cut=i.cut, still=i.still,
                pool=(i.shift, i.pool[0]) if i.pool else None, like=i.like, version=i.version, periods=pers if i.window else ())


def _show(i: Inst) -> str:
    mods = [*i.filters, *([life_name(i.life)] if i.life else []), *([i.trim[0]] if i.trim else []), *([shift_name(i.shift)] if i.shift else []),
            *([scope_name("total", i.whole)] if i.whole else []), *([scope_name("by", i.keep)] if i.keep is not None else []),
            *([scope_name("ignore", i.ignore)] if i.ignore else [])]
    mods += [window_name(i.window)] if i.window else []
    mods += [start_name(i.anchor)] if i.anchor else []
    mods += cut_names(i.cut) if i.cut else []
    mods += [f"{SAME}(all)" if isinstance(i.like, LikeAll) else f"{SAME}({i.like.n}, {i.like.unit})"] if i.like else []
    mods += [f"version({i.version})"] if i.version else []
    shown = i.per[0] if i.per else i.measure
    for part in (*AVERAGE_PARTS.values(), UNCUT):
        shown = shown.removesuffix(part)
    return "@".join([shown, *mods])


def _plain(i: Inst, windows: bool = True, lifted: bool = False) -> Inst:
    """The instance without @total, @by and @ignore, its ranking instance too (it keeps its anchor), whose rows are the answer's when no measure
    makes any. `windows` false (the model's small groups are merged, where a window makes no rows): without a window either, a nested measure counted
    by an inner statement without those in its formula. `lifted` (every measure of the answer lifts `period`): with its @ignore(period)."""
    trim = (i.trim[0], _plain(i.trim[1], windows, lifted)) if i.trim else None
    ignore = tuple(d for d in i.ignore if lifted and d == PERIOD)
    if windows:
        return replace(i, whole=(), ignore=ignore, trim=trim, keep=None)
    inner = i.per is not None and i.per[0] == i.measure and i.over_dates
    return replace(i, whole=(), ignore=ignore, trim=trim, window=None, keep=None, framed=False, rolling=False, still=i.still or inner)
