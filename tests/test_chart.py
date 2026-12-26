"""Points for a chart (`chart`, docs/design/sketches.md): the rows kept, counted by hand on paper, and the proof of what they are for:
both polylines, of every row and of the rows kept, rasterised and compared pixel by pixel."""
from __future__ import annotations

import datetime as dt
import math
import random
from fractions import Fraction

import pytest
import yaml
from test_differential import DIFF_MODEL

from maratus import Engine, QueryError, build
from maratus.limits import capped
from maratus.request import CHART_ROWS

# ten days of a load, by hand on a plot 2 pixels wide: the days 1 .. 10 lie at 0/9 .. 9/9 of the way, twice that is below 1 up to
# the day 5 (8/9), so the first pixel column has the days 1 to 5 and the second 6 to 10
#   column 1:  5 1 9 7 6   first 5, last 6, smallest 1, largest 9: the day 4 goes
#   column 2:  2 8 3 3 4   first 2 (the smallest too), last 4, largest 8: the days 8 and 9 go
LOAD = [5, 1, 9, 7, 6, 2, 8, 3, 3, 4]
KEPT = [1, 2, 3, 5, 6, 7, 10]
RAW = """
name: chart
tables: {loads: {key: id}}
facts: {loads: {date: seen, time: seen}}
dimensions: {place: {table: loads}}
measures:
  weight: {fact: loads, agg: sum, expr: units}
  mean: {fact: loads, agg: avg, expr: units}
  n: {fact: loads, agg: count}
  back: {expr: "0 - weight"}
  high: {expr: "weight > 7"}
"""
MARCH = {"as_of": "2026-03-10", "period": ["2026-03-01", "2026-03-10"]}


def day(n: int) -> dt.date:
    return dt.date(2026, 3, n)


@pytest.fixture(scope="module")
def chart(con, backend):
    """(engine, a function from a request to its rows): the load above in the place `here`, three days of it in `there`."""
    rows = [(day(n), 9 if n == 4 else 0, "here", u) for n, u in enumerate(LOAD, 1)] + [(day(n), 0, "there", 100 + n) for n in (2, 3, 9)]
    con.execute("CREATE OR REPLACE TABLE ch_loads (id INTEGER, seen TIMESTAMP, place VARCHAR, units INTEGER)")
    con.execute("INSERT INTO ch_loads VALUES " + ", ".join(f"({i}, TIMESTAMP '{d} {h:02}:00:00', '{p}', {u})" for i, (d, h, p, u) in enumerate(rows)))
    engine = Engine(build(yaml.safe_load(RAW)), backend.load(["loads"], prefix="ch_"), dialect=backend.name)

    def ask(request: dict) -> list[tuple]:
        return [tuple(r) for r in backend.query(engine.compile({**MARCH, **request}).sql)]
    return engine, ask


HERE = {"filters": {"place": ["here"]}}


def test_the_rows_kept_by_hand(chart):
    rows = chart[1]({"measures": ["weight"], "by": ["day"], "chart": {"width": 2}, **HERE})
    assert rows == [(day(n), LOAD[n - 1], 10) for n in KEPT]        # chart_rows: the answer has 10 rows


def test_an_answer_that_needs_them_all_comes_back_whole(chart):
    assert chart[1]({"measures": ["weight"], "by": ["day"], "chart": {"width": 3}, **HERE}) == [(day(n), u, 10) for n, u in enumerate(LOAD, 1)]


def test_each_line_has_its_own_points(chart):
    """The other place has three days of data and no row added for the others: at most 8 rows, all kept."""
    rows = chart[1]({"measures": ["weight"], "by": ["place", "day"], "chart": {"width": 2}, "fill": False})
    assert rows == [*(("here", day(n), LOAD[n - 1], 13) for n in KEPT), *(("there", day(n), 100 + n, 13) for n in (2, 3, 9))]


def test_a_row_is_kept_when_one_measure_needs_it(chart):
    """The smallest of `back` is the largest of `weight`: the same rows. A flag's largest is a row where it is true: 9 and 8, kept already."""
    ask = chart[1]
    assert [r[0].day for r in ask({"measures": ["weight", "back"], "by": ["day"], "chart": {"width": 2}, **HERE})] == KEPT
    assert [r[0].day for r in ask({"measures": ["high"], "by": ["day"], "chart": {"width": 2}, **HERE})] == [1, 3, 5, 6, 7, 10]


def test_days_without_a_value_break_the_line(chart):
    """`mean` of `there` is empty on seven days of ten: the days 1, 4 to 8 and 10. Column 1 has the days 1 to 5: the first (empty), the last
    (empty), 102 and 103; column 2: the first (6, empty), the last (10, empty) and 109. The days 4, 7 and 8 go."""
    rows = chart[1]({"measures": ["mean"], "by": ["day"], "chart": {"width": 2}, "filters": {"place": ["there"]}})
    assert rows == [(day(n), {2: 102, 3: 103, 9: 109}.get(n), 10) for n in (1, 2, 3, 5, 6, 9, 10)]


