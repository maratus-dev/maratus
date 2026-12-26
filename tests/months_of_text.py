"""A small model whose dates are months written as text, known by whole months, with its levels as a snapshot of a week: what the shop's model has none of, and
where most of what the compiler saves on DuckDB is chosen (docs/design/fewer-passes.md). The rows are made by a fixed rule: 24 months of 40 people in four units."""
from __future__ import annotations

from hypothesis import strategies as st

FIRST, LAST = "last_day(CAST(strptime({m}, '%Y%m') AS DATE))", "last_day(CAST(strptime({m}, '%Y%m') AS DATE) + INTERVAL 3 MONTH)"

MODEL = {
    "name": "staff", "calendar": {"fiscal_year_start": "october"},
    "tables": {"tw_people": {"key": "person"}, "tw_units": {"key": "unit"}, "tw_levels": {}, "tw_moves": {}, "tw_counts": {}},
    "entity": {"table": "tw_people", "key": "person", "anchor": "joined"},
    "facts": {
        "levels": {"table": "tw_levels", "date": FIRST.format(m="month"), "grain": "quarter", "entity": "person", "joins": {"tw_units": "unit"}},
        "on_board": {"table": "tw_levels", "from": FIRST.format(m="month"), "to": LAST.format(m="month"), "entity": "person", "joins": {"tw_units": "unit"}},
        "moves": {"table": "tw_moves", "date": "CAST(strptime(month, '%Y%m') AS DATE)", "grain": "month", "ties": "move", "entity": "person", "joins": {"tw_units": "unit"},
                  "previous": {"hired_to": {"expr": "unit", "where": "kind = 'in'"}, "unit_before": {"expr": "unit"}}},
        "counts": {"table": "tw_counts", "from": "day", "to": "day + 7", "joins": {"tw_units": "unit"}}},
    "dimensions": {"unit": {"table": "tw_units"}, "region": {"table": "tw_units"}, "kind": {"table": "tw_moves"}, "hired_to": {"table": "tw_moves"},
                   "unit_moves": {"measure": "moves", "per": "unit"}, "unit_leavers": {"measure": "leavers", "per": "unit"}, "person_moves": {"measure": "moves"}},
    "measures": {"heads": {"fact": "levels", "agg": "count", "kind": "stock"}, "pay": {"fact": "levels", "agg": "sum", "expr": "pay", "kind": "stock"},
                 "people": {"fact": "levels", "agg": "count_distinct", "expr": "person"},
                 "held": {"fact": "on_board", "agg": "count", "read": "closing"}, "held_before": {"fact": "on_board", "agg": "count", "read": "opening"},
                 "moves": {"fact": "moves", "agg": "count"}, "leavers": {"fact": "moves", "agg": "count", "where": "kind = 'out'"},
                 "back": {"fact": "moves", "agg": "count", "where": "hired_to = unit"}, "movers": {"fact": "moves", "agg": "count_distinct", "expr": "person"},
                 "counted": {"fact": "counts", "agg": "sum", "expr": "n", "read": "closing"}, "counted_before": {"fact": "counts", "agg": "sum", "expr": "n", "read": "opening"},
                 "turnover": {"expr": "leavers / nullif(heads, 0)"}, "mean_heads": {"agg": "avg", "of": "heads", "per": "quarter"}},
    "modifiers": {"north": {"filters": {"region": "north"}}, "hires": {"where": "{kind} = 'in'"}},
}

