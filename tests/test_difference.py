"""Why two numbers differ: the difference between two requests (docs/design/difference.md). Each step against SQL written by
hand or against the reference evaluator, on every database; the parts against Shapley's definition (the average over
every order of the differences), computed here by going through the orders, not by the engine's formula."""
from __future__ import annotations

import itertools
import math
from pathlib import Path

import jsonschema
import pytest
from conftest import MODEL, known, said, shop_engine
from reference import Evaluator, with_roles

from maratus import Engine, QueryError, answer_schema
from maratus.difference import MAX_DIFFERENCES, compile_difference, difference_rows, shapley
from maratus.model import load

AS_OF = "2026-04-01"
STORE = Path(__file__).resolve().parents[1] / "bench" / "store" / "model.yaml"


def by_orders(values: dict[frozenset[int], float], k: int) -> list[float]:
    """Shapley's definition: each difference's change when it is switched, averaged over every order of the k."""
    parts = [0.0] * k
    orders = list(itertools.permutations(range(k)))
    for order in orders:
        done: frozenset[int] = frozenset()
        for i in order:
            parts[i] += (values[done | {i}] - values[done]) / len(orders)
            done |= {i}
    return parts


def subsets(k: int) -> list[frozenset[int]]:
    """The steps as sets of differences taken from the end, in the order of their bits (step `on` holds bit j)."""
    return [frozenset(j for j in range(k) if on >> j & 1) for on in range(1 << k)]


def compared(backend, start: dict, end: dict | None = None):
    """The difference's rows on the backend, and its compiled statement."""
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, start, end, engine.tables, engine.dialect)
    columns, rows, notes = difference_rows(b, backend.query(b.sql))
    return b, columns, rows, notes


@pytest.mark.parametrize("k", [1, 2, 3, 4, 6])
def test_shapley_is_the_average_over_every_order(k):
    """The engine's weights over subsets give what going through all k! orders gives, and the parts add up to the
    difference of the last step and the first."""
    values = [math.sin(on * 7.3 + k) * 1000 + on * on for on in range(1 << k)]
    want = by_orders(dict(zip(subsets(k), values)), k)
    got = shapley(values, k)
    assert got == pytest.approx(want, rel=1e-12, abs=1e-9)
    assert sum(got) == pytest.approx(values[-1] - values[0], rel=1e-12)
    assert shapley([1.0, None], 1) is None


# revenue of February against revenue@paid of February and March in Germany, by the channel that brought the customer:
# each of the 8 steps written by hand, with the channel of the order (paid) and the customer's country
STEPS = """SELECT ca2.channel AS k,
  {cells}
FROM orders o JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id
LEFT JOIN campaigns ca2 ON ca2.campaign_id = cu.acq_campaign_id GROUP BY GROUPING SETS ((ca2.channel), ())"""


def _cell(on: int) -> str:
    conds = ["o.order_date BETWEEN DATE '2026-02-01' AND DATE '" + ("2026-03-31" if on & 4 else "2026-02-28") + "'"]
    conds += ["ca.channel = 'paid'"] * bool(on & 1) + ["cu.country = 'DE'"] * bool(on & 2)
    return f"coalesce(sum(o.amount) FILTER (WHERE {' AND '.join(conds)}), 0)"


