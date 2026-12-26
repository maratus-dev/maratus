"""INTERVAL_FEW_ENTITIES: the rows of a sum or an average over groups that fewer than 100 entities stand behind (docs/design/noise.md, step
25). What counts is the entities of the row, all of its groups together: not the entities of each group, not the rows of the
fact, not a pair of an entity and a group."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

import duckdb
import pytest
import yaml
from conftest import MODEL
from hypothesis import event, given, settings
from hypothesis import strategies as st

from maratus import Engine, build

CODE = "INTERVAL_FEW_ENTITIES"
MODEL_OF_MONTHS = {
    "name": "few", "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"buys": {"table": "buys", "date": "day", "entity": "id"}},
    "dimensions": {"shop": {"table": "buys", "expr": "shop"}}, "modifiers": {"s0": {"filters": {"shop": ["s0"]}}},
    "measures": {"buyers": {"fact": "buys", "agg": "count_distinct", "expr": "id"}, "revenue": {"fact": "buys", "agg": "sum", "expr": "amount"}, "aov": {"fact": "buys", "agg": "avg", "expr": "amount"},
                 "shop_aov": {"agg": "avg", "of": "aov", "per": "shop"}, "shop_revenue": {"agg": "avg", "of": "revenue", "per": "shop"},
                 "all_shops": {"agg": "sum", "of": "aov", "per": "shop"}, "sum_revenue": {"agg": "sum", "of": "revenue", "per": "shop"},
                 "gap": {"expr": "shop_aov - shop_aov@s0"}, "shops": {"agg": "count", "of": "revenue", "per": "shop"},
                 "person_aov": {"agg": "avg", "of": "aov", "per": "entity"}, "top_shop": {"agg": "max", "of": "revenue", "per": "shop"}},
}
# month -> (people, the shops each buys in, orders in each). Entities behind the row: 100, 99, 30, 150
MONTHS = {1: (100, lambda p: [p]),                      # a shop for each person: groups of one, 100 entities: enough
          2: (99, lambda p: [p % 3, 3 + p % 3]),        # groups of 33, 198 pairs of a person and a shop, 99 people: few
          3: (30, lambda p: [p % 3] * 10),              # 300 orders of 30 people: few
          4: (150, lambda p: [p % 40])}                 # groups of three or four: enough


def _few_engine(buys: list[tuple] | None = None) -> Engine:
    con = duckdb.connect()
    buys = buys or [(p, dt.date(2026, m, 5), f"s{s}", float(10 + (7 * p + 3 * s + k) % 31)) for m, (n, shops) in MONTHS.items() for p in range(n) for k, s in enumerate(shops(p))]
    con.execute("CREATE TABLE people AS SELECT range AS id, DATE '2026-01-01' AS first_day FROM range(150)")
    con.execute("CREATE TABLE buys (id BIGINT, day DATE, shop VARCHAR, amount DOUBLE)")
    con.executemany("INSERT INTO buys VALUES (?, ?, ?, ?)", buys)
    return Engine(build(MODEL_OF_MONTHS), con=con)


ASKED = {"by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30", "intervals": True}


def test_the_entities_of_the_row_decide_not_those_of_a_group():
    """February (99 people, 198 pairs of a person and a shop) and March (30 people, 300 orders) are few; January has 100 people, each alone in
    a shop, April 150 in 40 shops: not few, however small their groups. By the size of a group January and April would be named,
    by pairs or rows neither February nor March."""
    r = _few_engine().run({**ASKED, "measures": ["shop_aov", "all_shops", "shop_revenue", "person_aov", "revenue", "shops"]})
    assert [c for c in r.columns if c.startswith("__")] == [] and len(r.rows) == 4
    said = [n for n in r.notes if n.code == CODE]
    assert [n.split(":")[0] for n in said] == ["shop_aov", "all_shops", "shop_revenue", "person_aov"]        # not a plain total, nor a count of groups
    for n in said:
        assert "in 2 of 4 rows: fewer than 100 people stand behind the value" in n
    assert not any("does not count them" in n for n in r.notes)


def test_only_the_rows_shown_are_counted():
    """`having`, `limit` and an empty answer: the note speaks of the rows of the answer."""
    e = _few_engine()

    def said(**more) -> list[str]:
        return [n for n in e.run({**ASKED, "measures": ["shop_aov"], **more}).notes if n.code == CODE]
    assert "in 1 of 2 rows" in said(sort=["month", "asc"], limit=2)[0]
    assert said(sort=["month", "asc"], limit=1) == []
    assert "in 1 of 1 rows" in said(period=["2026-03-01", "2026-03-31"])[0]
    assert "in 2 of 2 rows" in said(having={"buyers": {"lt": 100}})[0]
    assert "in 2 of 2 rows" in said(having={"buyers": {"lt": 100}}, formulas={"before": "previous(revenue)"}, measures=["shop_aov", "before"])[0]
    assert said(period=["2026-06-01", "2026-06-30"], as_of="2026-06-30") == []


def _said(e: Engine, measure: str, **more) -> list[str]:
    """The rows the note names, "few of rows", of the measure asked."""
    return [n.split("too narrow in ")[1].split(" rows")[0] for n in e.run({**ASKED, "measures": [measure], **more}).notes if n.code == CODE and n.startswith(f"{measure}:")]


@pytest.mark.parametrize("price", [9.99, 3.0, 0.1])
def test_no_price_decides_who_stands_behind_a_value(price):
    """February: 64 people of shop A, two orders each at one price, and 30 of shop B at 1 to 7: 94 stand behind the average of the two shops'
    aov, though those of shop A pull it by 0 (or by the last bit of a float). March: 64 and 60, 124 people. April: 128 people of one
    shop, all at one price: 128, though nobody pulls. By the pulls April and March would be named at 3.0 (128 orders of a whole
    price leave no dust), at another price not."""
    def month(m: int, a: int, b: int) -> list[tuple]:
        day = dt.date(2026, m, 5)
        return [*((p, day, "A", price) for p in range(a) for _ in range(128 // a)), *((a + p, day, "B", float(1 + p % 7)) for p in range(b))]
    e = _few_engine([*month(2, 64, 30), *month(3, 64, 60), *month(4, 128, 0)])
    assert _said(e, "shop_aov") == ["1 of 3"] and _said(e, "all_shops") == ["1 of 4"]        # a sum of January's nobody is 0, an average nothing


def test_a_row_nobody_stands_behind_is_not_one_of_few():
    """January 40 people, February 150, March and April nobody: a sum there is 0, exact, in a row that `fill` adds and in one that another
    measure's orders make (the people of March bought in no shop: `shop` empty, which is no group). Only January is named."""
    def month(m: int, people: int, shop: str) -> list[tuple]:
        return [(p, dt.date(2026, m, 5), shop, float(1 + p % 4)) for p in range(people)]
    filled = _few_engine([*month(1, 40, "s0"), *month(2, 150, "s0")])
    assert [_said(filled, m) for m in ("sum_revenue", "sum_revenue@s0")] == [["1 of 4"]] * 2
    made = _few_engine([*month(1, 40, "s0"), *month(2, 150, "s0"), *month(3, 20, "s1")])
    assert _said(made, "sum_revenue@s0", measures=["sum_revenue@s0", "revenue"]) == ["1 of 4"]


