"""shrunk(x, n, all): the prior fitted to every row of the answer, not to those of one date (SEMANTICS section 5).

Four shops-in-months of 10 trials each, by hand:

    January   A 1  B 3        all four: m = 16 / 40 = 0.4, S = 10 (0.09 + 0.01 + 0.01 + 0.09) = 2, rho = (2 / 0.24 - 3) / (40 - 10 - 3) = 16 / 81,
    February  A 5  B 7        the value (16 x + 65 * 0.4) / (160 + 65) = (16 x + 26) / 225
    January alone:            m = 0.2, S = 0.2, rho = (0.2 / 0.16 - 1) / (20 - 10 - 1) = 1 / 36, (x + 7) / 45
    February alone:           m = 0.6, S / 0.24 < 1, rho = 0: 0.6 for both"""
from __future__ import annotations

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, QueryError, build
from maratus.dialect import DIALECTS

MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"}, "facts": {"trials": {"table": "trials", "date": "day", "entity": "who"}}, "dimensions": {"shop": {"table": "trials"}},
         "measures": {"won": {"fact": "trials", "agg": "sum", "expr": "won"}, "tried": {"fact": "trials", "agg": "sum", "expr": "tried"}}}


@pytest.fixture(scope="module")
def answer():
    con = duckdb.connect()
    con.execute("CREATE TABLE trials AS SELECT * FROM (VALUES (DATE '2026-01-05', 'A', 1, 10, 1), (DATE '2026-01-06', 'B', 3, 10, 2), (DATE '2026-02-05', 'A', 5, 10, 3), "
                "(DATE '2026-02-06', 'B', 7, 10, 4)) v(day, shop, won, tried, who)")
    con.execute("CREATE TABLE people AS SELECT i AS id, DATE '2025-01-01' AS born FROM range(1, 5) t(i)")
    m = build(MODEL)
    engine, data = Engine(m, con=con), Data(m, con)

    def answer(formula: str, **request):
        req = {"measures": ["f"], "formulas": {"f": formula}, "by": ["month", "shop"], "as_of": "2026-02-28", **request}
        got = engine.run(req)
        if "intervals" not in request:
            for a, b in zip(got.rows, Evaluator(m, con, data).answer(req), strict=True):
                assert tuple(a) == pytest.approx(tuple(b)), req
        return got.rows
    yield answer
    con.close()


def test_the_prior_of_every_row(answer):
    assert [r[2] for r in answer("shrunk(won, tried, all)")] == pytest.approx([(16 * x + 26) / 225 for x in (1, 3, 5, 7)])
    assert [r[2] for r in answer("shrunk(won, tried)")] == pytest.approx([8 / 45, 10 / 45, 0.6, 0.6])


def test_the_rows_of_a_level_among_themselves(answer):
    """The months 4 of 20 and 12 of 20: m = 0.4, S = 20 (0.04 + 0.04) = 1.6, rho = (1.6 / 0.24 - 1) / (40 - 20 - 1) = 17 / 57, (17 x + 16) / 380; none in the totals row."""
    rows = answer("shrunk(won, tried, all)", subtotals=["month"], totals=True)
    assert [r[2] for r in rows if r[0] is not None and r[1] is None] == pytest.approx([(17 * x + 16) / 380 for x in (4, 12)])
    assert [r[2] for r in rows if r[1] is not None] == pytest.approx([(16 * x + 26) / 225 for x in (1, 3, 5, 7)]) and rows[-1][2] is None


def test_its_interval_and_its_mistakes(answer):
    """The interval is that of the prior it is fitted with: by shop alone the rows are the same, of all months or of one."""
    one = {"by": ["shop"], "period": ["2026-01-01", "2026-01-31"], "intervals": True}
    assert answer("shrunk(won, tried, all)", **one) == answer("shrunk(won, tried)", **one)
    low, high = answer("shrunk(won, tried, all)", intervals=True)[0][3:5]
    assert low < 42 / 225 < high and (low, high) != tuple(answer("shrunk(won, tried)", intervals=True)[0][3:5])
    with pytest.raises(QueryError, match="name one or the other"):
        answer("shrunk(won, tried, all, shop)")


def test_every_database_compiles_it():
    for name in DIALECTS:
        text = Engine(build(MODEL), dialect=name).sql({"measures": ["f"], "formulas": {"f": "shrunk(won, tried, all)"}, "by": ["month", "shop"]}).upper()
        assert "OVER (" in text and "PARTITION BY" not in text, name
