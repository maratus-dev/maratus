"""`shrunk(x, n)` in a feature table and over a spine (SEMANTICS sections 5 and 13): the rates it pulls towards are those known by the date. By hand."""
from __future__ import annotations

from fractions import Fraction

import pytest
from reference import Data, Evaluator

from maratus import Engine, build

# page, day, visits, sales. Up to 5 March a sold 2 of 10 and b 8 of 10; then b had 30 visits more and sold nothing: 8 of 40
VISITS = [("a", "2026-03-02", 10, 2), ("b", "2026-03-04", 10, 8), ("b", "2026-03-20", 30, 0)]
RAW: dict = {
    "name": "pages", "tables": {"fs_visits": {"key": "id"}, "fs_pages": {"key": "page"}},
    "entity": {"table": "fs_pages", "key": "page"}, "facts": {"visits": {"table": "fs_visits", "date": "day", "entity": "page"}},
    "dimensions": {"site": {"table": "fs_pages"}, "page": {"table": "fs_pages"}},
    "measures": {"visits": {"fact": "visits", "agg": "sum", "expr": "n"}, "sales": {"fact": "visits", "agg": "sum", "expr": "s"}, "rate": {"expr": "shrunk(sales, visits)"}},
}
EARLY, LATE = "2026-03-05", "2026-03-31"
# as of 5 March: m = 10/20, S = 10 * 0.3^2 * 2 = 1.8, rho = (1.8 / 0.25 - 1) / (20 - 200/20 - 1) = 6.2/9; a = (rho 2 + (1 - rho) / 2) / (rho 10 + 1 - rho)
A, B = Fraction(23, 108), Fraction(85, 108)


@pytest.fixture(scope="module")
def pages(con) -> Engine:
    con.execute("CREATE OR REPLACE TABLE fs_visits AS SELECT row_number() OVER () AS id, p AS page, CAST(d AS DATE) AS day, n, s FROM (VALUES "
                + ", ".join(f"('{p}', '{d}', {n}, {s})" for p, d, n, s in VISITS) + ") r(p, d, n, s)")
    con.execute("CREATE OR REPLACE TABLE fs_pages AS SELECT * FROM (VALUES ('a', 'x'), ('b', 'x')) r(page, site)")
    return Engine(build(RAW), con=con)


def test_each_date_pulls_towards_the_rate_known_by_it(pages, con):
    """As of 5 March a is 0.213 and b 0.787; as of the 31st both sold a fifth, so both are 0.2. The two dates in one pool (its rate 20 of 70) would give a
    0.216 and b 0.704 on the 5th: b would know in the first week of March the visits of the 20th."""
    request = {"measures": ["rate"], "by": ["page"]}
    rows = [(str(d), p, v) for d, p, v in pages.features(request, [EARLY, LATE]).rows]
    assert [r[:2] for r in rows] == [(EARLY, "a"), (EARLY, "b"), (LATE, "a"), (LATE, "b")]
    assert [r[2] for r in rows] == pytest.approx([float(A), float(B), 0.2, 0.2], abs=1e-12)
    for day in (EARLY, LATE):            # the answer as of the date alone, and the reference's
        alone = {**request, "as_of": day}
        want = [r[2] for r in rows if r[0] == day]
        assert [r[1] for r in pages.run(alone).rows] == pytest.approx(want, abs=1e-12)
        assert [r[1] for r in Evaluator(pages.model, con, Data(pages.model, con)).answer(alone)] == pytest.approx(want, abs=1e-12)


def test_a_spine_of_one_page_pulls_towards_every_page_known_that_day(pages):
    """The spine asks for a on 6 March (as of the 5th) and b on 1 April: the same 0.213 and 0.2, though each day has one page of the spine. Among the pairs of
    the spine alone each would have nothing beside it, and no value."""
    got = pages.features({"measures": ["rate"]}, spine=[("a", "2026-03-06"), ("b", "2026-04-01")]).dicts()
    assert [(r["page"], r["rate"]) for r in got] == [("a", pytest.approx(float(A), abs=1e-12)), ("b", pytest.approx(0.2, abs=1e-12))]
