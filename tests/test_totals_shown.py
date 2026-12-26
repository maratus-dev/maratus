"""`totals: shown`: the totals row over the rows `having` and `limit` keep, counted again from their rows (SEMANTICS section 5). By hand.

    order  day     country  buyer  amount
    1      5 Jan   DE       1      100
    2      9 Jan   DE       2      40
    3      3 Feb   DE       2      20
    4      10 Jan  FR       1      90
    5      4 Feb   FR       3      30
    6      12 Jan  US       4      250
    7      20 Jan  PL       5      10

By orders the first two countries are DE (3 orders, 160) and FR (2 orders, 120): 5 orders, 280, 56 an order, of buyers 1, 2 and 3.
"""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest

from maratus import Engine, QueryError, build
from maratus.limits import capped

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")
ORDERS = [(1, "2026-01-05", "DE", 1, 100), (2, "2026-01-09", "DE", 2, 40), (3, "2026-02-03", "DE", 2, 20), (4, "2026-01-10", "FR", 1, 90),
          (5, "2026-02-04", "FR", 3, 30), (6, "2026-01-12", "US", 4, 250), (7, "2026-01-20", "PL", 5, 10)]
MODEL = {"name": "tops", "tables": {"orders": {"key": "id", "joins": {"tags": "country"}}, "buyers": {"key": "id"}, "tags": {"bridge": "country"}},
         "entity": {"table": "buyers", "key": "id", "anchor": "born"},
         "facts": {"orders": {"date": "day", "entity": "buyer"}, "held": {"table": "orders", "from": "day", "to": "NULL::DATE", "entity": "buyer"}},
         "dimensions": {"country": {"table": "orders"}, "tag": {"table": "tags"}},
         "modifiers": {"no_top": {"trim": {"measure": "revenue", "drop_largest": 1}}},
         "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                      "buyers": {"fact": "orders", "agg": "count_distinct", "expr": "buyer"}, "average": {"expr": "revenue / nullif(orders, 0)"},
                      "share": {"expr": "revenue / nullif(revenue@total, 0)"}, "open": {"fact": "held", "agg": "count", "read": "closing"},
                      "per_buyer": {"agg": "max", "of": "revenue", "per": "entity"}}}
TOP = {"measures": ["orders", "revenue", "buyers", "average"], "by": ["country"], "sort": ["orders", "desc"], "limit": 2, "totals": "shown", "as_of": "2026-02-28"}


