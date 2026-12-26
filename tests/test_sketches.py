"""`approximate`: distinct counts and quantiles read from sketches, the sketch's error in the interval (docs/design/sketches.md)."""
from __future__ import annotations

from itertools import pairwise

import duckdb
import pytest
import yaml
from conftest import MODEL, known, shop_engine, sketched

from maratus import Engine, QueryError, build
from maratus.dialect_sketches import DUCKDB
from maratus.errors import Conflict

AS_OF = "2026-04-01"
SPAN = {"period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
IN_SPAN = "order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql")
LOW, HIGH = 1 + round(1.96 * 0.035, 4), 1 - round(1.96 * 0.035, 4)


def with_amounts() -> Engine:
    """The shop with a distinct count that a sample of customers cannot scale and that has many values: the amounts paid."""
    spec = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    spec["measures"]["amounts_used"] = {"fact": "orders", "agg": "count_distinct", "expr": "amount"}
    return Engine(build(spec))


@sketched
def test_a_count_and_a_change_of_counts_have_the_sketch_error(con):
    """Buyers by month: the sketch's count, within 6.86 % of it either way; the change against the month before moves with
    both counts, their errors added up; the exact counts lie in every interval, a sum has its value twice."""
    request = {**SPAN, "measures": ["buyers", "buyers@relative_change(-1, month)", "revenue"], "by": ["month"], "approximate": True}
    c = shop_engine("duckdb").compile(request)
    assert c.columns == ("month", "buyers", "buyers@relative_change(-1, month)", "revenue", "buyers__low", "buyers__high",
                         "buyers@relative_change(-1, month)__low", "buyers@relative_change(-1, month)__high", "revenue__low", "revenue__high")
    got = {r[0]: r[1:] for r in con.execute(c.sql).fetchall()}
    counts = """SELECT CAST(date_trunc('month', order_date) AS DATE), approx_count_distinct(customer_id), count(DISTINCT customer_id), sum(amount)
                FROM orders WHERE order_date <= DATE '2026-03-31' GROUP BY 1 ORDER BY 1"""
    rows = known(con, AS_OF).execute(counts).fetchall()
    for (_, before, true_before, _), (month, now, true_now, revenue) in pairwise(rows):
        if month not in got:
            continue
        n, change, total, lo, hi, change_lo, change_hi, total_lo, total_hi = got[month]
        assert (n, change) == (now, pytest.approx(now / before - 1))
        assert (lo, hi) == (pytest.approx(now / LOW, rel=1e-4), pytest.approx(now / HIGH, rel=1e-4)) and lo <= true_now <= hi
        down = (now / before - now / LOW / before) + (now / before - now / (before / HIGH))
        up = (now / HIGH / before - now / before) + (now / (before / LOW) - now / before)
        assert (change_lo, change_hi) == (pytest.approx(change - down, abs=1e-4), pytest.approx(change + up, abs=1e-4))
        assert change_lo <= true_now / true_before - 1 <= change_hi
        assert total == total_lo == total_hi == pytest.approx(revenue)


