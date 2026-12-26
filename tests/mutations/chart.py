"""The mutations of the area `chart`: the points of a line chart (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
CHART = ("test_chart.py", "test_chart_differential.py")
MUTATIONS: tuple[Mutation, ...] = (
    M("chart_last_row_lost", "chart", "chart_points.py",
      '*(t.compare(_mine(x), "=", t.lit(1)) for x in ("first", "last",',
      '*(t.compare(_mine(x), "=", t.lit(1)) for x in ("first",',
      "the last row of a pixel column is left out: the segment to the next column starts elsewhere", CHART),
    M("chart_largest_lost", "chart", "chart_points.py",
      '("hi", True)):',
      '("hi", False)):',
      "the smallest value kept twice, the largest never: the peaks go", CHART),
    M("chart_one_line", "chart", "chart_points.py",
      "return [_c(n) for n in (*others, *levels)]",
      "return [_c(n) for n in levels]",
      "the points of all the lines together: the small shop's line is left with none", CHART),
    M("chart_empty_is_largest", "chart", "chart_points.py",
      "empty = t.case([(t.is_null(_c(v)), t.lit(1))], t.lit(0))",
      "empty = t.case([(t.is_null(_c(v)), t.lit(0))], t.lit(1))",
      "an empty value taken for the smallest and the largest: a column with a break loses its peak", CHART),
    M("chart_columns_rounded", "chart", "chart_points.py",
      't.cast(t.func("floor", part), "INTEGER")',
      't.cast(t.func("round", part), "INTEGER")',
      "pixel columns moved by half a pixel: not those the plot has", CHART),
)