def test_after_having_and_formulas_beside_the_totals(chart):
    """`having` leaves the days with 2 or more: 9 rows, the days 1, 3 to 10, still more than 8. Column 1: 5 9 7 6 (first, largest, last; the
    smallest is the first: the day 4 goes), column 2 as before. The totals row is no point."""
    ask = chart[1]
    rows = ask({"measures": ["weight", "f"], "by": ["day"], "chart": {"width": 2}, "formulas": {"f": "running(n)"}, "having": {"weight": {"gt": 1}}, "totals": True, **HERE})
    assert [(r[0], r[1]) for r in rows if not r[-1]] == [(day(n), LOAD[n - 1]) for n in (1, 3, 5, 6, 7, 10)]
    assert [r[1] for r in rows if r[-1]] == [48] and {r[-2] for r in rows} == {10}
    down = ask({"measures": ["weight"], "by": ["day"], "chart": {"width": 2}, "sort": ["weight", "desc"], **HERE})
    assert [r[1] for r in down] == [9, 8, 6, 5, 4, 2, 1]           # `sort` orders the rows kept


def test_along_the_hours(chart):
    """Ten days of hours are the rows 0 to 239 of the axis; on a plot 3 wide the row x is in the column floor(3 x / 239): 0 to 79, 80 to 159, 160
    to 239. The load is at midnight (the 4th: at 09:00), every other hour is 0. Column 1 ends on the 4th at 07:00: 5 first, the first 0 at
    01:00, 9 on the 3rd, 0 last. Column 2 starts at 08:00 with 0, its largest is 8 on the 7th (7 on the 4th goes), its last the 7th at 15:00.
    Column 3: 0 first, 4 on the 10th, 0 last."""
    rows = chart[1]({"measures": ["weight"], "by": ["hour"], "chart": {"width": 3}, **HERE})
    assert [(r[0].day, r[0].hour, r[1]) for r in rows] == [(1, 0, 5), (1, 1, 0), (3, 0, 9), (4, 7, 0),
                                                           (4, 8, 0), (7, 0, 8), (7, 15, 0),
                                                           (7, 16, 0), (10, 0, 4), (10, 23, 0)]


def test_a_row_without_a_date_is_no_point(con):
    con.execute("CREATE OR REPLACE TABLE ch_undated AS SELECT * FROM (VALUES (1, DATE '2026-03-01', 1), (2, NULL, 5)) v(id, seen, units)")
    raw = {"name": "u", "facts": {"loads": {"date": "seen"}}, "measures": {"weight": {"fact": "loads", "agg": "sum", "expr": "units"}}}
    engine = Engine(build(raw), {"loads": "ch_undated"}, con=con)
    assert engine.run({"measures": ["weight"], "by": ["day"], "as_of": "2026-03-01", "chart": {"width": 1}}).rows == ((day(1), 1, 2), (None, 5, 2))


def test_the_note_counts_the_rows(con, chart):
    engine = Engine(chart[0].model, {"loads": "ch_loads"}, con=con)
    said = [n for n in engine.run({**MARCH, "measures": ["weight"], "by": ["day"], "chart": {"width": 2}, **HERE}).notes if n.code == "CHART_POINTS"]
    assert len(said) == 1 and said[0].startswith("7 rows stand for 10")
    whole = [n for n in engine.run({**MARCH, "measures": ["weight"], "by": ["day"], "chart": {"width": 800}, **HERE}).notes if n.code == "CHART_POINTS"]
    assert "10 rows are all here" in whole[0]
    assert engine.df({**MARCH, "measures": ["weight"], "by": ["day"], "chart": {"width": 2}, **HERE})["chart_rows"].tolist() == [10] * 7


@pytest.mark.parametrize(("request_", "why"), [
    ({"by": ["day"], "chart": 800}, "chart: expected"),
    ({"by": ["day"], "chart": {"width": 0}}, "chart: expected"),
    ({"by": ["day"], "chart": {"width": True}}, "chart: expected"),
    ({"by": ["day"], "chart": {"width": 800, "height": 300}}, "chart: expected"),
    ({"by": ["place"], "chart": {"width": 800}}, "a line goes along time"),
    ({"chart": {"width": 800}}, "a line goes along time"),
    ({"by": ["day", "month"], "chart": {"width": 800}}, "a line goes along one key of a date, not day and month"),
    ({"by": ["day"], "chart": {"width": 800}, "limit": 5}, "a line with its rows cut is another line"),
    ({"by": ["place", "day"], "chart": {"width": 800}, "subtotals": True, "sort": "weight", "sort_groups": True}, "points of lines, not groups"),
])
def test_refused_with_the_reason(chart, request_, why):
    with pytest.raises(QueryError, match=why):
        chart[0].compile({"measures": ["weight"], **MARCH, **request_})


# ---- the proof: the picture of the points is the picture of the rows

