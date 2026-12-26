"""A sample kept in tables (`samples` of a model), a stored hash of the entity's key (`entity: hash`) and a table's own
sampling key (`sample_by`, ClickHouse's SAMPLE BY).

A stored sample must give the numbers of the same sample drawn at the request, and those of a query written by hand; its
tables hold a mark the fact does not (each amount is also checked after the fact's rows are changed), so that an answer
read from the fact by mistake differs."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, known
from test_sampling import SAMPLED

from maratus import Engine, ModelError, QueryError, build
from maratus.dialect import dialect as get_dialect

RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
SAMPLES = {"half": {"fraction": 0.5, "facts": ["orders", "customers"]},
           "large": {"fraction": 0.25, "facts": ["orders"], "whole": {"measure": "revenue", "above_quantile": 0.9}}}
DIALECTS = ("duckdb", "postgres", "clickhouse", "mssql", "trino", "oracle")


def _model(**change):
    raw = copy.deepcopy(RAW)
    for path, v in change.items():
        at = raw
        *keys, last = path.split("__")
        for k in keys:
            at = at[k]
        at[last] = v
    return build(raw)


def _built(as_of: str = "2026-06-30", samples: dict = SAMPLES):
    """An engine over a shop of its own whose stored samples were built as of a day by their own SELECTs."""
    con = duckdb.connect()
    con.execute(DATA)
    engine = Engine(_model(samples=samples), con=con)
    for s in engine.model.samples.values():
        for name in s.tables:
            con.execute(f"CREATE TABLE {name} AS {engine.rollup_sql(name, as_of)}")
    return engine, con


def _met(engine, request) -> list[str]:
    """How each fact met its stored sample: read, or not and why."""
    return [str(u) for u in engine.compile(request).rollups]


def _close(got, want):
    assert len(got) == len(want) and got
    for g, w in zip(got, want):
        assert list(g) == [pytest.approx(x, rel=1e-9, abs=1e-6) if isinstance(x, float) else x for x in w], (g, w)


def test_a_stored_sample_gives_the_numbers_of_the_sample_drawn_at_the_request():
    """By its name and by a fraction at most its own: the rows of its table (the fact emptied after it was built shows
    where they come from), the same estimates and intervals."""
    engine, con = _built()
    live = Engine(_model(), con=con)
    body = {"measures": ["revenue", "orders", "buyers", "aov"], "by": ["month"], "as_of": "2026-04-30"}
    asked = [("half", 0.5, "half"), (0.5, 0.5, "half"), (0.4, 0.4, "half"), (0.25, 0.25, "large"), (0.1, 0.1, "large")]    # said, drawn, read
    # the whole ones of `large` by hand: above the 90 % quantile over every day up to 30 June
    top = con.execute("SELECT quantile_cont(CAST(s AS DOUBLE), 0.9) FROM (SELECT sum(amount) AS s FROM orders WHERE customer_id IS NOT NULL GROUP BY customer_id)").fetchone()[0]
    keys = {k for (k,) in con.execute(f"SELECT customer_id FROM orders WHERE customer_id IS NOT NULL GROUP BY 1 HAVING sum(amount) > {top}").fetchall()}
    assert {k for (k,) in con.execute("SELECT __k FROM large_whole").fetchall()} == keys and len(keys) > 20
    want = [live.run({**body, "sample": s}).rows for _, s, _ in asked]
    weighed = known(con, "2026-04-30").execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, CAST(sum(k * amount) AS DOUBLE), CAST(sum(k) AS DOUBLE)
        FROM (SELECT *, CASE WHEN customer_id IN (SELECT __k FROM large_whole) THEN 1 ELSE 4 END AS k FROM orders
              WHERE customer_id IN (SELECT __k FROM large_whole) OR {SAMPLED.format(t='40000000')}) GROUP BY 1 ORDER BY 1""").fetchall()
    con.execute("DELETE FROM orders")
    for (said, _, read), rows in zip(asked, want):
        answer = engine.run({**body, "sample": said})
        _close(answer.rows, rows)
        assert _met(engine, {**body, "sample": said}) == [f"the sampled rows of orders: read from {read}_orders"]
    _close([(r[0], float(r[1]), float(r[2])) for r in engine.run({**body, "sample": "large"}).rows], weighed)