def test_a_quantile_lies_between_the_values_at_two_ranks(con):
    """The median and the 90 % quantile of the orders by month from one t-digest, each between the digest's values at the
    ends of its rank error (1.8 % of the orders for a median, 1.2 % at 0.9), the exact quantile in the interval."""
    c = shop_engine("duckdb").compile({**SPAN, "measures": ["median_order", "p90_order"], "by": ["month"], "approximate": ["quantiles"]})
    got = con.execute(c.sql).fetchall()
    assert DUCKDB.rank_error(0.5) == pytest.approx(0.018) and DUCKDB.rank_error(0.9) == pytest.approx(0.012)
    want = known(con, AS_OF).execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE), count(amount), approx_quantile(CAST(amount AS DOUBLE), [0.482, 0.5, 0.518]),
        approx_quantile(CAST(amount AS DOUBLE), [0.888, 0.9, 0.912]), quantile_cont(CAST(amount AS DOUBLE), [0.5, 0.9]) FROM orders WHERE {IN_SPAN} GROUP BY 1 ORDER BY 1""").fetchall()
    assert len(got) == 3 and min(n for _, n, *_ in want) >= 500
    for (month, median, p90, m_lo, m_hi, p_lo, p_hi), (day, _, m, p, exact) in zip(got, want):
        assert month == day and [m_lo, median, m_hi] == pytest.approx(m) and [p_lo, p90, p_hi] == pytest.approx(p)
        assert m_lo < exact[0] < m_hi and p_lo < exact[1] < p_hi
    assert c.sql.count("quantile_cont") == 0
    [note] = c.notes
    assert note.code == "APPROXIMATE" and "median_order, p90_order: read from a quantile sketch" in note and "within 1.8 %" in note


def test_the_interval_holds_where_many_values_are_equal():
    """Prices repeat: 100 shops of 5000 sales at 20 prices each. A digest reads a value between two prices, on the wrong
    side of a tie of 2-20 % of the sales; an interval from its error on values all different holds half of the medians."""
    con = duckdb.connect()
    con.execute("SELECT setseed(0.2)")
    con.execute("""CREATE TABLE sales AS SELECT i AS id, i // 5000 AS shop, DATE '2026-01-01' AS day, exp(3 + floor(20 * pow(random(), 2)) * 0.15) AS price
                   FROM range(500000) t(i)""")
    model = {"facts": {"sales": {"table": "sales", "date": "day"}}, "dimensions": {"shop": {"table": "sales", "expr": "shop"}},
             "measures": {"typical": {"fact": "sales", "agg": "median", "expr": "price"}, "high": {"fact": "sales", "agg": "quantile(0.9)", "expr": "price"}}}
    got = Engine(build(model), con=con).run({"measures": ["typical", "high"], "by": ["shop"], "as_of": "2026-01-31", "approximate": ["quantiles"]}).rows
    want = con.execute("SELECT shop, quantile_cont(price, 0.5), quantile_cont(price, 0.9) FROM sales GROUP BY 1 ORDER BY 1").fetchall()
    held = [low <= e <= high for (_, _, _, *ends), (_, *exact) in zip(got, want, strict=True) for e, low, high in zip(exact, ends[::2], ends[1::2], strict=True)]
    assert len(held) == 200 and sum(held) >= 190


def test_a_small_cell_has_no_interval(con):
    """Fewer than 500 orders in a cell: the value without an interval, never the value as its own bound."""
    c = shop_engine("duckdb").compile({**SPAN, "measures": ["median_order"], "by": ["month", "country"], "approximate": ["quantiles"]})
    counts = {(m, k): n for m, k, n in known(con, AS_OF).execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE), c.country, count(amount)
        FROM orders LEFT JOIN customers c USING (customer_id) WHERE {IN_SPAN} GROUP BY 1, 2""").fetchall()}
    rows = con.execute(c.sql).fetchall()
    assert {counts[r[0], r[1]] >= 500 for r in rows if (r[0], r[1]) in counts} == {True, False}
    for month, country, value, low, high in rows:
        if (month, country) in counts:
            assert value is not None and (low is not None) == (high is not None) == (counts[month, country] >= 500)


@sketched
def test_a_nested_measure_over_approximate_values_has_no_interval(con):
    c = shop_engine("duckdb").compile({**SPAN, "measures": ["campaigns_per_customer"], "by": ["month"], "approximate": True})
    assert all(r[2] is None and r[3] is None and r[1] is not None for r in con.execute(c.sql).fetchall())
    assert "campaigns_per_customer: no interval, a nested measure over values that are approximate themselves" in c.notes[0]


@sketched
def test_a_sample_reads_in_full_the_counts_it_cannot_scale(con):
    """Half the customers, and every amount paid: the sampled customers paid about half of the amounts, which no factor
    turns into the number of all. Counted over every order by a sketch, with its error; buyers scaled as before."""
    engine = with_amounts()
    request = {**SPAN, "measures": ["amounts_used", "buyers"], "by": ["month"], "sample": 0.5}
    plain, c = engine.compile(request), engine.compile({**request, "approximate": True})
    assert "NOT_ESTIMATED" in [n.code for n in plain.notes] and [n.code for n in c.notes] == ["APPROXIMATE", "SAMPLED"]
    assert "amounts_used: distinct values" in c.notes[0] and "read over every entity" in c.notes[0]
    before, got = con.execute(plain.sql).fetchall(), con.execute(c.sql).fetchall()
    assert all(r[1] is None for r in before) and [r[2] for r in before] == [r[2] for r in got]
    exact = known(con, AS_OF).execute(f"""SELECT count(DISTINCT amount), count(DISTINCT amount) FILTER (WHERE substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) < '80000000')
        FROM orders WHERE {IN_SPAN} GROUP BY date_trunc('month', order_date) ORDER BY date_trunc('month', order_date)""").fetchall()
    cols = c.columns
    for r, (every, sampled) in zip(got, exact):
        low, high = r[cols.index("amounts_used__low")], r[cols.index("amounts_used__high")]
        assert low <= every <= high and sampled < low
        assert (low, high) == (pytest.approx(r[1] / LOW, rel=1e-4), pytest.approx(r[1] / HIGH, rel=1e-4))
    trimmed = engine.compile({**request, "measures": ["amounts_used@no_whales"], "approximate": True})      # its threshold is of the sampled: as before
    assert "NOT_ESTIMATED" in [n.code for n in trimmed.notes]


