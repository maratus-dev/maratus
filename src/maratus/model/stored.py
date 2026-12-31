"""The objects of a model kept in tables: Rollup, and StoredSample with the entities it keeps whole."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .refs import Unit

RollupAgg = Literal["sum", "count", "min", "max"]


@dataclass(frozen=True, slots=True)
class Rollup:
    """A pre-aggregated table of one fact: its additive measures summed up per day (`grain`) and per value of its
    dimensions; with `cohort`, per anchor day too, so life windows and steps of life are answered from it. The library
    writes the SELECT that fills it (`rollup_sql`) and reads it where it gives the same numbers as the rows; something
    else (dbt, an orchestrator) runs that SELECT on its own schedule."""
    name: str
    fact: str
    measures: tuple[str, ...]
    dimensions: tuple[str, ...] = ()
    grain: Unit = "day"                 # the fact's date truncated to this, a period of the model's calendar
    cohort: bool = False                # also the entity's anchor day (cohort_day): the day of life is the day minus it
    table: str = ""                     # the table (or view) it is stored in; its own name when absent
    description: str = ""
    anchor: str = ""                    # with `cohort` or a dimension from a measure: the anchor they are counted from (the entity's default)
    partition: Literal["", "month"] = ""    # rebuilt a month at a time: each month's rows carry the day they were built as of


@dataclass(frozen=True, slots=True)
class Whole:
    """The entities a sample keeps whole: those whose value of `measure` is above its quantile `above_quantile` over
    the entities, or above the number `above_value`."""
    measure: str
    above_quantile: float | None = None
    above_value: float | None = None


@dataclass(frozen=True, slots=True)
class StoredSample:
    """A sample of the entities kept in tables: the rows of `facts` of a `fraction` of them, chosen by the hash of their
    key as a request's `sample` does, and of the entities kept `whole`. The library writes the SELECT that fills each
    table (`rollup_sql`) and reads them where a request's sample is in them; something else runs that SELECT."""
    name: str
    fraction: float
    facts: tuple[str, ...]
    whole: Whole | None = None
    description: str = ""

    def table(self, fact: str) -> str:
        return f"{self.name}_{fact}"

    @property
    def whole_table(self) -> str:
        """The table with the keys of the entities kept whole."""
        return f"{self.name}_whole"

    @property
    def tables(self) -> tuple[str, ...]:
        return (*(self.table(f) for f in self.facts), *([self.whole_table] if self.whole else []))


ROLLUP_AGGS: tuple[RollupAgg, ...] = ("sum", "count", "min", "max")      # aggregates whose parts add up again (Cube's additive measures)
ROLLUP_MEASURE_AGGS: tuple[str, ...] = (*ROLLUP_AGGS, "avg", "stddev")       # an average is a sum and a count (Looker); a standard deviation its n, mean and M2
