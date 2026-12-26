"""A parameter read in the model's SQL (Looker's `{% parameter %}`): `{min_amount}` in a measure's expr and where,
`{kept_status}` in a modifier's where, `{split}` in a dimension's expr that picks one of two columns the model writes
(Looker's dynamic dimension); and a parameter's list of allowed values (Looker's `allowed_value`). Compared with SQL
written by hand on the raw tables."""
from __future__ import annotations

import copy

import duckdb
import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, QueryError, build
from maratus.compiler import compile_query

AS_OF = "2026-05-01"
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["parameters"] = {
    "min_amount": {"default": 100, "description": "an order from this amount is big"},
    "kept_status": {"of": "status", "default": "completed", "values": ["completed", "refunded"]},
    "split": {"default": "status", "values": ["status", "size"], "description": "what order_split breaks orders down by"},
    "tag": {"default": "none"},
}
# Looker's dynamic dimension: the parameter picks one of the two expressions the model writes, never a name of its own
RAW["dimensions"]["order_split"] = {"table": "orders", "expr": "CASE {split} WHEN 'size' THEN CASE WHEN amount >= {min_amount} THEN 'big' "
                                                              "ELSE 'small' END ELSE status END"}
RAW["measures"].update({
    "big_orders": {"fact": "orders", "agg": "count", "where": "amount >= {min_amount}"},
    "big_revenue": {"fact": "orders", "agg": "sum", "expr": "CASE WHEN amount >= {min_amount} THEN amount END"},
    "big_share": {"expr": "big_revenue / nullif(revenue, 0)"},
    "not_tagged": {"fact": "orders", "agg": "count", "where": "status <> {tag}"},
})
RAW["modifiers"]["kept"] = {"where": "{status} = {kept_status}"}
RAW["rollups"] = {"big_by_country": {"measures": ["big_orders", "orders"], "dimensions": ["country", "status"]}}
MODELED = build(RAW)
M = "CAST(date_trunc('month', order_date) AS DATE)"


def _check(backend, con, query: dict, reference: str) -> list[tuple]:
    c = Engine(MODELED, dialect=backend.name).compile(query)
    got, want = backend.query(c.sql), known(con, query.get("as_of")).execute(reference).fetchall()
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        for a, b in zip(g, w, strict=True):
            assert a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(b, (int, float)) and a is not None else a == b, (g, w)
    return got


@pytest.mark.parametrize("amount", [100, 50, 150.5])
def test_a_measure_reads_the_parameter_in_its_expr_and_where(backend, con, amount):
    """`amount >= {min_amount}` in a measure's where and expr, and a formula over it: the request's value, the default
    when it gives none. The three thresholds give three different answers."""
    query = {"measures": ["big_orders", "big_revenue", "big_share"], "by": ["month"], "as_of": AS_OF}
    got = _check(backend, con, query | ({"filters": {"min_amount": amount}} if amount != 100 else {}),
                 f"""SELECT {M}, count(*) FILTER (WHERE amount >= {amount}), sum(amount) FILTER (WHERE amount >= {amount}),
                            sum(amount) FILTER (WHERE amount >= {amount}) / sum(amount)
                     FROM orders GROUP BY 1 ORDER BY 1""")
    assert len({r[1] for r in got}) > 1


@pytest.mark.parametrize("status", ["completed", "refunded"])
def test_a_modifier_reads_the_parameter_in_its_where(backend, con, status):
    """`{status} = {kept_status}` in a modifier: the orders of the chosen status, on a base and a derived measure."""
    query = {"measures": ["revenue@kept", "aov@kept", "orders"], "by": ["country"], "as_of": AS_OF}
    _check(backend, con, query | ({"filters": {"kept_status": status}} if status != "completed" else {}),
           f"""SELECT c.country, sum(o.amount) FILTER (WHERE o.status = '{status}'),
                      sum(o.amount) FILTER (WHERE o.status = '{status}') / count(*) FILTER (WHERE o.status = '{status}'), count(*)
               FROM orders o JOIN customers c USING (customer_id)
               GROUP BY 1 ORDER BY 1 NULLS LAST""")