def test_a_rolling_count_adds_up_daily_sketches_where_the_database_can():
    """`buyers@last(30, day)`: one sketch a day added up over the window on ClickHouse, Trino and Oracle; the days'
    distinct values on the others, as an exact count reads them."""
    request = {**SPAN, "measures": ["buyers@last(30, day)", "orders@last(30, day)"], "by": ["day"], "approximate": True}
    sql = {d: shop_engine(d).compile(request).sql for d in DIALECTS}
    assert "uniqState(" in sql["clickhouse"] and "uniqMerge(" in sql["clickhouse"]
    assert "APPROX_SET(" in sql["trino"].upper() and "CARDINALITY(MERGE(" in sql["trino"].upper()
    assert "APPROX_COUNT_DISTINCT_DETAIL(" in sql["oracle"] and "TO_APPROX_COUNT_DISTINCT(APPROX_COUNT_DISTINCT_AGG(" in sql["oracle"]
    for d in ("duckdb", "postgres", "mssql"):
        assert "State(" not in sql[d] and "_DETAIL" not in sql[d]


def test_what_a_database_lacks_is_refused_and_what_it_does_not_state_is_said():
    ask = {**SPAN, "measures": ["buyers", "median_order"], "by": ["month"], "approximate": ["counts", "quantiles"]}
    for d in ("postgres", "pg_duckdb"):
        with pytest.raises(Conflict, match=f"{d} has no quantile sketch built in"):
            shop_engine(d).compile(ask)
    c = {d: shop_engine(d).compile(ask) for d in ("clickhouse", "trino", "oracle", "mssql")}
    assert "quantilesGK(200, 0.493, 0.5, 0.507)" in c["clickhouse"].sql and "65536" in c["clickhouse"].sql
    assert "APPROX_PERCENTILE_CONT(0.5) WITHIN GROUP" in c["mssql"].sql and "APPROX_PERCENTILE_CONT(0.4847)" in c["mssql"].sql
    assert "APPROX_PERCENTILE(0.5) WITHIN GROUP" in c["oracle"].sql and "APPROX_PERCENTILE(" in c["trino"].sql
    assert "median_order: no interval, trino states no error of its quantile sketch" in c["trino"].notes[0] and "buyers: no" not in c["trino"].notes[0]
    assert "buyers: no interval, oracle states no error of its approximate distinct count" in c["oracle"].notes[0]


@pytest.mark.parametrize("request_, message", [
    ({"approximate": ["counts", "medians"]}, "or a list of what to approximate, each once: counts, quantiles"),
    ({"approximate": ["counts", "counts"]}, "each once"),
    ({"approximate": []}, "expected true or false"),
    ({"approximate": ["quantiles"], "sample": 0.5}, "approximate, sample: with `sample` only `counts`"),
    ({"approximate": ["quantiles"], "intervals": True}, "approximate, intervals: with `intervals` only `counts`"),
])
def test_refused(request_, message):
    with pytest.raises((QueryError, Conflict), match=message):
        shop_engine("duckdb").compile({**SPAN, "measures": ["median_order"], **request_})


@sketched
def test_an_operator_over_the_values_has_no_columns_of_their_errors(con):
    """The changes by country, the series, the difference and the revision of an approximate count: the columns they have
    without `approximate`, the counts those the sketch reads."""
    engine = shop_engine("duckdb")
    ask = {"measures": ["buyers"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30"}
    near = {**ask, "approximate": True}
    assert "buyers__low" in engine.run(near, con=con).columns
    exact, read = (engine.change_by(q, "country", [-1, "month"], con=con) for q in (ask, near))
    assert read.columns == exact.columns and "approx_count_distinct" in read.sql.lower()
    assert [r[-1] for r in read.rows] == [r[-1] for r in exact.rows]
    exact, read = (engine.series({**q, "by": ["month", "country"]}, con=con) for q in (ask, near))
    assert read.columns == exact.columns
    exact, read = (engine.difference(q, {**q, "period": ["2026-02-01", "2026-02-28"]}, con=con) for q in (ask, near))
    assert read.columns == exact.columns and len(read.rows) == len(exact.rows)


@sketched
def test_a_flag_over_approximate_counts_has_no_interval(con):
    """A comparison of two distinct counts is true or false: no ends to add (it failed on DuckDB, a boolean less a boolean);
    one no sketch reads is its value twice."""
    c = shop_engine("duckdb").compile({**SPAN, "measures": ["busy", "rich"], "by": ["month"], "approximate": True,
                                       "formulas": {"busy": "buyers BETWEEN 10 AND 100 * campaigns_used", "rich": "revenue > 0"}})
    rows = con.execute(c.sql).fetchall()
    assert len(rows) == 3 and all(r[1:] == (True, True, None, None, True, True) for r in rows)
    assert "busy: no interval, it is true or false" in c.notes[0]
