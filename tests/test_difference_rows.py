"""For sums, the rows two requests count on one side only, each with the differences that leave it out of the other side
(docs/design/difference.md, "Rows on one side only"). The rows against SQL written by hand over the raw tables, as
multisets; their sums against the difference's whole difference."""
from __future__ import annotations

from collections import Counter

import pytest
import sqlglot
import yaml
from conftest import MODEL, shop_engine
from sqlglot import exp

from maratus import Engine, QueryError
from maratus.difference import compile_difference, difference_rows
from maratus.difference_side import TOGETHER, Sides, compile_difference_rows, side_rows
from maratus.model import build

AS_OF = "2026-04-01"
PAID, DE, PERIOD = "measure: @paid added", "filters: country in (DE) added", "period: 2026-02-01 to 2026-02-28 -> 2026-02-01 to 2026-03-31"
START = {"measures": ["revenue"], "by": ["acq_channel"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF, "min_group": False, "totals": True}
END = {**START, "measures": ["revenue@paid"], "period": ["2026-02-01", "2026-03-31"], "filters": {"country": "DE"}}

# every order of February and March with what each request needs to know of it: its channel (the order's campaign),
# the customer's country, the channel that brought the customer
ORDERS = """SELECT o.customer_id, o.order_date, cu.country, ca.channel, CAST(o.amount AS DOUBLE) AS amount, ac.channel AS acq,
  o.order_date <= DATE '2026-02-28' AS feb, coalesce(ca.channel = 'paid', false) AS paid, coalesce(cu.country = 'DE', false) AS de
FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id
LEFT JOIN campaigns ac ON ac.campaign_id = cu.acq_campaign_id WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'"""


def _rows(rows) -> Counter:
    return Counter((r[0], r[1], str(r[2])[:10], *r[3:-2], round(float(r[-2]), 6), r[-1]) for r in rows)


def _by_hand(con, acq: str | None) -> Counter:
    """The start counts February's orders; the end the paid German orders of February and March. A start-only order
    is left out by @paid when it is not paid, by the country when not German; an end-only one is March's, left out by
    the period."""
    want: Counter = Counter()
    for customer, day, country, channel, amount, got_by, feb, paid, de in con.execute(ORDERS).fetchall():
        if acq is not None and got_by != acq:
            continue
        on_start, on_end = feb, paid and de
        if on_start and not on_end:
            why = "; ".join([PAID] * (not paid) + [DE] * (not de))
            want[("start", customer, str(day)[:10], country, channel, round(amount, 6), why)] += 1
        elif on_end and not on_start:
            want[("end", customer, str(day)[:10], country, channel, round(amount, 6), PERIOD)] += 1
    return want


@pytest.mark.parametrize("cell", [None, {"acq_channel": "paid"}])
def test_the_rows_on_one_side_are_the_orders_each_request_leaves_out(con, backend, cell):
    """Three differences: the start counts February's orders, the end the paid German orders of February and March.
    Each row on one side is an order (two equal orders of a customer on a day are two rows), with the differences that
    leave it out of the other side; the end's rows less the start's add up to the difference's whole difference in the cell."""
    engine = shop_engine(backend.name)
    s = compile_difference_rows(engine.model, START, END, cell, ["country", "channel"], 10_000, engine.tables, engine.dialect)
    columns, rows, notes = side_rows(s, backend.query(s.sql))
    assert columns == ("side", "customer_id", "order_date", "country", "channel", "value", "left_out_by")
    want = _by_hand(con, None if cell is None else cell["acq_channel"])
    assert _rows(rows) == want
    assert sum(n for (_, *_, why), n in want.items() if ";" in why) > 0 and max(want.values()) >= 1
    assert [r[0] for r in rows] == sorted((r[0] for r in rows), key=["start", "end"].index)
    b = compile_difference(engine.model, START, END, engine.tables, engine.dialect)
    _, parts, _ = difference_rows(b, backend.query(b.sql))
    row = [r for r in parts if (r[0] == cell["acq_channel"] if cell else r[-1])]
    total = sum(r[-2] for r in rows if r[0] == "end") - sum(r[-2] for r in rows if r[0] == "start")
    assert total == pytest.approx(row[-1][3] - row[0][3], rel=1e-9)
    said = [n for n in notes if n.code == "DIFFERENCE_ROWS"]
    assert len(said) == 1 and f"{sum(n for k, n in want.items() if k[0] == 'start'):,} rows counted by the start only" in said[0]


def test_two_equal_orders_are_two_rows(con):
    """An order and its copy (the same customer, day and amount) left out by a filter are two rows of the start's side."""
    dup = con.execute("""SELECT customer_id, order_date, amount, count(*) FROM orders o JOIN campaigns ca USING (campaign_id)
                         WHERE ca.channel = 'paid' AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'
                         GROUP BY ALL HAVING count(*) > 1 ORDER BY 1, 2, 3""").fetchall()
    assert dup, "the shop's data holds orders repeated on one day: a row's identity is its values"
    engine = Engine.from_file(MODEL, con=con)
    start = {"measures": ["revenue@paid"], "period": ["2026-02-01", "2026-03-31"], "as_of": AS_OF}
    rows = engine.difference_rows(start, {**start, "measures": ["revenue"], "filters": {"channel": ["organic"]}}, limit=10_000).rows
    got = Counter((r[1], r[2], round(r[3], 6)) for r in rows)
    for customer, day, amount, n in dup:
        assert got[customer, day, round(float(amount), 6)] == n


def test_rows_with_no_key_of_a_nested_sum_are_on_the_start_only(con):
    """revenue against the revenue of the countries (a nested sum per country): the orders whose customer has no country
    (or no customer) are left out of the second, and only they; the part's label says so."""
    engine = Engine.from_file(MODEL, con=con)
    start = {"measures": ["revenue"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    end = {**start, "measures": ["country_revenue"], "define": {"country_revenue": {"agg": "sum", "of": "revenue", "per": "country"}}}
    result = engine.difference_rows(start, end, limit=10_000)
    want = Counter((c, str(d), round(float(a), 6)) for c, d, a in con.execute(
        """SELECT o.customer_id, o.order_date, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id)
           WHERE cu.country IS NULL AND o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'""").fetchall())
    assert want and Counter((r[1], str(r[2]), round(r[3], 6)) for r in result.rows) == want
    assert {r[0] for r in result.rows} == {"start"}
    assert {r[-1] for r in result.rows} == {("measure: revenue -> country_revenue (sum of amount of orders -> sum per country of revenue: rows with no "
                                            "country are left out of country_revenue)")}


def test_a_cap_puts_each_capped_order_on_both_sides(con):
    """revenue against revenue@capped: a capped customer's orders are on the start with their amounts and on the end
    scaled by one factor per customer; the rows of the other customers are on neither side; the sums add up to the
    difference's difference."""
    engine = Engine.from_file(MODEL, con=con)
    start = {"measures": ["revenue"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    end = {**start, "measures": ["revenue@capped"]}
    rows = engine.difference_rows(start, end, limit=10_000).rows
    assert {r[-1] for r in rows} == {"measure: @capped added"}
    sides = {side: Counter((r[1], r[2]) for r in rows if r[0] == side) for side in ("start", "end")}
    assert sides["start"] == sides["end"] and sides["start"]
    factors: dict[int, set[float]] = {}
    for key in sides["start"]:
        a = sorted(r[3] for r in rows if r[0] == "start" and (r[1], r[2]) == key)
        b = sorted(r[3] for r in rows if r[0] == "end" and (r[1], r[2]) == key)
        factors.setdefault(key[0], set()).update(round(y / x, 9) for x, y in zip(a, b))
    assert all(len(f) == 1 and 0 < f.pop() < 1 for f in factors.values())
    difference = engine.difference(start, end).rows
    total = sum(r[3] for r in rows if r[0] == "end") - sum(r[3] for r in rows if r[0] == "start")
    assert total == pytest.approx(difference[-1][2] - difference[0][2], rel=1e-9)


def test_a_row_no_single_difference_leaves_out_says_so():
    """The counts of a row per part: the start has it, the end does not, and neither difference alone drops it."""
    s = Sides("", ("side", "k", "value", "left_out_by"), ("side", "k"), compile_difference(_model(), {"measures": ["revenue", "revenue@paid"]}).differences
              + compile_difference(_model(), {"measures": ["revenue"]}, {"measures": ["revenue"], "filters": {"country": "DE"}}).differences,
              0, 1, ((2, 3), (4, 5)), 6, 1, 10, ())
    _, rows, notes = side_rows(s, [("a", 5.0, 2, 0, 2, 0, 2, 0, 2, 0.0, 0, 0.0), ("b", 1.5, 1, 3, 1, 3, 1, 2, 2, 0.0, 0, 0.0)])
    assert rows == (("start", "a", 5.0, TOGETHER), ("start", "a", 5.0, TOGETHER), ("end", "b", 1.5, "filters: country in (DE) added"),
                    ("end", "b", 1.5, "filters: country in (DE) added"))
    assert [n.code for n in notes] == ["DIFFERENCE_ROWS"]


def _model():
    return Engine.from_file(MODEL).model


@pytest.mark.parametrize("start, end, said", [
    ({"measures": ["aov"]}, {"measures": ["aov@paid"]}, "aov -> aov@paid: a step reads revenue, orders, not a sum or a count of rows"),
    ({"measures": ["buyers"]}, {"measures": ["buyers@paid"]}, "buyers -> buyers@paid: a step reads buyers, not a sum or a count"),
    ({"measures": ["revenue"]}, {"measures": ["spend"]}, "count rows of different facts"),
    ({"measures": ["revenue@last(7, day)"], "by": ["day"]}, {"measures": ["revenue@last(7, day)@paid"], "by": ["day"]}, "a window over dates"),
])
def test_what_difference_rows_refuses(engine, start, end, said):
    with pytest.raises(QueryError, match=said):
        compile_difference_rows(engine.model, {"as_of": AS_OF, **start}, {"as_of": AS_OF, **end})


def test_a_cell_and_a_limit_are_checked(engine):
    with pytest.raises(QueryError, match="not a key of `by`"):
        compile_difference_rows(engine.model, START, END, {"country": "DE"})
    with pytest.raises(QueryError, match="limit is a whole number"):
        compile_difference_rows(engine.model, START, END, None, (), 0)
    s = compile_difference_rows(engine.model, START, END, {"acq_channel": "paid", "step": 0, "part": "start: revenue", "value": 1.0})
    assert "'paid'" in s.sql


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_every_dialect_compiles_the_statement(engine, dialect):
    assert compile_difference_rows(engine.model, START, END, {"acq_channel": "paid"}, ["country"], 50, dialect=dialect).sql


def test_the_command_line_prints_the_rows(con, tmp_path, capsys):
    from maratus.__main__ import main
    path = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in ("orders", "customers", "campaigns"):
        con.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    con.execute("DETACH f")
    assert main(["difference-rows", str(MODEL), str(path), "--request", '{"measures": ["revenue", "revenue@paid"], "as_of": "2026-04-01"}',
                 "--limit", "3"]) == 0
    out = capsys.readouterr()
    assert "measure: @paid added" in out.out and "left_out_by" in out.out


def _keyed_engine(con):
    """The shop with the key of the orders' rows declared."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["tables"]["orders"] = {"key": "order_id"}
    return Engine(build(raw), con=con)


def test_with_a_key_a_row_whose_value_changed_is_one_row(con):
    """revenue against revenue@capped with the orders' key: each capped order is one row, `changed`, with its amount at
    the start and its capped amount at the end (one factor per customer), nothing on one side only; the changes add up
    to the difference's difference. Without the key the same orders are on both sides (the test above)."""
    engine = _keyed_engine(con)
    start = {"measures": ["revenue"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    result = engine.difference_rows(start, {**start, "measures": ["revenue@capped"]}, limit=10_000)
    assert result.columns == ("side", "order_id", "customer_id", "order_date", "value_start", "value_end", "left_out_by")
    assert {r[0] for r in result.rows} == {"changed"} and {r[-1] for r in result.rows} == {"measure: @capped added"}
    amounts = dict(con.execute("SELECT order_id, amount FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31'").fetchall())
    assert all(r[4] == pytest.approx(float(amounts[r[1]])) for r in result.rows)
    factors: dict[int, set[float]] = {}
    for r in result.rows:
        factors.setdefault(r[2], set()).add(round(r[5] / r[4], 9))
    assert all(len(f) == 1 and 0 < f.pop() < 1 for f in factors.values())
    difference = engine.difference(start, {**start, "measures": ["revenue@capped"]}).rows
    assert sum(r[5] - r[4] for r in result.rows) == pytest.approx(difference[-1][2] - difference[0][2], rel=1e-9)
    assert "told apart by the key order_id" in next(n for n in result.notes if n.code == "DIFFERENCE_ROWS")


def test_with_a_key_the_rows_on_one_side_are_the_orders_by_hand(con):
    """revenue of the first quarter against the paid German revenue: each order the end leaves out, by its key, with
    the differences that alone leave it out, against SQL written by hand."""
    engine = _keyed_engine(con)
    start = {"measures": ["revenue"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    result = engine.difference_rows(start, {**start, "measures": ["revenue@paid"], "filters": {"country": "DE"}}, limit=10_000)
    want = {o: (float(a), "; ".join([*(["measure: @paid added"] if not paid else []), *(["filters: country in (DE) added"] if not de else [])]) or
                "two or more differences together")
            for o, a, paid, de in con.execute("""SELECT o.order_id, o.amount, coalesce(ca.channel = 'paid', false), coalesce(cu.country = 'DE', false)
                FROM orders o LEFT JOIN campaigns ca USING (campaign_id) LEFT JOIN customers cu USING (customer_id)
                WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' AND NOT (coalesce(ca.channel = 'paid', false) AND coalesce(cu.country = 'DE', false))""").fetchall()}
    got = {r[1]: (r[4], r[-1]) for r in result.rows}
    assert {r[0] for r in result.rows} == {"start"} and all(r[5] is None for r in result.rows)
    assert got.keys() == want.keys() and all(got[k][0] == pytest.approx(want[k][0]) and got[k][1] == want[k][1] for k in want)
    assert {why for _, why in want.values()} >= {"measure: @paid added", "filters: country in (DE) added", "measure: @paid added; filters: country in (DE) added"}


def test_without_a_key_the_answer_says_so(engine):
    s = compile_difference_rows(engine.model, START, END)
    assert s.key is None
    _, _, notes = side_rows(s, [])
    assert "its fact's table has no `key`" in next(n for n in notes if n.code == "DIFFERENCE_ROWS")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_every_dialect_compiles_the_keyed_statement(con, dialect):
    model = _keyed_engine(con).model
    s = compile_difference_rows(model, START, END, None, ("country",), 10, None, dialect)
    assert s.key == "order_id" and s.sql


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "clickhouse", "trino", "oracle", "mssql"])
def test_only_the_whole_is_ordered(con, dialect):
    """Each step reads every row of its request, so its order chooses nothing: one ORDER BY, of the whole statement
    (the rows of a cell, cut at a limit, keep theirs)."""
    s = compile_difference_rows(Engine.from_file(MODEL, con=con).model, START, END, None, ["country"], 100, dialect=dialect)
    orders = [o for o in sqlglot.parse_one(s.sql, read={"mssql": "tsql"}.get(dialect, dialect)).find_all(exp.Order) if not isinstance(o.parent, exp.Window)]
    assert len(orders) == 1
