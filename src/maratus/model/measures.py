"""The objects of a model's measures and what is written with them: Measure, Modifier, and Funnel with its exclusions and
times to convert."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..formula import dimensions_of
from .refs import ENTITY, EndedBy, FunnelOrder, Kind, ModifierKind, Read, Split, TimeUnit, Unranked, Within

DAY = "day"         # {day} in a measure's expr: the day a state is read on (tenure, age, what is outstanding that day)
DAY_READS = ("closing", "opening", "each_day", "average")    # ... the readings that have such a day


def value_dims(expr: str | None) -> tuple[str, ...]:
    """The dimensions a measure's value reads: its {dimension} placeholders, not {day}."""
    return tuple(d for d in dimensions_of(expr) if d != DAY)


@dataclass(frozen=True, slots=True)
class Measure:
    name: str
    description: str = ""
    fact: str | None = None         # base measure: the fact it aggregates
    agg: str | None = None          # base measure: one of AGGS; None for a derived measure
    expr: str | None = None         # base: SQL over the fact's columns; derived: SQL over other measures
    where: str | None = None        # base: SQL condition; {dimension} refers to a dimension of the model
    life: bool = True               # whether its rows follow the entity's life (cohorts, life windows), or are counted by their own date
    of: str | None = None           # nested: a reference to a base measure, computed per `per` ...
    per: str | None = None          # ... "entity" or a dimension; then `agg` (one of NESTED_AGGS) over those values
    also: tuple[str, ...] = ()      # ... more dimensions of `per` (a list): a group is a combination of their values
    split: Split | None = None      # nested, `agg: mix` or `rate`: `agg` is sum, over each group's part of the change `of` names (splits.py)
    guard: str | None = None        # SQL condition over measures ("new_customers >= 30"): the measure is empty where it fails
    synonyms: tuple[str, ...] = ()  # other words people use for it ("sales", "turnover")
    questions: tuple[str, ...] = () # questions it answers, in the words of the people who ask them
    funnel: tuple[str, int] | None = None   # a funnel's step: (funnel, step number from 1): the keys that reached it
    date: str | None = None         # base: the name of another date of its fact the measure follows (`dates`); `fact` is then that fact dated so
    via: tuple[tuple[str, str], ...] = ()   # base: (table, the role whose join leads to it): dimensions read by another relationship; `fact` is the fact read so
    on: Read | None = None          # a measure of an interval fact: how it reads the rows (ON); None for a fact of events
    at: int | None = None           # a state read at this minute of the day (07:00: 420), not at the end of the day or on any of its moments
    ended_by: EndedBy | None = None     # read: ended of a fact with a latest_end: only the rows it ended, or only those that ended by themselves
    one_entity_per_value: bool = False     # a count_distinct of values each of which belongs to one entity (an order, a session): additive over entities
    volume: str | None = None       # a sum's volume: a reference to the measure it is a rate of (revenue's: items), what mix_rate splits it against
    never_negative: bool = False    # base: no value of it is below 0 (the model says so, or the data profile found none): its interval stays at 0 or above
    kind: Kind = "flow"             # base: a flow (added up over time), a stock (a level on a day: not added up over days) or a rate (a value per unit: never added up)
    merge_overlaps: str | None = None       # read: duration: "entity" or a dimension, the time several rows of one value hold at once counted a single time
    unit: str | None = None         # base: what its values count or measure (EUR, items, hours): a formula adds and compares only equal units
    drill: tuple[str, ...] = ()     # the dimensions a cell's rows show by default (Looker drill_fields, Cube drill_members)
    caveat: str = ""                # the author's warning, a note on every answer that reads the measure (caveats.py)
    places: int | None = None       # `round`: the decimal places its value is given with in an answer (rounding.py)

    @property
    def base(self) -> bool:
        return self.agg is not None and self.of is None

    @property
    def pers(self) -> tuple[str, ...]:
        """Every key of a nested measure's `per`: one, or several (a combination of values)."""
        return (*([self.per] if self.per else []), *self.also)

    @property
    def nested(self) -> bool:
        return self.of is not None

    @property
    def over(self) -> str | None:
        """How a nested measure is written: its `agg`, or the part of a change it is."""
        return self.split or self.agg