def test_each_nested_measure_of_a_formula_is_counted_by_itself():
    """February 150 people (60 of them in shop s0), March 5 of them: March against February stands on 5 people on its own side; a formula of
    the shops' average and that of s0 alone on 60 in February. The people of both together would be 150: enough, and nothing said."""
    e = _few_engine([*((p, dt.date(2026, 2, 5), "s0" if p < 60 else f"s{1 + p % 3}", float(1 + p % 4)) for p in range(150)),
                     *((p, dt.date(2026, 3, 5), "s1", float(2 + p)) for p in range(5))])
    february = {"period": ["2026-02-01", "2026-02-28"]}
    assert _said(e, "shop_aov", **february) == [] and _said(e, "shop_aov@s0", **february) == ["1 of 1"]
    assert _said(e, "gap", **february) == ["1 of 1"]
    for compared in ("shop_aov@relative_change(-1, month)", "shop_aov@delta(-1, month)"):
        assert _said(e, compared, period=["2026-02-01", "2026-03-31"]) == ["1 of 1"]        # March: February has no month before it


def test_only_the_branch_a_row_takes_is_counted():
    """February (99 people) and March (30) are few for shop_aov. Where a CASE reads it in March alone, March alone is named; a coalesce whose
    first argument has a value reads no other, and a condition is not read for the interval, so neither names a row."""
    e = _few_engine()
    for formula, said in (("CASE WHEN buyers < 50 THEN shop_aov ELSE revenue END", ["1 of 4"]), ("coalesce(revenue, shop_aov)", []), ("coalesce(shop_aov, revenue)", ["2 of 4"]),
                          ("CASE WHEN shop_aov > 0 THEN revenue ELSE 0 END", []), ("CASE WHEN buyers < 50 THEN revenue ELSE revenue - shop_aov END", ["1 of 4"])):
        assert _said(e, "x", formulas={"x": formula}) == said, formula


