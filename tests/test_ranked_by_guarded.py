"""A trim, a cap and a dimension from a measure rank by a measure's value as an answer shows it: where its guard does not hold there is none (SEMANTICS sections
1 and 6, docs/design/trims-and-recency.md). Counted by hand:

    who    orders  amount                `regular` is the amount of those with two orders or more: Bob 60, Cid 30, Dan 8; Ann has no value, not 100.
    Ann    1       100 (shop X)          Eve only visited: she has no order to rank, though her five visits are no guard's business.
    Bob    3        60 (shop Y)
    Cid    2        30 (shop Y)
    Dan    4         8 (shop Y)          all: 198"""
from __future__ import annotations

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, build

DATA = """
CREATE TABLE people AS SELECT * FROM (VALUES ('Ann', DATE '2026-01-01'), ('Bob', DATE '2026-01-01'), ('Cid', DATE '2026-01-01'), ('Dan', DATE '2026-01-01'), ('Eve', DATE '2026-01-01')) t(id, born);
CREATE TABLE orders AS SELECT who, shop, amount, DATE '2026-01-05' AS day FROM (VALUES ('Ann', 'X', 100, 1), ('Bob', 'Y', 20, 3), ('Cid', 'Y', 15, 2), ('Dan', 'Y', 2, 4)) t(who, shop, amount, n), range(n);
CREATE TABLE visits AS SELECT who, DATE '2026-01-05' AS day FROM (VALUES ('Ann', 1), ('Bob', 5), ('Cid', 5), ('Dan', 5), ('Eve', 5)) t(who, n), range(n)"""
MODEL = {
    "entity": {"table": "people", "key": "id", "anchor": "born"},
    "facts": {"orders": {"date": "day", "entity": "who"}, "visits": {"date": "day", "entity": "who"}},
    "measures": {"orders": {"fact": "orders", "agg": "count"}, "visits": {"fact": "visits", "agg": "count"}, "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
                 "regular": {"fact": "orders", "agg": "sum", "expr": "amount", "guard": "orders >= 2"}, "known": {"fact": "orders", "agg": "sum", "expr": "amount", "guard": "visits >= 2"},
                 "twice": {"expr": "2 * revenue"}, "shops": {"agg": "sum", "of": "twice", "per": "shop"},
                 "people": {"fact": "orders", "agg": "count_distinct", "expr": "who"}},
    "dimensions": {"shop": {"table": "orders"}, "size": {"measure": "regular"}, "size_bin": {"measure": "regular", "bins": [0, 50]}, "half": {"measure": "regular", "bins": {"quantiles": 2}},
                   "shop_size": {"measure": "regular", "per": "shop"}},
    "modifiers": {"no_top": {"trim": {"measure": "regular", "drop_largest": 1}}, "no_upper": {"trim": {"measure": "regular", "drop_above": 0.5}},
                  "no_lower": {"trim": {"measure": "regular", "drop_below": 0.5}}, "capped": {"cap": {"measure": "regular", "quantile": 0.5}},
                  "no_top_shop": {"trim": {"measure": "regular", "per": "shop", "drop_largest": 1}}, "no_top_known": {"trim": {"measure": "known", "drop_largest": 1}}}}
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql")


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


@pytest.fixture(scope="module")
def ask(con):
    """The rows of a request, those of the reference too."""
    def ask(*measures: str, **request) -> list[tuple]:
        req, m = {"measures": list(measures), "by": [], "as_of": "2026-01-31", **request}, build(MODEL)
        rows = [tuple(r) for r in Engine(m, con=con).run(req).rows]
        assert [tuple(r) for r in Evaluator(m, con, Data(m, con)).answer(req)] == rows
        for dialect in DIALECTS:
            assert Engine(m, dialect=dialect).compile(req).sql
        return rows
    return ask


@pytest.mark.parametrize("trim, kept, raw", [("no_top", 138, 98), ("no_upper", 138, 38), ("no_lower", 190, 160), ("no_top_shop", 100, 98), ("no_top_known", 138, 98)])
def test_whom_the_guard_hides_has_no_score(ask, trim, kept, raw):
    """No_top leaves out Bob's 60, the largest value there is, and keeps Ann's 100; the median of 60, 30 and 8 is 30, not the 45 of four. Shop X has one order, so shop Y is the
    largest. `known` asks for visits: Ann has one. With the guards off everybody is ranked by the bare sum."""
    assert ask(f"revenue@{trim}") == [(kept,)]
    assert ask(f"revenue@{trim}", guards=False) == [(raw,)]


def test_in_each_row_and_in_each_window(ask):
    assert ask("revenue@no_top", by=["shop"]) == [("X", 100), ("Y", 38)]
    assert ask("revenue@no_top@last(7, day)", by=["month"], period=["2026-01-01", "2026-01-10"])[0][1] == 138


def test_in_the_groups_of_a_nested_measure(ask):
    """Twice the revenue of each shop without the largest customer: X 200 and Y 2 * (30 + 8), together 276; with the guards off Ann is the largest, there too: 2 * 98."""
    assert ask("shops@no_top") == [(276,)]
    assert ask("shops@no_top", guards=False) == [(196,)]


def test_a_cap_finds_its_threshold_among_the_values_shown(ask):
    """Capped at the median of 60, 30 and 8: Bob counts 30, Ann, who has no value to compare, whole: 100 + 30 + 30 + 8. By the bare sums 45 + 45 + 30 + 8."""
    assert ask("regular@capped") == [(168,)]
    assert ask("regular@capped", guards=False) == [(128,)]


def test_a_dimension_from_a_guarded_measure_has_no_value_where_it_does_not_hold(ask):
    """Ann is in no group of size, in no bin, and is not ranked by quantiles. A dimension is of its own context: the request's `guards` does not change who is in it."""
    for guards in (True, False):
        assert dict(ask("orders", by=["size"], guards=guards)) == {8: 4, 30: 2, 60: 3, None: 1}
        assert dict(ask("orders", by=["size_bin"], guards=guards)) == {0: 6, 50: 3, None: 1}
        assert dict(ask("orders", by=["half"], guards=guards)) == {1: 6, 2: 3, None: 1}
        assert dict(ask("orders", by=["shop_size"], guards=guards)) == {98: 9, None: 1}


def test_the_rows_behind_the_value_are_those_it_counts(con):
    """Behind the 138 stand Ann's order of 100, Cid's two and Dan's four; behind the 98 of the bare ranking Bob's three in her place."""
    engine = Engine(build(MODEL), con=con)
    for guards, who in ((True, {"Ann": 100, "Cid": 30, "Dan": 8}), (False, {"Bob": 60, "Cid": 30, "Dan": 8})):
        found: dict[str, int] = {}
        for name, _, amount in engine.rows({"measures": ["revenue@no_top"], "as_of": "2026-01-31", "guards": guards}, {}).rows:
            found[name] = found.get(name, 0) + amount
        assert found == who