def test_three_differences_that_interact_split_by_shapley(con, backend):
    """The measure's filter modifier, a filter of the request and the period: three differences, eight steps in one
    statement. Each step equals SQL written by hand; the parts are Shapley's, they add up to end - start in every row
    (the totals row too), and they are not the parts of the difference taken in one order (the differences interact: the
    paid German orders of March count for all three)."""
    start = {"measures": ["revenue"], "by": ["acq_channel"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF, "totals": True}
    end = {**start, "measures": ["revenue@paid"], "period": ["2026-02-01", "2026-03-31"], "filters": {"country": "DE"}}
    b, columns, rows, notes = compared(backend, start, end)
    assert columns == ("acq_channel", "step", "part", "value", "is_total")
    assert [d.label for d in b.differences] == ["measure: @paid added", "filters: country in (DE) added",
                                                "period: 2026-02-01 to 2026-02-28 -> 2026-02-01 to 2026-03-31"]
    assert [n.code for n in said(notes, backend)] == ["DIFFERENCE_PARTS"]
    want = con.execute(STEPS.format(cells=", ".join(_cell(on) for on in range(8)))).fetchall()
    assert len(rows) == 5 * len(want) == 15
    for w, (j, key) in zip(sorted(want, key=lambda r: (r[0] is None, r[0])), enumerate([("organic", False), ("paid", False), (None, True)])):
        got = rows[5 * j:5 * j + 5]
        assert all((r[0], r[-1]) == key for r in got)
        assert [r[1] for r in got] == [0, 1, 2, 3, 4]
        values = [float(v) for v in w[1:]]
        parts = by_orders(dict(zip(subsets(3), values)), 3)
        assert [r[3] for r in got] == pytest.approx([values[0], *parts, values[7]], rel=1e-9)
        assert sum(r[3] for r in got[1:4]) == pytest.approx(got[4][3] - got[0][3], rel=1e-12)
        one_order = [values[1] - values[0], values[3] - values[1], values[7] - values[3]]
        assert max(abs(p - q) for p, q in zip(parts, one_order)) > 100


@pytest.mark.parametrize("start, end", [
    ({"measures": ["arpu@D7", "arpu@D30@no_whales"], "by": ["cohort_month"]}, None),
    ({"measures": ["aov"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "filters": {"channel": "paid"}},
     {"measures": ["aov@de"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "filters": {"and": [{"channel": ["paid", "organic"]}]}}),
    ({"measures": ["orders@completed"], "by": ["country"]}, {"measures": ["orders"], "by": ["country"], "cohort": ["2026-01-01", "2026-02-28"]}),
])
def test_every_step_is_the_reference_s_answer(con, backend, start, end):
    """Life windows, a trim, a ratio, a condition that changes, a cohort: each step a request the reference evaluator
    answers, written out here, the parts Shapley's over those answers."""
    start = {"as_of": AS_OF, **start}
    end = None if end is None else {"as_of": AS_OF, **end}
    steps = {
        "arpu@D7": [{"measures": ["arpu@D7"]}, {"measures": ["arpu@D30"]}, {"measures": ["arpu@D7@no_whales"]}, {"measures": ["arpu@D30@no_whales"]}],
        "aov": [{"measures": ["aov"], "filters": {"channel": "paid"}}, {"measures": ["aov@de"], "filters": {"channel": "paid"}},
                {"measures": ["aov"], "filters": {"and": [{"channel": ["paid", "organic"]}]}}, {"measures": ["aov@de"], "filters": {"and": [{"channel": ["paid", "organic"]}]}}],
        "orders@completed": [{"measures": ["orders@completed"]}, {"measures": ["orders"]}, {"measures": ["orders@completed"], "cohort": ["2026-01-01", "2026-02-28"]},
                             {"measures": ["orders"], "cohort": ["2026-01-01", "2026-02-28"]}],
    }[start["measures"][0]]
    common = {k: v for k, v in start.items() if k not in ("measures", "filters")}
    answers = [{tuple(r[:-1]): r[-1] for r in Evaluator(with_roles(load(MODEL)), con).answer({**common, **s})} for s in steps]
    b, _, rows, _ = compared(backend, start, end)
    assert len(b.differences) == 2
    keys = sorted({k for a in answers for k in a}, key=lambda k: tuple((v is None, v) for v in k))
    assert len(rows) == 4 * len(keys)
    for j, key in enumerate(keys):
        got = rows[4 * j:4 * j + 4]
        assert all(tuple(r[:len(key)]) == key for r in got)
        values = [a.get(key) for a in answers]
        if any(v is None for v in values):
            assert [r[-2] for r in got[1:3]] == [None, None]
            continue
        values = [float(v) for v in values]
        assert [r[-1] for r in got] == pytest.approx([values[0], *by_orders(dict(zip(subsets(2), values)), 2), values[3]], rel=1e-9, abs=1e-9)


def test_a_row_a_step_has_not_is_0_for_a_sum_and_empty_for_a_ratio(con):
    """By country, revenue against revenue in Germany: the other countries have no row in the end request, so their end
    is 0 (a sum over no rows) and their part the whole of their revenue. A ratio has no value over no rows: its
    parts there are empty, with a note naming the step."""
    engine = Engine.from_file(MODEL, con=con)
    result = engine.difference({"measures": ["revenue"], "by": ["country"], "as_of": AS_OF}, {"measures": ["revenue"], "by": ["country"], "filters": {"country": "DE"},
                                                                                             "as_of": AS_OF})
    want = dict(known(con, AS_OF).execute("SELECT cu.country, sum(o.amount) FROM orders o LEFT JOIN customers cu USING (customer_id) GROUP BY 1").fetchall())
    rows = {(r[0], r[1]): r[3] for r in result.rows}
    assert {k for k, _ in rows} == set(want)
    for country, v in want.items():
        assert rows[country, 0] == pytest.approx(float(v))
        assert rows[country, 2] == pytest.approx(float(v) if country == "DE" else 0.0, abs=1e-9)
        assert rows[country, 1] == pytest.approx(rows[country, 2] - rows[country, 0], abs=1e-9)
    ratio = engine.difference({"measures": ["aov"], "by": ["country"], "as_of": AS_OF}, {"measures": ["aov"], "by": ["country"], "filters": {"country": "DE"},
                                                                                     "as_of": AS_OF})
    parts = {r[0]: r[3] for r in ratio.rows if r[1] == 1}
    assert parts["DE"] == pytest.approx(0.0, abs=1e-9) and parts["FR"] is None
    assert ratio.notes[-1].code == "DIFFERENCE_EMPTY" and "the end request" in ratio.notes[-1]


def test_what_is_one_difference(engine):
    """A relative period and its dates are one period; a filter and the same condition under `and` are one condition; a
    condition on one dimension that changes, and a life window for another, are one difference each; a
    modifier no other replaces is added or removed."""
    def labels(start, end):
        return [d.label for d in compile_difference(engine.model, {"as_of": AS_OF, **start}, {"as_of": AS_OF, **end}).differences]
    assert labels({"measures": ["revenue"], "period": "last 1 month"}, {"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"]}) == []
    assert labels({"measures": ["revenue"], "period": "last 1 month"}, {"measures": ["revenue"], "period": "last 1 month", "as_of": "2026-05-01"}) == [
        "period: 2026-03-01 to 2026-03-31 -> 2026-04-01 to 2026-04-30", "as_of: 2026-04-01 -> 2026-05-01"]
    assert labels({"measures": ["revenue"], "filters": {"country": "DE"}}, {"measures": ["revenue"], "filters": {"and": [{"country": "DE"}]}}) == []
    assert labels({"measures": ["revenue@D7@paid"], "filters": {"country": "DE", "channel": "paid"}},
                  {"measures": ["revenue@D30@no_whales"], "filters": {"country": ["DE", "FR"], "or": [{"country": "FR"}, {"channel": "organic"}]}}) == [
        "measure: @D7 -> @D30", "measure: @paid removed", "measure: @no_whales added", "filters: country in (DE) -> country in (DE, FR)",
        "filters: channel in (paid) removed", "filters: country in (FR) or channel in (organic) added"]
    # a key of an axis in `filters` (taken since 12 Dec 2026) is a condition as a dimension is: it was a KeyError
    assert len(labels({"measures": ["revenue"], "by": ["account_week"]},
                      {"measures": ["revenue"], "by": ["account_week"], "filters": {"account_week": {"between": [0, 3]}}})) == 1


def test_two_measures_name_the_rows_one_leaves_out():
    """On the store model: revenue against the revenue of orders, a sum per session; the part says which rows the
    second leaves out (bench/store/README.md)."""
    b = compile_difference(load(STORE), {"measures": ["revenue", "order_revenue"], "period": ["2020-04-01", "2020-04-30"], "as_of": "2020-04-30"})
    assert [d.label for d in b.differences] == [("measure: revenue -> order_revenue (sum of price of purchases -> sum per order of revenue: "
                                                 "rows with no order are left out of order_revenue)")]


def test_the_measure_s_differences_are_one_part_when_their_steps_cannot_be_computed(con):
    """orders@D7 against a funnel's step: a funnel's step takes no life window, so the step purchase.bought@D7 is
    refused; the difference takes the measure's two differences as one part, the whole difference, and says why."""
    engine = Engine.from_file(MODEL, con=con)
    result = engine.difference({"measures": ["orders@D7"], "as_of": AS_OF}, {"measures": ["purchase.bought"], "as_of": AS_OF})
    assert [r[1] for r in result.rows] == ["start: orders@D7", "measure: orders@D7 -> purchase.bought", "end: purchase.bought"]
    start, part, end = (r[2] for r in result.rows)
    assert start == con.execute(f"""SELECT count(*) FROM orders o JOIN customers c USING (customer_id)
                                    WHERE c.first_order_date <= DATE '{AS_OF}' - 6 AND o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6""").fetchone()[0]
    assert end == Evaluator(with_roles(load(MODEL)), con).answer({"measures": ["purchase.bought"], "as_of": AS_OF})[0][0]
    assert part == pytest.approx(end - start)
    joined = [n for n in result.notes if n.code.startswith("DIFFERENCE")]
    assert [n.code for n in joined] == ["DIFFERENCE_JOINED"] and "a funnel's step takes" in joined[0]


@pytest.mark.parametrize("start, end, said", [
    ({"measures": ["revenue"]}, {"measures": ["orders"]}, "orders is a count and revenue a value"),
    ({"measures": ["revenue"], "sort": "revenue"}, {"measures": ["revenue@paid"]}, "takes no sort"),
    ({"measures": ["revenue"], "limit": 3}, {"measures": ["revenue@paid"]}, "takes no limit"),
    ({"measures": ["revenue"], "by": ["country"]}, {"measures": ["revenue@paid"], "by": ["channel"]}, "differ in `by`"),
    ({"measures": ["revenue"], "by": ["country"], "totals": True}, {"measures": ["revenue@paid"], "by": ["country"]}, "differ in `totals`"),
    ({"measures": ["revenue", "orders"], "by": ["country"]}, None, "is a count"),
    ({"measures": ["revenue"]}, None, "differences its two measures"),
    ({"measures": ["revenue", "aov"]}, {"measures": ["revenue"]}, "names one measure"),
    ({"measures": ["f"], "formulas": {"f": "revenue * 2"}}, {"measures": ["f"], "formulas": {"f": "revenue * 3"}}, "has two texts"),
    ({"measures": ["revenue@paid@D7@no_whales"], "filters": {"country": "DE", "channel": "paid"}, "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-03-01"},
     {"measures": ["revenue"], "cohort": ["2026-01-01", "2026-01-31"]}, f"at most {MAX_DIFFERENCES}"),
    ({"measures": ["revenue"], "by": ["countryy"]}, {"measures": ["revenue"], "by": ["countryy"]}, "the start request: unknown dimension"),
])
def test_what_a_difference_refuses(engine, start, end, said):
    with pytest.raises(QueryError, match=said):
        compile_difference(engine.model, start, end)


def test_a_model_that_merges_small_groups_is_refused_unless_the_request_says_not_to():
    from dataclasses import replace
    model = replace(load(MODEL), min_group="buyers >= 20")
    with pytest.raises(QueryError, match="min_group"):
        compile_difference(model, {"measures": ["revenue", "revenue@paid"], "by": ["country"]})
    assert compile_difference(model, {"measures": ["revenue", "revenue@paid"], "by": ["country"], "min_group": False}).differences


def test_the_mcp_tool_and_the_command_line_answer_a_difference(con, tmp_path, capsys):
    """The command line prints the difference; the engine's answer is the same shape as any answer."""
    from maratus.__main__ import main
    path = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in ("orders", "customers", "campaigns"):
        con.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    con.execute("DETACH f")
    assert main(["difference", str(MODEL), str(path), "--request", '{"measures": ["revenue", "revenue@paid"], "as_of": "2026-04-01"}']) == 0
    out = capsys.readouterr().out
    assert "start: revenue" in out and "measure: @paid added" in out and "end: revenue@paid" in out
    d = Engine.from_file(MODEL, con=con).difference({"measures": ["revenue", "revenue@paid"], "as_of": AS_OF}).to_dict()
    assert [(c["name"], c["role"]) for c in d["columns"]] == [("step", "key"), ("part", "key"), ("value", "measure")]
    jsonschema.Draft202012Validator(answer_schema()).validate(d)
