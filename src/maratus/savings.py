"""What the compiler does only to save the database work, each by its name, so that the tests can compile a request without it and compare the rows
(tests/twice.py): SQLite runs its suite again with the optimisations off, and a difference is a defect of one of the two.

Not a setting: no request, model or command reads or changes it, and every one is on wherever the library runs. A new optimisation that leaves the rows as
they are gets its name here and asks `saves` where it is chosen."""
from __future__ import annotations

from typing import Final, Literal, TypeAlias, get_args

Saving: TypeAlias = Literal[
    "days_read",         # a fact's rows are read from the first day its conditions can keep to the last (builder/facts.dates, held_from, times, starts)
    "own_days",          # a shifted row, or one of a month of a filter, is asked by its own day (builder/conditions.own_days, parts.on_period_t)
    "known_day",         # the last day a fact of whole periods is known on is a literal, not a CTE read (builder/watermarks.mark_day)
    "filters_early",     # the request's filters cut the rows of the fact's CTE, not those each measure reads of it (statement_facts.rows_read)
    "values_met",        # a dimension per value is counted for the values the outer fact's rows have only (builder/lookups.per_value_t)
    "values_together",   # dimensions of one `per` over the same rows are counted by one GROUP BY (builder/lookups.value_groups)
    "months_first",      # the rows of a month are one before they meet the windows (builder/windows.step_day_t)
    "spans_first",       # the rows of a snapshot are counted by their span first (builder/state_running.spans_told)
    "starts_less_ends",  # a state's sum of exact numbers, or of doubles kept as decimals, is its starts less its ends, not blocks of days (builder/state_floats.py)
    "one_sort",          # the values of the nearest row that fits come of one sort (model/neighbours._in_one_sort)
    "text_days",         # a bound on a date made from text is asked of the time the text says (dialect_days_bounds)
    "total_beside",      # the total rows come from the scan of the rows (compiler._one_scan)
    "days_first",        # rows are added up by their day before a month is made of it (days_first.py)
    "written_once",      # equal CTEs are written once (written_once.py)
]
ALL: Final[tuple[Saving, ...]] = get_args(Saving)

OFF: frozenset[Saving] = frozenset()        # set by the tests alone


def saves(what: Saving) -> bool:
    """Whether the compiler may save this work: always, but in a test that has turned it off."""
    return what not in OFF