def test_what_is_not_read_and_why():
    """A table built as of an earlier day than the request, one that is not built, a larger fraction than any stored and
    entities kept whole by the request's own words: the rows of the fact, the same numbers."""
    engine, con = _built("2026-03-19")
    live = Engine(_model(), con=con)
    body = {"measures": ["revenue"], "as_of": "2026-04-30"}
    got = engine.run({**body, "sample": "half"})
    _close(got.rows, live.run({**body, "sample": 0.5}).rows)
    assert _met(engine, {**body, "sample": "half"}) == ["the sampled rows of orders: not read from half_orders: built as of 2026-03-19, before the request's 2026-04-30"]
    assert "half_orders" not in got.sql
    early = engine.run({**body, "as_of": "2026-03-01", "sample": 0.1})        # the smallest that holds it, cut by the same hash
    assert "large_orders" in early.sql and "half_orders" not in early.sql
    _close(early.rows, live.run({**body, "as_of": "2026-03-01", "sample": 0.1}).rows)
    whole = {"fraction": 0.25, "whole": {"measure": "revenue", "above_quantile": 0.9}}
    for sample in (0.6, whole):
        got = engine.run({**body, "as_of": "2026-03-01", "sample": sample})
        assert "half_orders" not in got.sql and "large_orders" not in got.sql
    con.execute("DROP TABLE half_orders")
    got = engine.run({**body, "as_of": "2026-03-01", "sample": "half"})
    assert "not built" in _met(engine, {**body, "as_of": "2026-03-01", "sample": "half"})[0] and "half_orders" not in got.sql


def test_a_sample_with_its_whole_entities_of_another_day_is_not_read():
    """The rows and the list of the entities kept whole must be of one day: else a customer who grew large between the
    two would be read and not in the list, or the other way round."""
    engine, con = _built()
    con.execute("CREATE OR REPLACE TABLE large_whole AS " + engine.rollup_sql("large_whole", "2026-07-01"))
    request = {"measures": ["revenue"], "as_of": "2026-04-30", "sample": "large"}
    assert "large_orders" not in engine.run(request).sql and "another day than its list" in _met(engine, request)[0]


@pytest.mark.parametrize("by", [["cohort_month", "life_month"], ["orders_d7"], ["acq_channel"]])
def test_cohorts_and_dimensions_from_measures_read_the_stored_rows(by):
    """A cohort's steps, a dimension from a measure and the entity's attributes: each sampled customer has every row in
    the table."""
    engine, con = _built()
    body = {"measures": ["orders", "buyers", "revenue@D30"], "by": by, "as_of": "2026-04-30"}
    if "life_month" in by:
        body = {**body, "measures": ["orders", "buyers"]}
    _close(engine.run({**body, "sample": "half"}).rows, Engine(_model(), con=con).run({**body, "sample": 0.5}).rows)


def test_the_hash_of_a_column_draws_the_same_sample():
    """`entity: hash`: the cut reads the column (no md5 in the statement) and draws the same customers; `check` finds
    the rows where it is not the key's."""
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("ALTER TABLE customers ADD COLUMN customer_hash VARCHAR")
    con.execute("UPDATE customers SET customer_hash = substr(md5(CAST(customer_id AS VARCHAR)), 1, 8)")
    engine = Engine(_model(entity__hash="customer_hash"), con=con)
    body = {"measures": ["revenue", "buyers"], "by": ["month"], "as_of": "2026-04-30", "sample": 0.25}
    got = engine.run(body)
    assert "md5" not in got.sql.lower() and "customer_hash" in got.sql
    _close(got.rows, Engine(_model(), con=con).run(body).rows)
    assert "hash" not in str(engine.check(con))
    con.execute("UPDATE customers SET customer_hash = NULL WHERE customer_id = 7")
    con.execute("UPDATE customers SET customer_hash = 'ffffffff' WHERE customer_id = 8")
    assert "hash: 2 rows of customers" in str(engine.check(con))


