"""The row `is_other`: everything small (the model's `min_group`), or everything `limit` leaves out (`others`), merged into one row and counted again
from its rows (SEMANTICS section 5). By hand.

    sale  product  tags       amount        order  day     country  buyer  amount
    1     1        a, c, d    100           1      5 Jan   DE       1      100
    2     2        b          10            2      9 Jan   DE       2      100
    3     2        b          20            3      10 Jan  FR       3      90
                                            4      12 Jan  US       4      40
    By revenue: DE 200, FR 150, US 120,     5      20 Jan  PL       4      10
    no country 20, PL 10; 500 in all.       6      3 Feb   FR       3      60
    In January US and PL are one buyer,     7      4 Feb   US       4      50
    in all US, PL and the order without     8      8 Feb   US       5      30
    a country are buyers 4 and 5.           9      9 Feb   -        5      20
"""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, QueryError, build

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")

TAGS = {"name": "tags", "tables": {"sales": {"key": "id", "joins": {"tags": "product"}}, "tags": {"bridge": "product"}, "buyers": {"key": "id"}},
        "entity": {"table": "buyers", "key": "id", "anchor": "born"},
        "facts": {"sales": {"date": "day", "time": "moment", "entity": "buyer"}}, "dimensions": {"tag": {"table": "tags"}},
        "funnels": {"again": {"fact": "sales", "within": "7 days", "steps": {"large": "amount >= 100", "little": "amount < 100"}}},
        "measures": {"revenue": {"fact": "sales", "agg": "sum", "expr": "amount"}, "sales": {"fact": "sales", "agg": "count"},
                     "average": {"fact": "sales", "agg": "avg", "expr": "amount"}, "people": {"fact": "sales", "agg": "count_distinct", "expr": "buyer"}}}


def tagged(min_group: str) -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (id INTEGER, day DATE, moment TIMESTAMP, product INTEGER, buyer INTEGER, amount INTEGER)")
    con.execute("""INSERT INTO sales VALUES (1, '2026-01-01', '2026-01-01 10:00:00', 1, 1, 100), (2, '2026-01-02', '2026-01-02 10:00:00', 2, 1, 10),
                   (3, '2026-01-03', '2026-01-03 10:00:00', 2, 2, 20)""")
    con.execute("CREATE TABLE tags (product INTEGER, tag VARCHAR)")
    con.execute("INSERT INTO tags VALUES (1, 'a'), (1, 'c'), (1, 'd'), (2, 'b')")
    con.execute("CREATE TABLE buyers (id INTEGER, born DATE)")
    con.execute("INSERT INTO buyers VALUES (1, '2026-01-01'), (2, '2026-01-01')")
    return Engine(build({**copy.deepcopy(TAGS), "min_group": min_group}), con=con)


def test_a_row_in_several_small_groups_counts_once_in_their_row():
    """Tags a, c and d (one sale each) are small, and all three are of sale 1: their row is 100 and one sale, not 300 and three. The average of sale 1
    beside the others is what tells a row counted three times where every group is small: (100 + 10 + 20) / 3, not 330 / 5. The funnel's start is sale
    1 as well: one person started."""
    asked = {"measures": ["revenue", "sales", "average", "people"], "by": ["tag"], "as_of": "2026-01-31"}
    assert tagged("sales >= 2").run(asked).rows == (("b", 30, 2, 15, 2, False), (None, 100, 1, 100, 1, True))
    ((none, revenue, sales, average, people, other),) = tagged("sales >= 3").run(asked).rows
    assert (none, revenue, sales, round(average, 6), people, other) == (None, 130, 3, 43.333333, 2, True)
    assert tagged("people >= 2").run({"measures": ["again.large", "again.little"], "by": ["tag"], "as_of": "2026-01-31"}).rows == ((None, 1, 1, True),)


def test_a_rank_over_every_level_is_empty_in_the_merged_row():
    """The totals row (130) and tag b (30) rank 1 and 2; the merged row (100) has no rank and does not push b to the third place."""
    asked = {"measures": ["revenue", "place"], "by": ["tag"], "totals": True, "as_of": "2026-01-31", "formulas": {"place": "rank(revenue, all_levels)"}}
    assert tagged("sales >= 2").run(asked).rows == (("b", 30, 2, False, False), (None, 100, None, True, False), (None, 130, 1, False, True))


