"""`round` of a measure (SEMANTICS section 5, docs/design/rounding.md): the value an answer gives, once it is computed. Counted by hand."""
from __future__ import annotations

import copy

import duckdb
import pytest
import sqlglot
from reference import Data, Evaluator

from maratus import Engine, ModelError, QueryError, build
from maratus.walks import rewritten
from maratus.whole_numbers import TO_WHOLE, to_whole

# shop, amount, cost, both DOUBLE: b's 0.1 + 0.2 is 0.30000000000000004, a's 0.3 is less; c and d lie on a half (1.005 is 1.00499999999999989 in binary)
SALES = [("a", 0.3, 0), ("b", 0.1, 0), ("b", 0.2, 0), ("c", 1.005, 0), ("d", -1.005, 0), ("e", 1.004, 0.996), ("f", 1.004, 0.0)]
RAW: dict = {
    "name": "till", "tables": {"rd_sales": {"key": "id"}},
    "facts": {"sales": {"table": "rd_sales", "date": "day"}}, "dimensions": {"shop": {"table": "rd_sales"}},
    "modifiers": {"first": {"filters": {"shop": ["a", "b", "c"]}}},
    "measures": {
        "raw": {"fact": "sales", "agg": "sum", "expr": "amount"}, "costs": {"fact": "sales", "agg": "sum", "expr": "cost", "round": 2},
        "revenue": {"fact": "sales", "agg": "sum", "expr": "amount", "round": 2}, "whole": {"fact": "sales", "agg": "sum", "expr": "amount", "round": 0},
        "top": {"fact": "sales", "agg": "max", "expr": "amount", "round": 0},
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


def test_round_in_a_formula_is_the_round_of_a_measure(con, backend):
    """543 orders / 200 = 2.715, 2.71499999999999986 in binary: 2.72 by `round: 2`, and 2.72 by a formula, of the model, of a request and in a guard (by DuckDB's own round 2.71). -1.005: -1.01.
    1250 to hundreds is 1300, -50 to hundreds -100. 0.29 * 100 is 28.999999999999996: floor and trunc 29 (the database's 28), 0.07 * 100 is 7.000000000000001: ceil 7 (8); 28.9 is cut to 28 and raised to 29."""
    con.execute("CREATE OR REPLACE TABLE rd_values AS SELECT * FROM (VALUES (1, 'a', DATE '2026-04-01', CAST(543 AS DOUBLE)), (2, 'b', DATE '2026-04-01', -201), (3, 'c', DATE '2026-04-01', 29), "
                "(4, 'd', DATE '2026-04-01', 7), (5, 'e', DATE '2026-04-01', 28.9), (6, 'f', DATE '2026-04-01', 1250), (7, 'g', DATE '2026-04-01', -50)) t(id, shop, day, n)")
    hundredths = "n * 0.01 * 100"       # 0.29 * 100 and 0.07 * 100 as doubles
    raw = {"name": "till", "tables": {"rd_values": {"key": "id"}}, "facts": {"v": {"table": "rd_values", "date": "day"}}, "dimensions": {"shop": {"table": "rd_values"}},
           "measures": {"n": {"fact": "v", "agg": "sum", "expr": "n"}, "key": {"expr": "n / 200", "round": 2}, "written": {"expr": "round(n / 200, 2)"}, "tens": {"expr": "round(n, -2)"},
                        "down": {"expr": f"floor({hundredths})"}, "up": {"expr": f"ceil({hundredths})"}, "cut": {"expr": f"trunc({hundredths})"}, "cut1": {"expr": f"trunc({hundredths} / 10, 1)"},
                        "guarded": {"expr": "n", "guard": "round(n / 200, 2) >= 2.72"}}}
    tables, model = backend.load(["rd_values"]), build(raw)
    q = {"measures": ["key", "written", "asked", "tens", "down", "up", "cut", "cut1", "guarded"], "formulas": {"asked": "round(n / 200, 2)"}, "by": ["shop"], "as_of": "2026-04-10"}
    got = [tuple(r)[1:] for r in backend.query(Engine(model, tables, dialect=backend.name).compile(q).sql)]
    assert got == [(2.72, 2.72, 2.72, 500, 543, 543, 543, 54.3, 543), (-1.01, -1.01, -1.01, -200, -201, -201, -201, -20.1, None), (0.15, 0.15, 0.15, 0, 29, 29, 29, 2.9, None),
                   (0.04, 0.04, 0.04, 0, 7, 7, 7, 0.7, None), (0.14, 0.14, 0.14, 0, 28, 29, 28, 2.8, None), (6.25, 6.25, 6.25, 1300, 1250, 1250, 1250, 125, 1250), (-0.25, -0.25, -0.25, -100, -50, -50, -50, -5, None)]
    assert [tuple(r)[1:] for r in Evaluator(model, con, Data(model, con)).answer(q)] == got


def test_a_whole_number_past_a_trillion_is_its_own_floor(con):
    """A double of 10^12 times 10^6 and back may be the one below it: floor(round(x, 6)) of some of these is 1 less."""
    got = con.execute("SELECT count(*) FROM (SELECT CAST(1000000000000 + 7 * i AS DOUBLE) AS x FROM range(100000) r(i)) WHERE "
                      + " OR ".join(f"{rewritten(sqlglot.parse_one(f, read='duckdb'), to_whole, *TO_WHOLE).sql('duckdb')} <> x" for f in ("floor(x)", "ceil(x)", "trunc(x)", "round(x)"))).fetchone()
    assert got == (0,)


@pytest.mark.parametrize("text", ["round(raw, raw)", "round(raw, 1.5)", "round(raw, 16)", "round(raw, -16)", "round(raw, 1 + 1)"])
def test_the_places_of_a_round_are_written_as_a_number(text):
    """An n computed is an error of DuckDB alone (round(DOUBLE, BIGINT)), after the statement is sent."""
    with pytest.raises(QueryError, match="n is a whole number from -15 to 15"):
        Engine(build(RAW)).compile({"measures": ["x"], "formulas": {"x": text}, **AS_OF})
    with pytest.raises(ModelError, match="n is a whole number from -15 to 15"):
        build({**RAW, "measures": {**RAW["measures"], "x": {"expr": text}}})


def _apart(con, q: dict) -> tuple[tuple, list[str]]:
    r = Engine(build(RAW), con=con).run({**AS_OF, **q})
    return r.rows, [str(n) for n in r.notes if n.code == "TOTAL_ROUNDED"]


def test_a_rounded_total_that_is_not_the_sum_of_the_rounded_rows_says_so(con, ask):
    """0.3 + 0.3 + 1.01 - 1.01 + 1.00 + 1.00 = 2.60 beside 2.61 (2.608); in whole numbers 0 + 0 + 1 - 1 + 1 + 1 = 2 beside 3."""
    rows, notes = _apart(con, {"measures": ["revenue", "asked"], "formulas": {"asked": "round(raw, 0)"}, **BY, "totals": True})
    assert rows[-1][1:3] == (2.61, 3)
    assert [n.split(": each")[0] for n in notes] == ["revenue: the rows shown add up to 2.60 and the totals row has 2.61", "asked: the rows shown add up to 2 and the totals row has 3"]
    assert "to 2 decimal places by itself" in notes[0] and "to a whole number by itself" in notes[1]


def test_rounded_rows_that_add_up_or_were_never_to_be_added_up_say_nothing(con, ask):
    """e and f: 1.00 + 1.00 is 2.00 beside 2.01, said; a, b and c: 0.30 + 0.30 + 1.01 = 1.61, the total. A ratio, a rank, a largest amount (0 + 0 + 1 - 1 + 1 + 1 = 2 beside 1); no totals; and rows `limit` or `having` leave out, but not where the total counts the rows shown
    (e and f, 2.01) or `others` holds the rest."""
    said = lambda q: len(_apart(con, {**BY, "totals": True, **q})[1])
    assert said({"measures": ["revenue"], "filters": {"shop": ["e", "f"]}}) == 1
    assert said({"measures": ["revenue"], "filters": {"shop": ["a", "b", "c"]}}) == 0
    assert said({"measures": ["mean", "place", "top"], "formulas": {"mean": "round(raw / nullif(costs, 0), 2)"}}) == 0
    assert said({"measures": ["revenue"], "totals": False}) == 0
    assert said({"measures": ["revenue"], "having": {"revenue": {"between": [0.9, 1.005]}}}) == 0
    assert said({"measures": ["revenue"], "having": {"revenue": {"between": [0.9, 1.005]}}, "totals": "shown"}) == 1
    top = {"measures": ["revenue"], "filters": {"shop": ["a", "e", "f"]}, "sort": [["revenue", "desc"]], "limit": 2}
    assert (said(top), said({**top, "others": True})) == (0, 1)


def test_a_rounded_subtotal_is_looked_at_too(con):
    """North 1.004 + 1.004 = 2.008: 2.00 beside 2.01; south 0.3 + 0.4 = 0.7. The grand total 2.708 is 2.71 beside 2.70, and is the one told."""
    con.execute("CREATE OR REPLACE TABLE rd_sales AS SELECT * FROM (VALUES (1, 'a', 'north', DATE '2026-04-01', 1.004e0), (2, 'b', 'north', DATE '2026-04-01', 1.004e0), (3, 'c', 'south', DATE '2026-04-01', 0.3e0), "
                "(4, 'd', 'south', DATE '2026-04-01', 0.4e0)) t(id, shop, side, day, amount)")
    engine = Engine(build({**RAW, "dimensions": {**RAW["dimensions"], "side": {"table": "rd_sales"}}, "measures": {"revenue": RAW["measures"]["revenue"]}}), con=con)
    q = {"measures": ["revenue"], "by": ["side", "shop"], "subtotals": ["side"], **AS_OF}
    told = lambda q: [str(n).split(": each")[0] for n in engine.run(q).notes if n.code == "TOTAL_ROUNDED"]
    assert told(q) == ["revenue: the rows shown add up to 2.00 and their subtotal (side north) has 2.01"]
    assert told({**q, "totals": True}) == ["revenue: the rows shown add up to 2.70 and the totals row has 2.71 (and 1 more total differs so)"]


def test_a_total_over_rows_the_answer_leaves_out_is_not_said_to_be_rounded(con):
    """5.00 is shown, 0.01 is left out by `having`, by `limit`: the total 5.01 is another by that row, not by the rounding."""
    con.execute("CREATE OR REPLACE TABLE rd_sales AS SELECT * FROM (VALUES (1, 'big', DATE '2026-04-01', 5e0), (2, 'tiny', DATE '2026-04-01', 0.01e0)) t(id, shop, day, amount)")
    engine = Engine(build({**RAW, "measures": {"revenue": RAW["measures"]["revenue"]}}), con=con)
    for more in ({"having": {"revenue": {"between": [1, 9]}}}, {"sort": [["revenue", "desc"]], "limit": 1}):
        r = engine.run({"measures": ["revenue"], **BY, "totals": True, **more})
        assert [x[1] for x in r.rows] == [5, 5.01] and not [n for n in r.notes if n.code == "TOTAL_ROUNDED"], more


UNITS: dict = {**RAW, "units": {"EUR": {"round": 2}},
               "measures": {"took": {"fact": "sales", "agg": "sum", "expr": "amount", "unit": "EUR"}, "spent": {"fact": "sales", "agg": "sum", "expr": "cost", "unit": "EUR"},
                            "kilos": {"fact": "sales", "agg": "sum", "expr": "amount * 3", "unit": "kg"}, "bare": {"fact": "sales", "agg": "sum", "expr": "amount"}, "sold": {"fact": "sales", "agg": "count", "unit": "EUR"},
                            "profit": {"expr": "took - spent"}, "tax": {"expr": "0.2 * took"}, "mean": {"agg": "avg", "of": "took", "per": "shop"}, "fine": {"fact": "sales", "agg": "sum", "expr": "amount", "unit": "EUR", "round": 3},
                            "price": {"expr": "took / kilos"}, "part": {"expr": "spent / took"}, "mixed": {"expr": "took + bare"}, "mixed_twice": {"expr": "mixed + spent"}, "large": {"expr": "CASE WHEN n_sold > 2 THEN took ELSE 0 END"}, "n_sold": {"fact": "sales", "agg": "count"}, "big": {"expr": "took > 1"}}}


def test_the_places_of_a_unit_hold_for_every_measure_in_it():
    """Money and what adds, scales or averages it; not a count, a price, a ratio, a flag, a sum with a part of no unit, nor where a measure has its own places."""
    given = {n: x.places for n, x in build(UNITS).measures.items()}
    assert given == {"took": 2, "spent": 2, "profit": 2, "tax": 2, "mean": 2, "fine": 3, "kilos": None, "bare": None, "sold": None, "price": None, "part": None, "mixed": None, "mixed_twice": None, "large": 2, "n_sold": None, "big": None}


def test_money_is_rounded_by_its_unit_as_by_its_own_key(con, backend):
    """c 1.005: 1.01, its tax 0.201: 0.20, its price 1.005 / 3.015 as computed. e 1.004 - 0.996 = 0.008: 0.01. The mean of six shops, 2.608 / 6 = 0.43466: 0.43. A formula of the request writes its own round."""
    con.execute("CREATE OR REPLACE TABLE rd_sales AS SELECT n AS id, s AS shop, DATE '2026-04-01' AS day, CAST(a AS DOUBLE) AS amount, CAST(c AS DOUBLE) AS cost FROM (VALUES "
                + ", ".join(f"({n}, '{s}', {a}, {c})" for n, (s, a, c) in enumerate(SALES)) + ") r(n, s, a, c)")
    tables, model = backend.load(["rd_sales"]), build(UNITS)

    def rows(q: dict) -> list[tuple]:
        got = [tuple(r) for r in backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)]
        want = [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
        assert [x[:1] for x in got] == [x[:1] for x in want] and [x[1:] for x in got] == [pytest.approx(x[1:], rel=1e-12) for x in want]
        return got
    by_shop = {r[0]: r[1:] for r in rows({"measures": ["took", "profit", "tax", "price", "asked"], "formulas": {"asked": "took - spent"}, "by": ["shop"]})}
    assert by_shop["c"][:3] == (1.01, 1.01, 0.2) and by_shop["c"][3] == pytest.approx(1 / 3, rel=1e-12)
    assert by_shop["e"][:3] == (1.0, 0.01, 0.2) and by_shop["e"][4] == pytest.approx(0.008, abs=1e-12)
    assert rows({"measures": ["mean"]}) == [(0.43,)]


@pytest.mark.parametrize(("units", "error"), [
    ({"USD": {"round": 2}}, "unit USD: no measure has values in it: the units declared are EUR, kg"), ({"EUR": {"round": 7}}, "unit EUR: round: .* from 0 to 6"), ({"EUR": {}}, "unit EUR: say what holds"),
    ({"EUR": {"places": 2}}, "unit EUR: unknown key 'places'"), ({"EUR": 2}, "unit EUR: expected a mapping"), ([1], "units: expected a mapping")])
def test_units_that_say_nothing_are_refused(units, error):
    with pytest.raises(ModelError, match=error):
        build({**UNITS, "units": units})


@pytest.mark.parametrize("value", [141000000000000, -141000000000000, 99999999999999.98, 1234567890123.45, 9007199254740992])
def test_a_sum_of_trillions_keeps_its_digits(value):
    """141 trillion (a year's sales in rupiah) to two places is itself: times 10^8 and back it came out as 140999999999999.97, by the measure's `round` and by the formula's."""
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (day DATE, amount DOUBLE)")
    con.execute("INSERT INTO sales VALUES (DATE '2026-01-01', ?)", [value])
    engine = Engine.from_dict({"facts": {"sales": {"date": "day"}}, "measures": {"plain": {"fact": "sales", "agg": "sum", "expr": "amount"},
                                                                                   "shown": {"fact": "sales", "agg": "sum", "expr": "amount", "round": 2}}}, con=con)
    assert engine.run({"measures": ["shown", "f"], "formulas": {"f": "round(plain, 2)"}, "as_of": "2026-02-01"}).rows[0][:2] == (value, value)