@dataclass(frozen=True, slots=True)
class Modifier:
    """Extra context for a measure, written as MEASURE@modifier."""
    name: str
    kind: ModifierKind                                # filter | trim | cap (a trim that caps `measure` per entity instead)
    filters: tuple[tuple[str, Any], ...] = ()         # filter: dimension -> what it allows of the value (compiler.Allowed), as a request's filters
    where: str | None = None                          # filter: SQL condition with {dimension} placeholders
    measure: str | None = None                        # trim, cap: the measure entities are ranked by
    drop_above: float | None = None                   # trim: leave out entities above this quantile of `measure` (0..1)
    drop_below: float | None = None                   # trim: leave out entities below this quantile
    drop_largest: int | None = None                   # trim: leave out this many entities with the largest `measure`
    quantile: float | None = None                     # cap: the quantile of `measure` each entity's value is capped at (0..1)
    per: str | None = None                            # trim, cap: rank the values of this dimension (an order), not the entities
    unranked: Unranked = "keep"                       # trim: the rows without an entity (a value of `per`), which no trim ranks
    description: str = ""

    @property
    def dims(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys([*(d for d, _ in self.filters), *dimensions_of(self.where)]))

    @property
    def upper(self) -> float | None:
        """The quantile a score is cut above: a trim leaves its entity out, a cap brings it down to the threshold."""
        return self.quantile if self.kind == "cap" else self.drop_above


@dataclass(frozen=True, slots=True)
class Exclusion:
    """A row a funnel's journey must not pass through: no row meeting `where` strictly between the times of two steps
    (Mixpanel's and Amplitude's exclusion steps)."""
    name: str
    where: str                                        # SQL condition on a row of the funnel's fact
    between: tuple[int, int]                          # the two steps, numbered from 1; any order: (1, the last step)


@dataclass(frozen=True, slots=True)
class ConvertTime:
    """A funnel's time to convert, a measure `funnel.name`: the time from one step to a later one of each key that
    reached the later one, aggregated over the keys (Mixpanel's and Amplitude's time to convert)."""
    name: str
    agg: str                                          # one of TIME_AGGS, a quantile as quantile(0.9)
    start: int                                        # the step it is counted from (`from`), numbered from 1
    end: int                                          # the step it is counted to (`to`)
    unit: TimeUnit                                    # the unit of the value


@dataclass(frozen=True, slots=True)
class Funnel:
    """Steps in order within a time limit, per entity or per value of a dimension (a session); each step is a measure,
    `funnel.step`: the keys that reached it."""
    name: str
    fact: str
    per: str                                          # "entity" or a dimension
    within: tuple[int, Within]                        # (n, minute | hour | day): from the first step to the last
    steps: tuple[tuple[str, str], ...]                # (name, SQL condition on a row of the fact), in order
    description: str = ""
    hold: str | None = None                           # a dimension every step's row must have the same value of (the product)
    order: FunnelOrder = "ordered"                    # ordered: other rows between steps allowed; strict: none; any: after the first step, any order
    exclude: tuple[Exclusion, ...] = ()               # rows the journey must not pass through between two steps
    times: tuple[ConvertTime, ...] = ()               # times to convert, each a measure `funnel.name`

    @property
    def dims(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys([*(d for _, c in self.steps for d in dimensions_of(c)), *(d for x in self.exclude for d in dimensions_of(x.where)),
                                    *([] if self.per == ENTITY else [self.per]), *([self.hold] if self.hold else [])]))

    def time(self, measure: str) -> ConvertTime | None:
        """The time to convert a measure `funnel.name` is, or None for a step."""
        return next((t for t in self.times if f"{self.name}.{t.name}" == measure), None)