def test_a_capped_row_in_several_small_groups_counts_once_with_its_largest_factor():
    """Ann made 4 visits, Bob 2, Cid 1, Dan 9. Ann is in the segments s1 (with Bob) and s2 (with Cid), Dan alone in s0. Capped at the median of each segment: in s1 (4 + 2) / 2 = 3,
    Ann's visits count 3 / 4 each; in s2 2.5, 2.5 / 4 each. In the row of s1 and s2 together her four visits count once, 3 / 4 each: 3 + 2 + 1 = 6 of 7 visits. The engine
    counted them with both factors, 3 + 2.5, so 8.5 of 7 (23 Dec 2026)."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE people AS SELECT * FROM (VALUES ('Ann', DATE '2026-01-01'), ('Bob', DATE '2026-01-01'), ('Cid', DATE '2026-01-01'), ('Dan', DATE '2026-01-01')) t(id, born);
        CREATE TABLE segments AS SELECT * FROM (VALUES ('Ann', 's1'), ('Ann', 's2'), ('Bob', 's1'), ('Cid', 's2'), ('Dan', 's0')) t(person, segment);
        CREATE TABLE visits AS SELECT who, DATE '2026-01-05' AS day FROM (VALUES ('Ann', 4), ('Bob', 2), ('Cid', 1), ('Dan', 9)) t(who, n), range(n)""")
    raw = {"name": "capped", "tables": {"segments": {"bridge": "person"}}, "entity": {"table": "people", "key": "id", "anchor": "born", "joins": {"segments": "id"}},
           "facts": {"visits": {"date": "day", "entity": "who"}}, "dimensions": {"segment": {"table": "segments"}},
           "measures": {"visits": {"fact": "visits", "agg": "count"}}, "modifiers": {"capped": {"cap": {"measure": "visits", "quantile": 0.5}}}}
    asked = {"measures": ["visits@capped", "visits"], "by": ["segment"], "as_of": "2026-01-31"}
    want = [("s0", 9, 9, False), (None, 6, 7, True)]
    for model, request in ((build(raw), {**asked, "others": True, "limit": 1, "sort": ["visits", "desc"]}), (build({**raw, "min_group": "visits >= 9"}), asked)):
        assert [tuple(r) for r in Engine(model, con=con).run(request).rows] == want
        assert [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer(request)] == want
        for dialect in DIALECTS:
            assert Engine(model, dialect=dialect).compile(request).sql


ORDERS = [(1, "2026-01-05", "DE", 1, 100), (2, "2026-01-09", "DE", 2, 100), (3, "2026-01-10", "FR", 3, 90), (4, "2026-01-12", "US", 4, 40),
          (5, "2026-01-20", "PL", 4, 10), (6, "2026-02-03", "FR", 3, 60), (7, "2026-02-04", "US", 4, 50), (8, "2026-02-08", "US", 5, 30),
          (9, "2026-02-09", None, 5, 20)]
TOPS = {"name": "tops", "tables": {"orders": {"key": "id"}}, "facts": {"orders": {"date": "day"}}, "dimensions": {"country": {"table": "orders", "values": ["DE", "FR", "US", "PL", "ES"]}},
        "parameters": {"least": {"default": 0, "values": [0, 50]}},
        "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                     "buyers": {"fact": "orders", "agg": "count_distinct", "expr": "buyer"}, "average": {"expr": "revenue / nullif(orders, 0)"},
                     "share": {"expr": "revenue / nullif(revenue@total(country), 0)"},
                     "best_day": {"agg": "max", "of": "average", "per": "day"}}}
TOP = {"measures": ["revenue", "buyers", "average", "share"], "by": ["country"], "sort": ["revenue", "desc"], "limit": 2, "others": True, "as_of": "2026-02-28"}
JAN, FEB = dt.date(2026, 1, 1), dt.date(2026, 2, 1)