def test_a_tables_own_sampling_key_on_clickhouse():
    """`sample_by`: on ClickHouse the fact is read by SAMPLE and the customers are drawn by the same hash (a threshold of
    2^32 at the fraction), every fact by it, one without the key too; a note says the sample is another than md5's. The
    other databases draw by md5."""
    model = _model(facts__orders__sample_by="intHash32(customer_id)")
    body = {"measures": ["revenue", "carts", "spend"], "as_of": "2026-04-30", "sample": 0.25}
    ch = Engine(model, dialect="clickhouse").compile(body)
    assert "SAMPLE 1073741824 / 4294967296" in ch.sql and "intHash32(customers.customer_id) < 1073741824" in ch.sql
    assert ch.sql.count("SAMPLE 1") == 1 and "MD5" not in ch.sql
    assert any("intHash32 (the tables are stored by it: SAMPLE BY)" in n and "another sample of the entities" in n for n in ch.notes)
    for name in DIALECTS:
        if name != "clickhouse":
            other = Engine(model, dialect=name).compile(body)
            assert "SAMPLE 1" not in other.sql and "MD5" in other.sql.upper() and not any("SAMPLE BY" in n for n in other.notes)
    wide = Engine(_model(facts__orders__sample_by="cityHash64(customer_id)"), dialect="clickhouse").compile(body)
    assert f"cityHash64(customers.customer_id) < {1 << 62}" in wide.sql       # a quarter of a UInt64's range
    # entities kept whole are outside the table's sample: the fact is read in full
    assert "SAMPLE 1" not in Engine(model, dialect="clickhouse").compile({**body, "sample": {"fraction": 0.25, "whole": {"measure": "revenue", "above_quantile": 0.9}}}).sql


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_selects_of_the_tables_compile_on_every_dialect(dialect):
    """Each table's SELECT parses in its dialect, with the day it is built as of; the comment names it."""
    import sqlglot
    engine = Engine(_model(samples=SAMPLES), dialect=dialect, rollups={"large_orders": dt.date(2026, 6, 30), "large_whole": dt.date(2026, 6, 30)})
    for name in ("half_orders", "half_customers", "large_orders", "large_whole"):
        sql = engine.rollup_sql(name, "2026-06-30")
        assert "__as_of" in sql
        sqlglot.parse_one(sql, read={"mssql": "tsql"}.get(dialect, dialect))
        assert "__as_of=2026-06-30" in engine.rollup_comment_sql(name, "2026-06-30")
    got = engine.compile({"measures": ["revenue", "buyers"], "by": ["month"], "as_of": "2026-04-30", "sample": "large"})
    assert "large_orders" in got.sql and "large_whole" in got.sql and get_dialect(dialect).name


@pytest.mark.parametrize("samples, message", [
    ({"half": {"fraction": 1}}, "a number between 0 and 1"),
    ({"half": {"fraction": 0.5, "size": 1}}, "size"),
    ({"half": {"fraction": 0.5, "facts": ["order"]}}, "did you mean orders"),
    ({"half": {"fraction": 0.5, "facts": ["spend"]}}, "spend has no entity"),
    ({"half": {"fraction": 0.5, "whole": {"measure": "income", "above_quantile": 0.9}}}, "expected a measure of the model"),
    ({"ad": {"fraction": 0.5, "facts": ["orders"]}, "ad_": {"fraction": 0.5, "facts": []}}, "expected a list"),
])
def test_a_stored_sample_is_checked_at_load(samples, message):
    with pytest.raises(ModelError, match=message):
        _model(samples=samples)


@pytest.mark.parametrize("said, message", [
    ("customer_id", "a hash of the entity's column"),
    ("md5(customer_id)", "a hash of the entity's column"),
    ("intHash32(campaign_id)", "is not a hash of the fact's entity, customer_id"),
])
def test_a_sampling_key_is_checked_at_load(said, message):
    with pytest.raises(ModelError, match=message):
        _model(facts__orders__sample_by=said)
    raw = copy.deepcopy(RAW)
    raw["facts"]["orders"]["sample_by"] = "intHash32(customer_id)"
    raw["facts"]["events"]["sample_by"] = "cityHash64(customer_id)"
    with pytest.raises(ModelError, match="an entity would be in the sample of one and not of the other"):
        build(raw)


def test_an_unknown_name():
    with pytest.raises(QueryError, match="did you mean half"):
        Engine(_model(samples=SAMPLES)).compile({"measures": ["revenue"], "sample": "halff"})
    with pytest.raises(QueryError, match="unknown rollup"):
        Engine(_model(samples=SAMPLES)).rollup_sql("half_events")


def test_a_month_of_a_stored_sample_is_refused():
    with pytest.raises(QueryError, match="built whole, not a month at a time"):
        Engine(_model(samples=SAMPLES)).rollup_sql("half_orders", month="2026-03")
