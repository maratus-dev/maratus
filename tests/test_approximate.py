"""`approximate`: the distinct counts of a request's measures approximated where the database can, on every database."""
from __future__ import annotations

import re

import pytest
import yaml
from conftest import MODEL, known, shop_engine, sketched

from maratus import Engine, QueryError, build

AS_OF = "2026-04-01"
EXACT = """SELECT CAST(date_trunc('month', order_date) AS DATE), count(DISTINCT customer_id), sum(amount), count(DISTINCT campaign_id)
           FROM orders GROUP BY 1 ORDER BY 1"""


@sketched
def test_distinct_counts_approximated_and_nothing_else(con, backend):
    """Buyers by month within a few percent of the exact count (ClickHouse's uniq is exact on so few values, PostgreSQL
    counts exactly), the sums untouched, and a note that names the measures and says how they were counted."""
    engine = shop_engine(backend.name)
    request = {"measures": ["buyers", "revenue", "campaigns_used"], "by": ["month"], "as_of": AS_OF, "approximate": True}
    c = engine.compile(request)
    got, want = backend.query(c.sql), known(con, AS_OF).execute(EXACT).fetchall()
    assert [r[0] for r in got] == [r[0] for r in want]
    for g, w in zip(got, want):
        assert g[1] == pytest.approx(w[1], rel=0.06) and g[2] == pytest.approx(w[2], rel=1e-9) and g[3] == pytest.approx(w[3], rel=0.2)
    assert [n.code for n in c.notes] == ["APPROXIMATE"]
    exact = backend.name == "postgres"
    assert c.notes[0].startswith("buyers, campaigns_used: " + ("counted exactly: postgres has" if exact else "distinct values counted approximately"))
    assert bool(re.search(r"(?i)approx_count_distinct|approx_distinct\(|\buniq\(", c.sql)) is not exact
    if exact:
        assert [(g[0], g[1], g[3]) for g in got] == [(w[0], w[1], w[3]) for w in want]


def test_without_it_every_distinct_count_is_exact(con, backend):
    engine = shop_engine(backend.name)
    c = engine.compile({"measures": ["buyers", "buyers@last(7, day)", "retention@D7"], "by": ["month"], "as_of": AS_OF})
    assert not re.search(r"(?i)approx|\buniq\(", c.sql) and "APPROXIMATE" not in [n.code for n in c.notes]


@sketched
def test_windows_nested_measures_and_totals_approximate_too():
    """A window over dates, a nested measure over a distinct count and the totals row count approximately; a request
    without a distinct count has no note."""
    engine = shop_engine("duckdb")
    c = engine.compile({"measures": ["buyers@last(7, day)", "campaigns_per_customer"], "by": ["month"], "totals": True, "as_of": AS_OF,
                        "period": ["2026-01-01", "2026-03-31"], "approximate": True})
    assert "count(distinct" not in c.sql.lower() and c.sql.lower().count("approx_count_distinct") >= 4
    assert c.notes == (("buyers@last(7, day), campaigns_per_customer: distinct values counted approximately, as the request asked "
                        "(approx_count_distinct, HyperLogLog: a few percent off, more on small counts); the columns __low and __high hold what the "
                        "sketches' errors allow, the errors of a formula's parts added up; campaigns_per_customer: no interval, a nested measure over "
                        "values that are approximate themselves"),)
    assert not engine.compile({"measures": ["revenue"], "approximate": True, "as_of": AS_OF}).notes


@sketched
def test_a_dimension_from_a_measure_stays_exact():
    """A customer's distinct campaigns, as a dimension, puts the customer in a group: approximated, it could move it
    across a bin's edge; only the measure is approximated."""
    spec = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    spec["dimensions"]["campaigns_each"] = {"measure": "campaigns_used"}
    engine = Engine(build(spec))
    sql = engine.compile({"measures": ["buyers"], "by": ["campaigns_each"], "as_of": AS_OF, "approximate": True}).sql
    assert sql.lower().count("approx_count_distinct") == 1 and sql.lower().count("count(distinct") == 1


def test_approximate_is_true_or_false():
    with pytest.raises(QueryError, match="approximate: expected true or false"):
        shop_engine("duckdb").compile({"measures": ["buyers"], "approximate": "yes"})


@sketched
def test_a_shift_by_the_length_of_period_is_approximated_too():
    """buyers@shift(-1, period) reads the request's `period` for its length: the note that names the distinct counts
    reads the measures with it (it read them without one and refused the request)."""
    c = shop_engine("duckdb").compile({"measures": ["buyers", "buyers@relative_change(-1, period)"], "period": ["2026-03-01", "2026-03-20"],
                                       "as_of": AS_OF, "approximate": True})
    assert [n.code for n in c.notes] == ["APPROXIMATE"] and "buyers@shift(-20, day)" in c.notes[0]      # 20 days back: the length of `period`
    assert "count(distinct" not in c.sql.lower() and c.sql.lower().count("approx_count_distinct") >= 2