def tops(**more) -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (id INTEGER, day DATE, country VARCHAR, buyer INTEGER, amount INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", ORDERS)
    return Engine(build({**copy.deepcopy(TOPS), **more}), con=con)


def said(notes, code: str) -> list[str]:
    return [str(n) for n in notes if n.code == code]


def test_everything_past_the_limit_is_one_row_counted_again():
    """US, PL and the order without a country: 150 of 500, by buyers 4 and 5. Added up from their rows the buyers would be 4 (2 + 1 + 1) and the averages
    70 (40 + 10 + 20) or their mean 23.3, not 150 / 5 orders = 30. Without `others` the rows are the same two."""
    result = tops().run({**TOP, "totals": True})
    assert result.columns == ("country", "revenue", "buyers", "average", "share", "is_other", "is_total")
    assert result.rows[:3] == (("DE", 200, 2, 100, 0.4, False, False), ("FR", 150, 1, 75, 0.3, False, False), (None, 150, 2, 30, 0.3, True, False))
    assert result.rows[3][:3] == (None, 500, 5) and result.rows[3][-2:] == (False, True)
    assert [r[:5] for r in result.rows[:2]] == list(tops().run({k: v for k, v in TOP.items() if k != "others"}).rows)
    assert "every country after the first 2 by revenue desc" in said(result.notes, "OTHERS")[0] and not said(result.notes, "EMPTY_IN_OTHER")


def test_with_a_month_the_groups_are_chosen_over_the_whole_request():
    """One group over January and February: DE (200), though February's largest is US (80). So February has no row of a group kept, and its others are
    all of its 160. The buyers of January's others (FR, US, PL) are 3 and 4, two people; a share is of its month."""
    result = tops().run({**TOP, "by": ["month", "country"], "limit": 1, "sort": [["month", "asc"], ["revenue", "desc"]]})
    assert result.rows == ((JAN, "DE", 200, 2, 100, 200 / 340, False), (JAN, None, 140, 2, 140 / 3, 140 / 340, True), (FEB, None, 160, 3, 40, 1, True))


def test_the_group_without_a_value_is_a_group():
    """With four kept, the orders without a country (20) are one of them and only PL (10) is left out: two rows with an empty country, told apart by the
    flag. With five nothing is left out, and there is no row for it."""
    asked = {**TOP, "measures": ["revenue"]}
    assert tops().run({**asked, "limit": 4}).rows[2:] == (("US", 120, False), (None, 20, False), (None, 10, True))
    assert [r[-1] for r in tops().run({**asked, "limit": 5}).rows] == [False] * 5


def test_the_groups_come_in_the_order_of_a_word():
    """`big` for DE, FR and US (over 100), `small` for the rest: the first three by the word are the big ones."""
    asked = {"measures": ["size", "revenue"], "by": ["country"], "sort": ["size", "asc"], "limit": 3, "others": True, "as_of": "2026-02-28",
             "formulas": {"size": "CASE WHEN revenue > 100 THEN 'big' ELSE 'small' END"}}
    assert [r[1:3] for r in tops().run(asked).rows] == [("big", 200), ("big", 150), ("big", 120), ("small", 30)]


def test_a_nested_measure_is_counted_again_and_a_rank_is_empty():
    """The best day of the others (FR, PL, no country) by the average order is 10 January, 90; the rank is among the groups kept, and says
    so. FR and DE have 2 orders each at the cut: DE is kept by its name, and a note counts the tie."""
    result = tops().run({**TOP, "measures": ["orders", "best_day", "place"], "sort": "orders", "formulas": {"place": "rank(orders)"}})
    assert result.rows == (("US", 3, 50, 1, False), ("DE", 2, 100, 2, False), (None, 4, 90, None, True))
    assert "a calculation over the rows of the answer" in said(result.notes, "OTHERS")[0]
    assert "2 rows are equal in orders where the first 2 end" in said(result.notes, "TIED_AT_CUT")[0]


def test_the_groups_are_chosen_by_a_flag_too():
    """More than two orders: true for US alone, false for the rest, DE the first of them by its name; a flag was rounded as a sum is, an error."""
    asked = {**TOP, "measures": ["orders", "many"], "formulas": {"many": "orders > 2"}, "sort": ["many", "desc"]}
    assert tops().run(asked).rows == (("US", 3, True, False), ("DE", 2, False, False), (None, 4, True, True))


def test_a_row_with_several_of_the_tags_left_out_counts_once():
    """Tag b (30) is first from the smallest; a, c and d are all of sale 1: 100, not 300."""
    engine = tagged("sales >= 0")
    asked = {"measures": ["revenue", "sales"], "by": ["tag"], "sort": ["revenue", "asc"], "limit": 1, "others": True, "min_group": False, "as_of": "2026-01-31"}
    assert engine.run(asked).rows == (("b", 30, 2, False), (None, 100, 1, True))


@pytest.mark.parametrize(("more", "words"), [
    ({"others": 1}, "expected true or false"),
    ({"limit": None}, "give `limit`"),
    ({"by": ["month"]}, "`by` has none"),
    ({"by": ["least", "country"], "measures": ["revenue"], "sort": "revenue"}, "others, by: least is a parameter"),
    ({"fill": ["country"]}, "fill, others: an answer with the row of the others is not filled"),
    ({"having": {"revenue": {"gt": 5}}}, "others, having"),
    ({"by": ["country", "month"], "subtotals": True}, "others, subtotals"),
    ({"by": ["month", "country"], "measures": ["r"], "sort": "r", "formulas": {"r": "rank(revenue)"}}, "calculated over the rows of the answer"),
])
def test_what_others_does_not_go_with(more, words):
    with pytest.raises(QueryError, match=words):
        tops().compile({**TOP, **more})


def test_a_model_that_merges_small_groups_refuses_two_reasons_for_one_row():
    engine = tops(min_group="orders >= 2")
    with pytest.raises(QueryError, match='"min_group": false'):
        engine.compile(TOP)
    assert engine.run({**TOP, "min_group": False}).rows == tops().run(TOP).rows


def test_versions_are_not_added_up_in_the_row_of_the_others():
    model = {"name": "plans", "tables": {"plans": {}}, "facts": {"plans": {"date": "day", "versions": {"version": "published", "per": ["line"]}}},
             "dimensions": {"published": {"table": "plans"}}, "measures": {"plan": {"fact": "plans", "agg": "sum", "expr": "amount"}}}
    asked = {"measures": ["plan"], "by": ["published"], "sort": "plan", "limit": 1, "as_of": "2026-02-28"}
    engine = Engine(build(model))
    engine.compile(asked)
    with pytest.raises(QueryError, match="would add versions up: ask without `others`"):
        engine.compile({**asked, "others": True})


@pytest.mark.parametrize("name", DIALECTS)
def test_every_dialect_writes_the_row_of_the_others(name):
    asked = {**TOP, "by": ["month", "country"], "measures": ["revenue", "share", "best_day"], "totals": True}
    sql = Engine(build(TOPS), dialect=name).compile(asked).sql.lower()
    assert "row_number() over (order by" in sql and "is_other" in sql and "__n <= 2" in sql.replace('"', "").replace("[", "").replace("]", "")
