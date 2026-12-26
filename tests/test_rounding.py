"""`round` of a measure (SEMANTICS section 5, docs/design/rounding.md): the value an answer gives, once it is computed. Counted by hand."""
from __future__ import annotations

import copy

import pytest
from reference import Data, Evaluator

from maratus import Engine, ModelError, build

# shop, amount, cost, both DOUBLE: b's 0.1 + 0.2 is 0.30000000000000004, a's 0.3 is less; c and d lie on a half (1.005 is 1.00499999999999989 in binary)
SALES = [("a", 0.3, 0), ("b", 0.1, 0), ("b", 0.2, 0), ("c", 1.005, 0), ("d", -1.005, 0), ("e", 1.004, 0.996), ("f", 1.004, 0.0)]
RAW: dict = {
    "name": "till", "tables": {"rd_sales": {"key": "id"}},
    "facts": {"sales": {"table": "rd_sales", "date": "day"}}, "dimensions": {"shop": {"table": "rd_sales"}},
    "modifiers": {"first": {"filters": {"shop": ["a", "b", "c"]}}},
    "measures": {
        "raw": {"fact": "sales", "agg": "sum", "expr": "amount"}, "costs": {"fact": "sales", "agg": "sum", "expr": "cost", "round": 2},
        "revenue": {"fact": "sales", "agg": "sum", "expr": "amount", "round": 2}, "whole": {"fact": "sales", "agg": "sum", "expr": "amount", "round": 0},
        "profit": {"expr": "revenue - costs", "round": 2}, "loose": {"expr": "revenue - costs"},
        "per_shop": {"agg": "avg", "of": "revenue", "per": "shop", "round": 3}, "place": {"expr": "rank(revenue)"}, "raw_place": {"expr": "rank(raw)"}},
}
AS_OF = {"as_of": "2026-04-10"}
BY = {"by": ["shop"], **AS_OF}