def shop(**more) -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (id INTEGER, day DATE, country VARCHAR, buyer INTEGER, amount INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", ORDERS)
    con.execute("CREATE TABLE buyers AS SELECT n AS id, DATE '2026-01-01' AS born FROM range(1, 6) r(n)")
    con.execute("CREATE TABLE tags (country VARCHAR, tag VARCHAR)")
    con.execute("INSERT INTO tags VALUES ('DE', 'big'), ('DE', 'euro'), ('FR', 'euro'), ('US', 'big'), ('PL', 'new')")
    return Engine(build({**copy.deepcopy(MODEL), **more}), con=con)


def total(engine: Engine, **more) -> tuple:
    """The values of the totals row, without the empty keys and the flag."""
    asked = {**TOP, **more}
    row = engine.run(asked).rows[-1]
    assert row[-1] is True and set(row[:len(asked["by"])]) == {None}
    return row[len(asked["by"]):-1]


def said(notes, code: str) -> list[str]:
    return [str(n) for n in notes if n.code == code]


def test_the_total_counts_again_the_rows_that_limit_keeps():
    """Three buyers: added up from the rows they would be 4 (buyer 1 is in both), over every row 5; the average 56, not the 56.7 of the two averages."""
    engine = shop()
    result = engine.run(TOP)
    assert result.rows == (("DE", 3, 160, 2, 160 / 3, False), ("FR", 2, 120, 2, 60, False), (None, 5, 280, 3, 56, True))
    assert "after `limit`" in said(result.notes, "TOTALS_SHOWN")[0]
    assert total(engine, totals=True) == (7, 540, 5, 540 / 7)


def test_the_total_counts_the_rows_that_having_keeps_and_is_there_without_any():
    engine = shop()
    result = engine.run({**TOP, "limit": None, "having": {"revenue": {"lt": 130}}})
    assert [r[0] for r in result.rows] == ["FR", "PL", None]
    assert result.rows[-1][1:] == (3, 130, 3, 130 / 3, True)                  # FR 120 and PL 10: buyers 1, 3 and 5
    assert not said(result.notes, "HAVING_NOT_IN_TOTALS") and "after `having`" in said(result.notes, "TOTALS_SHOWN")[0]
    assert engine.run({**TOP, "having": {"revenue": {"gt": 1000}}}).rows == ((None, 0, 0, 0, None, True),)


def test_a_trim_ranks_over_every_row_not_over_those_shown():
    """The largest buyer of all is 4, in the US: of the rows shown nobody is left out, 280. Ranked again over DE and FR it would be buyer 1, and 90."""
    engine = shop()
    assert total(engine, measures=["orders", "revenue@no_top"]) == (5, 280)
    assert total(engine, measures=["orders", "revenue@no_top"], totals=True) == (7, 290)
    assert total(engine, measures=["orders", "revenue@no_top"], limit=10) == (7, 290)     # nothing cut: the totals row of every row


def test_the_groups_of_a_nested_measure_are_those_the_trim_of_every_row_leaves():
    """Buyer 7 spends 60 in AA on 6 Jan and 90 in BB, 150 in all, the most; buyer 1 spends 100 in AA on 5 Jan. AA alone leaves out buyer 1, so its one day is
    the 6th, 60. The total over AA leaves out buyer 7: its one day is the 5th, 100, and the 6th is no day with 0 in it (the mean would be 50)."""
    engine = shop(measures={**MODEL["measures"], "a_day": {"agg": "avg", "of": "revenue", "per": "day"}})
    engine.con.execute("DELETE FROM orders")
    engine.con.execute("INSERT INTO orders VALUES (1, '2026-01-05', 'AA', 1, 100), (2, '2026-01-06', 'AA', 7, 60), (3, '2026-01-07', 'BB', 7, 90)")
    asked = {**TOP, "measures": ["a_day@no_top"], "sort": ["country", "asc"], "limit": 1}
    assert engine.run(asked).rows == (("AA", 60, False), (None, 100, True))


def test_a_share_of_the_whole_a_nested_measure_and_a_window():
    """280 of 540; the best buyer of the rows shown is 1, 100 + 90 in the two countries; a window has no value there, and a note says so."""
    engine = shop()
    assert total(engine, measures=["orders", "share", "per_buyer"]) == (5, 280 / 540, 190)
    result = engine.run({**TOP, "measures": ["orders", "revenue@last(7, day)"]})
    assert result.rows[-1] == (None, 5, None, True) and "empty in the row is_total" in said(result.notes, "EMPTY_IN_OTHER")[0]


def test_by_month_and_country_the_rows_are_cells():
    """The two largest cells: US in January (250) and DE in January (140); not February of DE."""
    asked = {"by": ["month", "country"], "sort": ["revenue", "desc"], "measures": ["revenue", "orders", "buyers"]}
    assert shop().run({**TOP, **asked}).rows[:2] == ((dt.date(2026, 1, 1), "US", 250, 1, 1, False), (dt.date(2026, 1, 1), "DE", 140, 2, 2, False))
    assert total(shop(), **asked) == (390, 3, 3)


def test_a_row_in_two_of_the_rows_shown_counts_once():
    """Tags big (DE, US: 410) and euro (DE, FR: 280): 160 + 250 + 120 = 530, not 690."""
    assert total(shop(), by=["tag"], sort=["revenue", "desc"], measures=["revenue", "orders"]) == (530, 6)


def test_a_level_of_a_day():
    """Orders open at the end of February, by country: 5 of the 7 in the rows shown. By month they would be added up over time: refused."""
    engine = shop()
    assert total(engine, measures=["open"], sort=["open", "desc"]) == (5,)
    with pytest.raises(QueryError, match="add it up over time"):
        engine.compile({**TOP, "by": ["month"], "measures": ["open"], "sort": ["open", "desc"]})


def test_a_declared_value_without_rows_is_a_row_shown_that_adds_nothing():
    """From the fewest orders: IT, which has none, PL (10) and US (250)."""
    engine = shop(dimensions={**MODEL["dimensions"], "country": {"table": "orders", "values": ["DE", "FR", "US", "PL", "IT"]}})
    result = engine.run({**TOP, "fill": ["country"], "sort": ["orders", "asc"], "limit": 3})
    assert [r[0] for r in result.rows] == ["IT", "PL", "US", None] and result.rows[-1][1:5] == (2, 260, 2, 130)


def test_where_nothing_is_cut_or_everything_is_shown_it_is_the_totals_row():
    engine = shop()
    plain = {k: v for k, v in TOP.items() if k not in ("limit", "totals")}
    assert engine.sql({**plain, "totals": "shown"}) == engine.sql({**plain, "totals": True})
    others = {**TOP, "others": True}
    assert engine.sql(others) == engine.sql({**others, "totals": True})
    assert engine.run(others).rows[-1][1:5] == (7, 540, 5, 540 / 7)


@pytest.mark.parametrize(("more", "words"), [
    ({"totals": "all"}, "true, false or"),
    ({"by": []}, "its own total"),
    ({"by": ["country", "month"], "subtotals": True}, "subtotals"),
    ({"intervals": True}, "intervals"),
    ({"by": ["cohort_month"]}, "a cohort or a step"),
    ({"measures": ["orders", "r"], "formulas": {"r": "rank(orders, all_levels)"}}, "all_levels"),
])
def test_what_it_does_not_go_with(more, words):
    with pytest.raises(QueryError, match=words):
        shop().compile({**TOP, **more})


def test_the_small_groups_of_the_model_are_not_merged_under_it():
    engine = shop(min_group="orders >= 2")
    with pytest.raises(QueryError, match='"min_group": false'):
        engine.compile(TOP)
    assert total(engine, min_group=False) == (5, 280, 3, 56)


def test_a_server_does_not_cut_the_rows_the_total_counts_and_a_drill_refuses_its_row():
    assert capped({**TOP, "limit": None}, 100) == {**TOP, "limit": None}
    with pytest.raises(QueryError, match="the rows shown alone"):
        shop().rows(TOP, {"is_total": True})


def test_every_dialect_writes_it():
    asked = {**TOP, "measures": ["orders", "revenue@no_top", "share", "per_buyer"], "having": {"revenue": {"gt": 5}}}
    for name in DIALECTS:
        sql = Engine(build(MODEL), dialect=name).compile(asked).sql.lower()
        assert "is_total" in sql and sql.count("shown") >= 3, name