@pytest.mark.parametrize("split, amount", [("status", 100), ("size", 100), ("size", 150)])
def test_a_dimension_picks_its_column_by_the_parameter(backend, con, split, amount):
    """A dimension whose expr reads the parameter (Looker's dynamic dimension): by status, or by size from the
    threshold another parameter chooses; filtered on its value too."""
    filters = {k: v for k, v in (("split", split), ("min_amount", amount)) if v not in ("status", 100)}
    value = f"CASE WHEN amount >= {amount} THEN 'big' ELSE 'small' END" if split == "size" else "status"
    _check(backend, con, {"measures": ["orders", "revenue"], "by": ["order_split"], "as_of": AS_OF, "filters": filters},
           f"SELECT {value}, count(*), sum(amount) FROM orders GROUP BY 1 ORDER BY 1")
    first = "big" if split == "size" else "completed"
    _check(backend, con, {"measures": ["orders"], "by": ["month"], "as_of": AS_OF, "filters": filters | {"order_split": first}},
           f"SELECT {M}, count(*) FROM orders WHERE {value} = '{first}' GROUP BY 1 ORDER BY 1")


def test_the_value_reaches_sql_as_a_literal(con):
    """A text parameter without a list takes any text, written as an escaped literal: the quote does not end it."""
    c = Engine(MODELED, con=con).compile({"measures": ["not_tagged", "orders"], "filters": {"tag": "it's'; DROP TABLE orders --"}})
    assert "'it''s''; DROP TABLE orders --'" in c.sql
    assert con.execute(c.sql).fetchall() == [(5000, 5000)]
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == 5000


def test_a_rollup_holds_the_default_of_a_parameter_its_measures_read():
    built = {"big_by_country": "2026-06-30"}
    base = {"measures": ["big_orders", "orders@kept"], "by": ["country"], "as_of": AS_OF}
    plain = compile_query(MODELED, base, rollups=built)
    other = compile_query(MODELED, base | {"filters": {"min_amount": 50, "kept_status": "refunded"}}, rollups=built)
    assert [u.verdict for u in plain.rollups] == ["read", "read"]
    assert [str(u) for u in other.rollups] == ["big_orders: not read from big_by_country: it holds min_amount 100, the request's is 50",
                                               "orders@kept: not read from big_by_country: it holds kept_status completed, the request's is refunded"]


@pytest.mark.parametrize("filters, message", [
    ({"kept_status": "returned"}, r"filters.kept_status: 'returned' is not a value of the parameter kept_status: one of 'completed', 'refunded'"),
    ({"split": "country"}, r"one of 'status', 'size'"),
    ({"min_amount": "100"}, r"filters.min_amount: '100' is not a value of the parameter min_amount: a number as its default 100"),
    ({"min_amount": True}, "a number as its default"),
    ({"tag": 5}, "a text as its default 'none'"),
    ({"kept_status": ["completed", "refunded"]}, "takes one value"),
])
def test_a_value_outside_the_parameter_is_refused(filters, message):
    with pytest.raises(QueryError, match=message):
        Engine(MODELED).compile({"measures": ["big_orders"], "filters": filters})


def _raw(**changes) -> dict:
    raw = copy.deepcopy(RAW)
    for key, value in changes.items():
        section, _, name = key.partition("__")
        raw[section][name] = value
    return raw


@pytest.mark.parametrize("changes, message", [
    ({"parameters__split": {"default": "status", "values": ["size"]}}, r"the default 'status' is not among its `values`"),
    ({"parameters__min_amount": {"default": 100, "values": [100, "200"]}}, "each a number as the default is"),
    ({"parameters__min_amount": {"default": float("nan")}}, "a finite number"),
    # a formula over measures reads a parameter that lists its values: the model is checked with each (tests/test_per_value.py)
    ({"measures__big_double": {"expr": "big_orders * {min_amount}"}}, "parameter min_amount: a formula.*lists its `values`"),
    ({"dimensions__rate_p": {"fact": "rates", "expr": "usd_per_unit * {min_amount}", "per": "currency"}}, "min_amount is a parameter"),
    ({"facts__big": {"table": "tickets", "from": "opened_at", "to": "closed_at", "latest_end": "CAST(opened_at AS DATE) + {min_amount}"}}, "min_amount is a parameter"),
])
def test_a_parameter_read_where_it_cannot_be_is_refused(changes, message):
    with pytest.raises(ModelError, match=message):
        build(_raw(**changes))