@pytest.fixture(scope="module")
def ask(con, backend):
    """The rows of a request on the backend, equal to the reference's to the last digit of the measures that are rounded."""
    con.execute("CREATE OR REPLACE TABLE rd_sales AS SELECT n AS id, s AS shop, DATE '2026-04-01' AS day, CAST(a AS DOUBLE) AS amount, CAST(c AS DOUBLE) AS cost FROM (VALUES "
                + ", ".join(f"({n}, '{s}', {a}, {c})" for n, (s, a, c) in enumerate(SALES)) + ") r(n, s, a, c)")
    tables, model = backend.load(["rd_sales"]), build(RAW)

    def both(q: dict) -> list[tuple]:
        got = [tuple(r) for r in backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)]
        want = [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
        assert len(got) == len(want) and all(g == w or g == pytest.approx(w, rel=1e-12) for a, b in zip(got, want) for g, w in zip(a, b, strict=True)), (got, want)
        return got
    return both


def test_a_value_is_rounded_once_it_is_computed_a_half_away_from_zero(ask):
    """c is 1.005 and d -1.005: 1.01 and -1.01 (to even 1.0 and -1.0, as DuckDB's own round says of the binary value). e's profit is 0.008, so 0.01; of
    rounded parts, 1.00 - 1.00, it would be 0. The total is that of the rows, 2.608: 2.61, where the rounded rows add up to 2.60."""
    rows = ask({"measures": ["revenue", "profit", "whole"], **BY, "totals": True})
    assert [r[:3] for r in rows] == [("a", 0.3, 0.3), ("b", 0.3, 0.3), ("c", 1.01, 1.01), ("d", -1.01, -1.01), ("e", 1.0, 0.01), ("f", 1.0, 1.0), (None, 2.61, 1.61)]
    assert [r[3] for r in rows] == [0, 0, 1, -1, 1, 1, 3]        # of the total 2.608, not of the rows, 2


def test_a_formula_and_a_nested_measure_read_the_value_as_computed(ask):
    """2.608 over six shops is 0.435 to three places, of the rounded revenues (2.60) 0.433; `loose` has no `round`: e's is 0.008."""
    assert ask({"measures": ["per_shop"]}) == [(0.435,)]
    assert ask({"measures": ["loose"], **BY})[4][1] == pytest.approx(0.008, abs=1e-12)


def test_sort_limit_and_having_read_the_rounded_value(ask):
    """a and b are both 0.3: the key decides, a first; by the sums as added b's 0.30000000000000004 is the larger, and `limit` would keep it."""
    q = {"filters": {"shop": ["a", "b"]}, "sort": [["revenue", "desc"]], "limit": 1, **BY}
    assert ask({"measures": ["revenue"], **q}) == [("a", 0.3)]
    assert ask({"measures": ["raw"], **q, "sort": [["raw", "desc"]]})[0][0] == "b"
    assert [r[0] for r in ask({"measures": ["revenue"], "having": {"revenue": {"between": [1.01, 2]}}, **BY})] == ["c"]
    assert [r[0] for r in ask({"measures": ["raw"], "having": {"revenue": {"between": [1.01, 2]}}, **BY})] == ["c"]


def test_a_rank_compares_the_rounded_values(ask):
    """By revenue c is 1, e and f 2, a and b 4 each, d 6; by the sums as added b is before a."""
    assert [r[1:] for r in ask({"measures": ["place", "raw_place"], **BY})] == [(4, 5), (4, 4), (1, 1), (6, 6), (2, 2), (2, 2)]


def test_a_difference_is_rounded_and_a_ratio_is_not(ask):
    """a, b and c have 1.605 of 2.608: a share of 0.6154, not 0.62. Against the day before, without sales: 2.61 more."""
    q = {"measures": ["revenue@first", "revenue@share(first)", "revenue@delta(-1, day)"], "period": ["2026-04-01", "2026-04-01"]}
    assert ask(q) == [(1.61, pytest.approx(1.605 / 2.608, rel=1e-12), 2.61)]


def test_every_ratio_and_every_formula_over_a_rounded_measure_reads_it_as_computed(con, backend):
    """The till took 4.04 on the 1st and 5.79 on the 2nd (2.79 of it by card), in tenths 4.0 and 5.8. Against the day before 1.75 more, 1.8 in tenths, and 1.75 / 4.04 = 0.4332
    relatively: 0.4 if the ratio were rounded, 0.45 of the tenths. A share is 2.79 / 5.79 = 0.4819 (0.5, 0.4828), the days' mean 4.915 (4.9), a formula 5.79 / 4 = 1.4475 (1.45)."""
    con.execute("CREATE OR REPLACE TABLE rd_till AS SELECT * FROM (VALUES (1, DATE '2026-04-01', 'cash', 4.04), (2, DATE '2026-04-02', 'cash', 3.0), (3, DATE '2026-04-02', 'card', 2.79)) t(id, day, paid, amount)")
    raw = {"name": "till", "facts": {"sales": {"table": "rd_till", "date": "day"}}, "dimensions": {"paid": {"table": "rd_till"}}, "modifiers": {"card": {"filters": {"paid": "card"}}},
           "tables": {"rd_till": {"key": "id"}},
           "measures": {"took": {"fact": "sales", "agg": "sum", "expr": "CAST(amount AS DOUBLE)", "round": 1}, "mean": {"agg": "avg", "of": "took", "per": "day"}, "quarter": {"expr": "took / 4"},
                        "sign": {"expr": "rank(took@relative_change(-1, day))"}}}
    tables, model = backend.load(["rd_till"]), build(raw)
    asked = ["took", "took@delta(-1, day)", "took@relative_change(-1, day)", "took@share(card)", "quarter", "sign", "took@total(paid)@relative_change(-1, day)"]
    for q, want in (({"measures": asked, "by": ["day"], "period": ["2026-04-02", "2026-04-02"]}, [5.8, 1.8, 1.75 / 4.04, 2.79 / 5.79, 5.79 / 4, 1, 1.75 / 4.04]), ({"measures": ["mean"]}, [4.915]),
                    ({"measures": ["took@share(paid)"], "by": ["paid"], "filters": {"paid": "card"}}, [1.0])):
        q |= {"as_of": "2026-04-10"}
        (got,) = backend.query(Engine(model, tables, dialect=backend.name).compile(q).sql)
        (theirs,) = Evaluator(model, con, Data(model, con)).answer(q)
        assert list(got[len(q.get("by", [])):]) == pytest.approx(want, rel=1e-12) == list(theirs[len(q.get("by", [])):]), q


@pytest.mark.parametrize(("measure", "error"), [
    ({"fact": "sales", "agg": "count", "round": 2}, "a count is a whole number"), ({"agg": "count", "of": "raw", "per": "shop", "round": 0}, "a count is a whole number"),
    ({"expr": "raw > 1", "round": 2}, "true or false"), ({"fact": "sales", "agg": "sum", "expr": "amount", "round": 7}, "from 0 to 6"),
    ({"fact": "sales", "agg": "sum", "expr": "amount", "round": True}, "from 0 to 6"), ({"expr": "raw", "round": -2}, "from 0 to 6"),
    ({"fact": "sales", "agg": "min", "expr": "day", "round": 2}, "its value is a date"), ({"fact": "sales", "agg": "max", "expr": "CAST(day AS DATE)", "round": 0}, "its value is a date")])
def test_a_round_that_says_nothing_is_refused(measure, error):
    raw = copy.deepcopy(RAW)
    raw["measures"]["x"] = measure
    with pytest.raises(ModelError, match=error):
        build(raw)


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_it_is_written_for_every_database(dialect):
    sql = Engine(build(RAW), dialect=dialect).compile({"measures": ["revenue", "per_shop", "place"], **BY, "totals": True, "sort": [["revenue", "desc"]], "limit": 3}).sql
    assert "100" in sql


def test_a_feature_table_has_the_values_of_the_answers(con, ask):
    """One scan of the fact for both dates (features_scan.py): b is 0.3 on each, as in an answer, not 0.30000000000000004."""
    rows = Engine(build(RAW), con=con).features({"measures": ["revenue", "profit"], "by": ["shop"]}, ["2026-04-03", "2026-04-10"]).rows
    assert [r[2:] for r in rows if r[1] in ("b", "c", "e")] == [(0.3, 0.3), (1.01, 1.01), (1.0, 0.01)] * 2


def test_what_reads_the_numbers_on_has_them_as_computed(con, ask):
    """The groups of the invariants add up to the total, 2.608, and the difference's parts to the difference 2.608 - 1.605 = 1.003; rounded, neither would."""
    engine = Engine(build(RAW), con=con)
    report = engine.invariants(only=["total = groups", "formula"])
    assert report.ok, str(report)
    b = engine.difference({"measures": ["revenue@first"], **AS_OF}, {"measures": ["revenue"], **AS_OF})
    assert b.rows[-1][-1] == pytest.approx(2.608, abs=1e-12)
    moved = engine.change_by({"measures": ["revenue"], "period": ["2026-04-01", "2026-04-01"], **AS_OF}, "shop").dicts()
    assert next(r for r in moved if r["shop"] == "c")["change"] == pytest.approx(1.005, abs=1e-12)