DATA = """
CREATE TABLE tw_units AS SELECT * FROM (VALUES ('a', 'north'), ('b', 'north'), ('c', 'south')) u(unit, region);
CREATE TABLE tw_people AS SELECT p AS person, DATE '2024-01-31' + CAST(p * 17 % 500 AS INTEGER) AS joined FROM range(40) r(p);
CREATE TABLE tw_levels AS SELECT strftime(DATE '2024-03-01' + to_months(CAST(3 * q AS INTEGER)), '%Y%m') AS month, p AS person,
       ['a', 'b', 'c', 'd'][1 + (p + q * (p % 3)) % 4] AS unit, 100 + (p * 37 + q * 11) % 90 AS pay
FROM range(9) x(q), range(40) r(p) WHERE (p * 7 + q * 5) % 11 > 1;
CREATE TABLE tw_moves AS SELECT row_number() OVER (ORDER BY m, p) AS move, strftime(DATE '2024-02-01' + to_months(CAST(m AS INTEGER)), '%Y%m') AS month, p AS person,
       ['a', 'b', 'c', 'd'][1 + (p * 5 + m) % 4] AS unit, CASE WHEN (p + m) % 3 = 0 THEN 'in' ELSE 'out' END AS kind
FROM range(27) x(m), range(40) r(p) WHERE (p * 13 + m * 29) % 17 < 3;
CREATE TABLE tw_counts AS SELECT DATE '2025-06-02' + CAST(7 * w AS INTEGER) AS day, ['a', 'b', 'c', 'd'][u] AS unit, 5 + (w * 3 + u * 7) % 13 AS n
FROM range(40) x(w), range(1, 5) y(u) WHERE (w + u) % 9 > 0;
"""

NAMES = [m for m in MODEL["measures"] if m not in ("counted", "counted_before")]
MOVED = ["shift(-1, month)", "shift(-1, quarter)", "shift(-1, year)", "shift(1, month)", "delta(-1, quarter)", "relative_change(-1, year)", "last(2, quarter)", "last(3, month)",
         "to_date(year)", "to_date(fiscal_year)", "total", "total(unit)", "ignore(unit)", "north", "hires", "parallel(-1, quarter)"]


@st.composite
def requests(draw):
    """Levels, flows and what is made of them, by periods and units, moved and in windows, over days that rarely are whole periods."""
    refs = [draw(st.sampled_from(NAMES)) + "".join(f"@{m}" for m in draw(st.lists(st.sampled_from(MOVED), max_size=2, unique=True))) for _ in range(draw(st.integers(1, 3)))]
    if draw(st.integers(0, 4)) == 0:
        refs = [draw(st.sampled_from(["counted", "counted_before", "counted@shift(-1, month)", "counted@total"]))]
    req = {"measures": list(dict.fromkeys(refs)), "as_of": f"{draw(st.sampled_from([2025, 2026]))}-{draw(st.integers(1, 12)):02}-{draw(st.sampled_from([1, 15, 28])):02}",
           "by": draw(st.lists(st.sampled_from(["month", "quarter", "year", "fiscal_quarter", "unit", "region", "unit_moves", "unit_leavers", "hired_to", "cohort_quarter", "life_month"]),
                               max_size=2, unique=True))}
    if draw(st.integers(0, 2)):
        a, b = sorted(draw(st.lists(st.integers(0, 27), min_size=2, max_size=2)))
        req["period"] = [f"{2024 + a // 12}-{a % 12 + 1:02}-{draw(st.sampled_from([1, 1, 20])):02}", f"{2024 + b // 12}-{b % 12 + 1:02}-28"]
    if draw(st.integers(0, 2)) == 0:
        req["filters"] = draw(st.sampled_from([{"unit": ["a", "d"]}, {"region": {"not": ["south"]}}, {"quarter": ["2025-Q1", "2026-Q1"]}, {"month": ["2025-03", "2025-12"]},
                                               {"unit_moves": {"gt": 20}}, {"unit_leavers": {"gt": 10}, "unit": ["a", "b"]}, {"or": [{"unit": ["a"]}, {"region": ["south"]}]},
                                               {"hired_to": ["a", "b"]}, {"quarter": {"between": ["2024-Q4", None]}}]))
    if req["by"] and draw(st.integers(0, 2)) == 0:
        req["totals"] = True
    if len(req["by"]) == 2 and draw(st.integers(0, 3)) == 0:
        req["subtotals"] = True
    return req
