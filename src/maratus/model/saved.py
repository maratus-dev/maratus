"""What a model asks of its data: the saved requests (and the dates of a feature table), the controls and the experiments."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from .refs import SavedKind, StepUnit


@dataclass(frozen=True, slots=True)
class DateSteps:
    """The dates of a saved feature request that move with the data: the last `last` days that end a period of
    `every` (a day, the last day of a week, a month, ...) on or before the day it is written as of."""
    every: StepUnit
    last: int


@dataclass(frozen=True, slots=True)
class Saved:
    """A request kept in the model and written out by `materialize` after every load: a view or a table of the
    database, or an .xlsx or Parquet file (Excel and Power BI read them with their own connectors). With `dates`, a
    feature request (engine.features): the request as of each date, every fact read up to it."""
    name: str
    request: dict[str, Any]
    kind: SavedKind = "view"            # view | table | xlsx | parquet
    description: str = ""
    dates: tuple[dt.date, ...] | DateSteps | None = None      # a feature table: its dates, or the last n period ends

SAVED_KINDS = ("view", "table", "xlsx", "parquet")


@dataclass(frozen=True, slots=True)
class Control:
    """A request with a query written by hand that must give the same rows: the `by` columns, the measures in order,
    then the flags of the total rows (is_total_<dimension> of subtotals, then is_total). {table} in the query stands for a model table. Instead of the
    query, the rows themselves (`expect`): numbers known from elsewhere, a report the model must reproduce."""
    name: str
    request: dict[str, Any]
    sql: str | None
    tolerance: float = 1e-9             # relative difference allowed between two numbers
    expect: tuple[tuple[Any, ...], ...] | None = None
    source: str = ""                    # where the expected rows come from (a Stripe export, an investor update)
    description: str = ""                     # the question the control answers, for the worked examples of an assistant


@dataclass(frozen=True, slots=True)
class Experiment:
    """An A/B test (docs/design/experiments.md): the rows of `table` say which `variant` each entity (`entity`, its key)
    was exposed to and when (`exposed`); an entity's first exposure starts its life in the test, an entity exposed to two
    variants is counted in none. `split`: the planned share of each variant, `control` the one the others are compared
    with; `where`: SQL over the table's columns that keeps this experiment's rows; `ends`: the planned last day; `cuped`:
    the days before the exposure whose value of a measure adjusts it (CUPED), None: no adjustment; `sequential`: the units
    at which the always-valid intervals of the lifts are tightest (mSPRT), None: intervals for one reading.
    `upto`: in a request, the last day of exposures read (its as_of), None in the model; `loaded_at`: SQL over the table,
    the time a row was loaded (UTC), for `known_as_of` in a request of the experiment; `reads`: in a request, the facts of its
    measures: which of the facts on one table says where its rows are cut at the exposure."""
    name: str
    table: str
    entity: str
    variant: str
    exposed: str
    control: str
    split: tuple[tuple[str, float], ...]
    where: str | None = None
    ends: dt.date | None = None
    description: str = ""
    upto: dt.date | None = None
    cuped: int | None = None
    sequential: int | None = None
    loaded_at: str | None = None
    reads: tuple[str, ...] = ()

    @property
    def variants(self) -> tuple[str, ...]:
        return tuple(v for v, _ in self.split)