def test_where_the_statement_does_not_count_NOISE_says_the_rule():
    """The bootstrap and an answer with total rows: no count beside the answer, the rule in NOISE; under `sample` neither, for
    is_few_sampled marks the rows."""
    e = _few_engine()
    said = "shop_aov: over groups; in a row with fewer than 100 people behind it, all of its groups together, the interval may be too narrow"
    for more in ({"intervals": {"bootstrap": 20}}, {"totals": True}):
        r = e.run({**ASKED, "measures": ["shop_aov", "revenue", "shops"], **more})
        assert said in next(n for n in r.notes if n.code == "NOISE") and not [n for n in r.notes if n.code == CODE], more
    r = e.run({**ASKED, "measures": ["shop_aov"], "sample": 0.9})
    assert "is_few_sampled" in r.columns and not [n for n in r.notes if n.code == CODE or "over groups;" in n]


DRAWN = {"aov_by_day": ("avg", "aov", "day"), "aov_by_country": ("sum", "aov", "country"),
         "revenue_by_country": ("avg", "revenue", "country")}
PER = {"aov_by_day": "o.order_date", "aov_by_country": "c.country", "revenue_by_country": "c.country"}


@settings(max_examples=15, deadline=None)
@given(measures=st.lists(st.sampled_from(sorted(PER)), min_size=1, max_size=3, unique=True), by=st.sampled_from(["week", "month", "country"]),
       start=st.integers(0, 60), days=st.integers(5, 90), two=st.booleans(), limit=st.sampled_from([None, 3]))
def test_drawn_requests_against_the_customers_counted_by_hand(con, measures, by, start, days, two, limit):
    """The rows named against each customer's own orders: the customers with an order in one of the row's groups; an
    order of a guest is a customer of its own."""
    first = dt.date(2026, 1, 1) + dt.timedelta(days=start)
    last = first + dt.timedelta(days=days)
    request = {"measures": measures, "by": [by], "period": [str(first), str(last)], "as_of": "2026-04-30", "intervals": True, "sort": [by, "asc"],
               "define": {n: {"agg": DRAWN[n][0], "of": DRAWN[n][1], "per": DRAWN[n][2]} for n in measures},
               **({"filters": {"country": ["DE", "FR"]}} if two else {}), **({"limit": limit} if limit else {})}
    r = Engine(build(yaml.safe_load(MODEL.read_text(encoding="utf-8"))), con=con).run(request)
    key = {"week": "CAST(date_trunc('week', o.order_date) AS DATE)", "month": "CAST(date_trunc('month', o.order_date) AS DATE)", "country": "c.country"}[by]
    for n in measures:
        cells: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        for k, g, c, amount, order in con.execute(
                f"SELECT CAST({key} AS VARCHAR), CAST({PER[n]} AS VARCHAR), o.customer_id, o.amount, o.order_id FROM orders o LEFT JOIN customers c USING (customer_id) "
                f"WHERE o.order_date BETWEEN ? AND ? AND {PER[n]} IS NOT NULL" + (" AND c.country IN ('DE', 'FR')" if two else ""), [first, last]).fetchall():
            cells[k][g][c if c is not None else ("guest", order)].append(float(amount))
        few = 0
        shown = [r_ for r_ in r.rows if r_[r.columns.index(f"{n}__low")] is not None]
        for row in shown:
            few += 0 < _behind(cells[str(row[0]) if row[0] is not None else None]) < 100
        said = [x for x in r.notes if x.code == CODE and x.startswith(f"{n}:")]
        event(f"named: {bool(said)}")
        event("some rows named, not all" if 0 < few < len(shown) else "all or none")
        assert (f"in {few} of {len(shown)} rows" in said[0]) if few else not said, (n, few, len(shown), said)


def _behind(groups: dict) -> int:
    """The customers of a row with an order in one of its groups."""
    return len({c for cs in groups.values() for c in cs})