def pixels(points: list[tuple[int, int | None]], first: int, last: int, width: int, height: int, low: int, high: int) -> set[tuple[int, int]]:
    """The pixels a polyline covers on a plot of width x height: along the axis the first row at its left edge, the last at its right; a
    segment covers every pixel it passes through; an empty value breaks the line. Fractions: no rounding of ours decides a pixel."""
    span = max(last - first, 1)
    on = [None if v is None else (Fraction(width * (x - first), span), Fraction(height * (v - low), max(high - low, 1))) for x, v in points]
    out: set[tuple[int, int]] = set()

    def cover(column: int, a: Fraction, b: Fraction) -> None:
        a, b = min(a, b), max(a, b)
        out.update((column, row) for row in range(min(math.floor(a), height - 1), min(math.floor(b), height - 1) + 1))
    for j, p in enumerate(on):
        if p is None:
            continue
        cover(min(math.floor(p[0]), width - 1), p[1], p[1])                 # a lone point between two breaks is a dot
        if j == 0 or (q := on[j - 1]) is None:
            continue
        (x0, y0), (x1, y1) = q, p
        for c in range(min(math.floor(x0), width - 1), min(math.floor(x1), width - 1) + 1):       # the part of the segment inside the column
            a, b = max(x0, Fraction(c)), min(x1, Fraction(c + 1))
            y = [y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0) for x in (a, b)]
            cover(c, *y)
    return out


def series(seed: int, rows: int, empty: float) -> list[int | None]:
    """A walk with spikes, as a load is: what an average over a pixel column would smooth away. Its breaks are days long: longer than a
    pixel column, so that none lies inside one."""
    r, v, out = random.Random(seed), 0, []
    while len(out) < rows:
        if r.random() < empty:
            out += [None] * r.randint(60, 200)
        for _ in range(r.randint(200, 400)):
            v += r.randint(-9, 9)
            out.append(v + (r.choice([-300, 300]) if r.random() < 0.01 else 0))
    return out[:rows]


@pytest.mark.parametrize(("seed", "rows", "width", "empty"), [(1, 1440, 100, 0), (2, 4000, 97, 0), (3, 2000, 333, 0), (4, 3000, 60, 0.5), (5, 5000, 250, 0.4)])
def test_the_picture_is_the_same(con, seed, rows, width, empty):
    """The line of every minute and the line of the points kept cover the same pixels of a plot 120 high."""
    drawn = series(seed, rows, empty)
    start = dt.datetime(2026, 3, 1)
    con.execute("CREATE OR REPLACE TABLE ch_minutes (seen TIMESTAMP, units INTEGER)")
    con.executemany("INSERT INTO ch_minutes VALUES (?, ?)", [(start + dt.timedelta(minutes=n), v) for n, v in enumerate(drawn)])
    raw = {"name": "m", "facts": {"loads": {"table": "ch_minutes", "date": "seen", "time": "seen"}}, "measures": {"weight": {"fact": "loads", "agg": "sum", "expr": "units"}}}
    answer = Engine(build(raw), con=con).run({"measures": ["weight"], "by": ["minute"], "as_of": "2026-03-04", "fill": False, "chart": {"width": width}})
    kept = [(int((at - start).total_seconds() // 60), v) for at, v, _ in answer.rows]
    assert len(kept) <= 4 * width < rows and {n for *_, n in answer.rows} == {rows}
    values = [v for v in drawn if v is not None]
    plot = (0, rows - 1, width, 120, min(values), max(values))
    whole = pixels(list(enumerate(drawn)), *plot)
    assert pixels(kept, *plot) == whole
    # what the test can tell: the same number of rows taken evenly, or without the smallest ones, draws another picture
    step = max(rows // len(kept), 2)
    assert pixels([(n, drawn[n]) for n in range(0, rows, step)], *plot) != whole
    assert pixels(kept[1::2], *plot) != whole


def test_a_band_keeps_its_edges(con):
    """With `intervals`, the ends of each measure's interval are lines too: the smallest low and the largest high of a pixel column are rows
    kept. On a plot 1 pixel wide they are those of the whole answer."""
    engine, request = Engine(DIFF_MODEL, con=con), {"measures": ["revenue"], "by": ["day"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": True}
    whole, kept = engine.run(request), engine.run({**request, "chart": {"width": 1}})
    assert whole.columns == ("day", "revenue", "revenue__low", "revenue__high") and kept.columns == (*whole.columns, CHART_ROWS)
    rounded = lambda found: {(r[0], *(None if v is None else round(v, 6) for v in r[1:4])) for r in found}     # two runs may add up floats in another order
    rows, every = rounded(kept.rows), rounded(whole.rows)
    assert rows < every and len(rows) <= 8
    for j in (1, 2, 3):
        known = [r[j] for r in every if r[j] is not None]
        assert {min(known), max(known)} <= {r[j] for r in rows}
    roles = {x["name"]: x["role"] for x in kept.to_dict()["columns"]}
    assert roles == {"day": "key", "revenue": "measure", "revenue__low": "interval", "revenue__high": "interval", CHART_ROWS: "chart_rows"}


def test_a_server_adds_no_limit_to_a_chart(chart):
    """The MCP server and the HTTP example cap an answer by `limit`, which a chart refuses: its points are few already."""
    request = {"measures": ["weight"], "by": ["day"], "chart": {"width": 2}, **MARCH}
    assert capped(request, 100) == request
    chart[0].compile(capped(request, 100))