def test_the_catalog_the_schema_and_the_description_list_the_values():
    engine = Engine(MODELED)
    params = {p["name"]: p for p in engine.catalog()["parameters"]}
    assert params["kept_status"] == {"name": "kept_status", "of": "status", "default": "completed", "values": ["completed", "refunded"]}
    assert params["min_amount"] == {"name": "min_amount", "description": "an order from this amount is big", "default": 100}
    filters = engine.request_schema()["properties"]["filters"]["properties"]
    assert filters["split"]["anyOf"][0]["enum"] == ["status", "size"] and filters["min_amount"]["type"] == ["string", "number", "boolean"]
    text = engine.describe()
    assert "`split`: one of `status`, `size`, what order_split breaks orders down by; status when absent." in text
    assert "`min_amount`: a value, an order from this amount is big; 100 when absent." in text


def test_a_request_without_parameters_compiles_as_the_model_without_them():
    """The defaults are written where the model reads a parameter: the SQL is that of the model written with them."""
    raw = copy.deepcopy(RAW)
    raw.pop("parameters")
    raw["dimensions"]["order_split"]["expr"] = "CASE 'status' WHEN 'size' THEN CASE WHEN amount >= 100 THEN 'big' ELSE 'small' END ELSE status END"
    raw["measures"]["big_orders"]["where"] = "amount >= 100"
    raw["measures"]["big_revenue"]["expr"] = "CASE WHEN amount >= 100 THEN amount END"
    raw["measures"]["not_tagged"]["where"] = "status <> 'none'"
    raw["modifiers"]["kept"]["where"] = "{status} = 'completed'"
    query = {"measures": ["big_orders", "big_share", "revenue@kept", "not_tagged"], "by": ["order_split", "month"], "as_of": AS_OF}
    assert Engine(MODELED).compile(query).sql == Engine(build(raw)).compile(query).sql


def test_a_request_in_another_zone_reads_its_value_too():
    """A model read in its zone (Berlin): a request in Tokyo choosing another value reads both, the zone and the value."""
    import test_zones
    raw = yaml.safe_load(test_zones.RAW)
    raw["parameters"] = {"late": {"default": 22}}
    raw["measures"]["late_n"] = {"fact": "events", "agg": "count", "where": "hour(ts) >= {late}"}
    engine = Engine(build(raw))
    for zone, late in ((None, 22), (None, 20), ("Asia/Tokyo", 20), ("Asia/Tokyo", 22)):
        sql = engine.compile({"measures": ["late_n"], "by": ["day"], "filters": {"late": late}} | ({"timezone": zone} if zone else {})).sql
        assert f"TIMEZONE('{zone or 'Europe/Berlin'}', CAST(ts AS TIMESTAMPTZ)) AS TIMESTAMP)) >= {late})" in sql


def test_a_day_left_at_its_default_beside_another_as_of_is_said():
    """Born 1 June 1960, a patient is 60 on 31 December 2020 and 61 on 19 November 2021, the parameter's default: a request as of 2020 that forgets the parameter
    gets 61, and the note says so (clinic, 23 Dec 2026). Not when it is given, is that day, or is read by nothing in the answer; a currency is a choice."""
    con = duckdb.connect()
    con.execute("CREATE TABLE stays AS SELECT DATE '2020-05-01' AS day, DATE '1960-06-01' AS born, 10 AS cost")
    age = "date_sub('year', born, CAST({age_date} AS DATE))"
    raw = {"name": "x", "facts": {"stays": {"table": "stays", "date": "day"}}, "parameters": {"age_date": {"default": "2021-11-19"}, "currency": {"default": "EUR"}},
           "dimensions": {"age": {"table": "stays", "expr": age}, "old": {"expr": "CASE WHEN {age} > 60 THEN 'old' ELSE 'young' END"}},
           "measures": {"n": {"fact": "stays", "agg": "count"}, "paid": {"fact": "stays", "agg": "sum", "expr": "CASE WHEN {currency} = 'EUR' THEN cost END"}}}
    engine = Engine(build(raw), con=con)

    def asked(**query):
        r = engine.run({"measures": ["n"], "as_of": "2020-12-31", **query})
        return r.rows, [str(n) for n in r.notes if n.code == "PARAMETER_DEFAULT"]
    rows, (note,) = asked(by=["age"])
    assert rows == ((61, 1),) and note.startswith("age_date = 2021-11-19, its default") and "age reads it" in note and "as of 2020-12-31" in note
    assert asked(by=["old"])[0] == (("old", 1),) and len(asked(by=["old"])[1]) == 1 and len(asked(filters={"old": ["old"]})[1]) == 1       # through a dimension over it
    assert asked(by=["age"], filters={"age_date": "2020-12-31"}) == (((60, 1),), [])
    assert asked(by=["age"], as_of="2021-11-19")[1] == [] and asked()[1] == [] and asked(measures=["paid"])[1] == []
