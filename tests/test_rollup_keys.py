"""A rollup grouped by the key of a table T answers the dimensions of T and of the tables it joins to, by a join to T,
in `by`, `filters`: the same rows and notes as the fact's rows, with T's key checked as unique."""
from __future__ import annotations

import copy
import random

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL

from maratus import Engine, build, compile_query, rollup_sql
from maratus.dialect import DIALECTS

BUILT = "2026-06-30"
AS_OF = "2026-03-20"
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["dimensions"].update({
    "customer_key": {"table": "customers", "expr": "customer_id"},
    "campaign_key": {"table": "campaigns", "expr": "campaign_id"},
})
RAW["measures"]["avg_amount"] = {"fact": "orders", "agg": "avg", "expr": "amount"}
RAW["rollups"] = {
    "by_customer": {"measures": ["revenue", "orders", "avg_amount"], "dimensions": ["customer_key"], "grain": "month"},
    "by_campaign": {"measures": ["revenue", "orders"], "dimensions": ["campaign_key"], "grain": "month"},
}
MODEL_ = build(RAW)
BUILT_ALL = {name: BUILT for name in MODEL_.rollups}
KEYS = {"customers": 0, "campaigns": 0}


@pytest.fixture(scope="module")
def db():
    c = duckdb.connect()
    c.execute(DATA)
    for r in MODEL_.rollups.values():
        c.execute(f"CREATE TABLE {r.table} AS {rollup_sql(MODEL_, r.name, BUILT)}")
    yield c
    c.close()


def _same(got, want, notes=True) -> None:
    assert len(got.rows) == len(want.rows), (got.rows, want.rows)
    for g, w in zip(got.rows, want.rows):
        assert len(g) == len(w) and all(
            a == b if not isinstance(a, (int, float)) or isinstance(a, bool) else abs(a - b) <= 1e-9 * max(1, abs(a))
            for a, b in zip(g, w)), (g, w)
    if notes:       # a join a rollup cannot count is named in ORPHANS_NOT_COUNTED ("a rollup answers it"), SEMANTICS 11
        got_notes = [n for n in got.notes if not (n.code == "ORPHANS_NOT_COUNTED" and "a rollup answers it" in str(n))]
        assert [n.code for n in got_notes] == [n.code for n in want.notes], (got.notes, want.notes)


def _queries():
    return [
        {"measures": ["revenue", "orders"], "by": ["country"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["acq_channel"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["acq_agency"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["month", "country"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["month"], "filters": {"country": ["DE"]}, "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["month"], "filters": {"or": [{"country": "DE"}, {"acq_channel": "paid"}]}, "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["customer_key"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["month", "agency"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["month"], "filters": {"channel": ["paid"]}, "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["campaign_key"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["country"], "as_of": AS_OF, "totals": True},
        {"measures": ["revenue"], "by": ["country"], "having": {"orders": {"between": [50, None]}}, "as_of": AS_OF},
        {"measures": ["revenue", "orders", "aov", "avg_amount"], "by": ["month", "country"], "as_of": AS_OF},
        {"measures": ["revenue", "buyers"], "by": ["country"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["quarter"], "as_of": AS_OF},
        {"measures": ["revenue"], "by": ["country"], "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF},
        {"measures": ["revenue@shift(-1, month)"], "by": ["month", "country"], "as_of": "2026-03-31"},
    ]


def test_the_dimensions_of_a_table_and_the_tables_it_joins_to_are_answered_through_its_key(db):
    rolled = Engine(MODEL_, con=db, rollups=BUILT_ALL)
    plain = Engine(MODEL_, con=db, rollups={})
    for q in _queries():
        a, b = rolled.run(q), plain.run(q)
        _same(a, b)
    # each query reads the rollup of the key that answers its dimensions
    for q in _queries()[:8]:
        c = rolled.compile(q)
        assert "by_customer AS r" in c.sql or "by_campaign AS r" in c.sql, q
        assert any(u.verdict == "read" for u in c.rollups), q
    # hand-written SQL on the raw tables for the first query
    want = db.execute("""SELECT c.country, sum(o.amount), count(*) FROM orders o LEFT JOIN customers c USING (customer_id)
                         WHERE o.order_date <= DATE '2026-03-20' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    got = rolled.run(_queries()[0]).rows
    assert [[r[0], pytest.approx(r[1], rel=1e-9), r[2]] for r in got] == [[r[0], pytest.approx(r[1], rel=1e-9), r[2]] for r in want]
    # hand-written SQL for a dimension of a table the key table joins to
    want = db.execute("""SELECT aq.channel, sum(o.amount) FROM orders o
                         LEFT JOIN customers c ON c.customer_id = o.customer_id
                         LEFT JOIN campaigns aq ON aq.campaign_id = c.acq_campaign_id
                         WHERE o.order_date <= DATE '2026-03-20' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    got = rolled.run({"measures": ["revenue"], "by": ["acq_channel"], "as_of": AS_OF}).rows
    assert [[r[0], pytest.approx(r[1], rel=1e-9)] for r in got] == [[r[0], pytest.approx(r[1], rel=1e-9)] for r in want]


def test_orphan_rows_of_the_key_join_are_counted_as_from_the_rows(db):
    c = duckdb.connect()
    try:
        c.execute(DATA)
        # put holes: orders whose customer is missing, orders without a customer, customers whose acquisition campaign is missing
        c.execute("""UPDATE orders SET customer_id = 999999 WHERE order_id IN
                     (SELECT order_id FROM orders WHERE order_date <= DATE '2026-03-10' ORDER BY order_id LIMIT 5)""")
        c.execute("""UPDATE orders SET customer_id = NULL WHERE order_id IN
                     (SELECT order_id FROM orders WHERE order_date <= DATE '2026-03-10' ORDER BY order_id DESC LIMIT 2)""")
        c.execute("""UPDATE customers SET acq_campaign_id = 999999 WHERE customer_id IN
                     (SELECT c.customer_id FROM customers c JOIN orders o USING (customer_id)
                      WHERE o.order_date <= DATE '2026-03-10' ORDER BY c.customer_id LIMIT 3)""")
        for r in MODEL_.rollups.values():
            c.execute(f"CREATE TABLE {r.table} AS {rollup_sql(MODEL_, r.name, BUILT)}")
        rolled = Engine(MODEL_, con=c, rollups=BUILT_ALL)
        plain = Engine(MODEL_, con=c, rollups={})
        for q in ({"measures": ["revenue"], "by": ["country"], "as_of": AS_OF},
                  {"measures": ["revenue"], "by": ["acq_channel"], "as_of": AS_OF},
                  {"measures": ["revenue"], "by": ["customer_key"], "as_of": AS_OF},
                  {"measures": ["revenue"], "by": ["month"], "filters": {"country": ["DE"]}, "as_of": AS_OF},
                  {"measures": ["revenue"], "by": ["month"], "filters": {"and": [{"acq_channel": "paid"}]}, "as_of": AS_OF}):
            a, b = rolled.run(q), plain.run(q)
            _same(a, b)
            assert "by_customer AS r" in a.sql, q
        assert "ORPHAN_ROWS" in [n.code for n in rolled.run({"measures": ["revenue"], "by": ["country"], "as_of": AS_OF}).notes]
        a = rolled.run({"measures": ["revenue"], "by": ["country"], "as_of": AS_OF})
        b = plain.run({"measures": ["revenue"], "by": ["country"], "as_of": AS_OF})
        assert [str(n) for n in a.notes] == [str(n) for n in b.notes]
        n = c.execute("""SELECT count(*) FROM orders o LEFT JOIN customers c USING (customer_id)
                         WHERE o.order_date <= DATE '2026-03-20' AND o.customer_id IS NOT NULL AND c.customer_id IS NULL""").fetchone()[0]
        assert n > 0 and f"orders: {n} rows the answer reads have a customer_id that finds no row of customers" in a.notes[0]
    finally:
        c.close()


def test_a_key_not_checked_as_unique_is_not_used_and_the_reason_is_named(db):
    q = {"measures": ["revenue"], "by": ["country"], "as_of": AS_OF}
    engine = Engine(MODEL_, con=db, rollups=BUILT_ALL, check_keys=False)
    c = engine.compile(q)
    assert "by_customer AS r" not in c.sql
    assert any(u.verdict == "not_fit" and "key of customers" in u.why and "not checked as unique" in u.why for u in c.rollups), c.rollups
    a, b = engine.run(q), Engine(MODEL_, con=db, rollups={}, check_keys=False).run(q)
    _same(a, b)
    # a key known to repeat: its table is joined one row per key, so the rollup that says it was built so is read, and nothing is counted twice
    c2 = duckdb.connect()
    try:
        c2.execute(DATA)
        c2.execute(f"CREATE TABLE by_customer AS {rollup_sql(MODEL_, 'by_customer', BUILT)}")
        c2.execute("INSERT INTO customers SELECT * FROM customers WHERE customer_id = (SELECT min(customer_id) FROM customers)")
        e = Engine(MODEL_, con=c2, rollups=BUILT_ALL)
        assert "by_customer AS r" not in e.compile(q).sql and any("customers.customer_id (1 repeated)" in u.why for u in e.compile(q).rollups)
        c2.execute(e.rollup_comment_sql("by_customer", BUILT))
        assert e.profile is not None and e.profile.repeats()["customers"] > 0
        comp = e.compile(q)
        assert "by_customer AS r" in comp.sql
        _same(e.run(q), Engine(MODEL_, con=c2, rollups={}).run(q))
        want = c2.execute(f"""SELECT country, sum(amount) FROM orders LEFT JOIN (SELECT DISTINCT * FROM customers) USING (customer_id)
                              WHERE order_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
        assert [r[0] for r in e.run(q).rows] == [w[0] for w in want] and [r[1] for r in e.run(q).rows] == pytest.approx([w[1] for w in want])
    finally:
        c2.close()


def test_a_stale_key_rollup_is_completed_by_the_rows_after_it(db):
    c = duckdb.connect()
    try:
        c.execute(DATA)
        raw = copy.deepcopy(RAW)
        raw["rollups"] = {"by_customer": {**RAW["rollups"]["by_customer"], "table": "stale_by_customer"}}
        model = build(raw)
        c.execute(f"CREATE TABLE stale_by_customer AS {rollup_sql(model, 'by_customer', '2026-03-19')}")
        rolled = Engine(model, con=c, rollups={"by_customer": "2026-03-19"})
        plain = Engine(model, con=c, rollups={})
        q = {"measures": ["revenue"], "by": ["month", "country"], "filters": {"country": ["DE", "US"]}, "as_of": "2026-03-20"}
        a, b = rolled.run(q), plain.run(q)
        _same(a, b)
        assert "stale_by_customer AS r" in a.sql and "FROM orders AS orders" in a.sql
    finally:
        c.close()


def test_drawn_requests_answer_the_same_with_and_without_the_key_rollups(db):
    rolled = Engine(MODEL_, con=db, rollups=BUILT_ALL)
    plain = Engine(MODEL_, con=db, rollups={})
    base = build(copy.deepcopy(RAW))
    rows = db.execute("SELECT DISTINCT country FROM customers WHERE country IS NOT NULL ORDER BY 1").fetchall()
    countries = [r[0] for r in rows]
    rng = random.Random(11)
    used = 0
    for _ in range(30):
        q: dict = {"measures": rng.sample(["revenue", "orders", "avg_amount", "aov", "revenue@paid"], rng.randint(1, 3)), "as_of": AS_OF}
        key = rng.choice(["country", "acq_channel", "acq_agency", "customer_key", "campaign_key", "agency"])
        if rng.random() < 0.5:
            q["by"] = [key] if rng.random() < 0.5 else ["month", key]
        else:
            q["filters"] = {key: [countries[0]]} if key == "country" else ({"channel": ["paid"]} if key != "agency" else {"country": [countries[0]]})
            q["by"] = ["month"]
        if rng.random() < 0.3:
            q["filters"] = {**q.get("filters", {}), "and": [{"country": countries[-1]} if "country" not in str(q.get("filters")) else {"channel": "paid"}]}
        if rng.random() < 0.25:
            q["totals"] = True
        if rng.random() < 0.25:
            q["period"] = ["2026-01-01", "2026-02-28"]
        a, b = rolled.run(q), plain.run(q)
        _same(a, b)
        if "by_customer AS r" in a.sql or "by_campaign AS r" in a.sql:
            used += 1
    assert used >= 10, used
    assert base.name == "shop"


def test_a_state_rollup_answers_the_dimensions_of_its_key_table_too():
    c = duckdb.connect()
    try:
        c.execute(DATA)
        raw = copy.deepcopy(RAW)
        raw["rollups"] = {"mrr_by_customer": {"measures": ["mrr"], "dimensions": ["customer_key"]}}
        model = build(raw)
        c.execute(f"CREATE TABLE mrr_by_customer AS {rollup_sql(model, 'mrr_by_customer', BUILT)}")
        rolled = Engine(model, con=c, rollups={"mrr_by_customer": BUILT})
        plain = Engine(model, con=c, rollups={})
        for q in ({"measures": ["mrr"], "by": ["country"], "as_of": AS_OF},
                  {"measures": ["mrr"], "by": ["month", "country"], "as_of": AS_OF},
                  {"measures": ["mrr"], "by": ["month"], "filters": {"country": ["DE"]}, "as_of": AS_OF},
                  {"measures": ["mrr"], "by": ["customer_key"], "as_of": AS_OF}):
            a, b = rolled.run(q), plain.run(q)
            _same(a, b)
            assert "mrr_by_customer AS r" in a.sql, q
    finally:
        c.close()


def test_key_rollups_compile_on_every_dialect():
    q = {"measures": ["revenue"], "by": ["month", "country"], "as_of": AS_OF}
    for name, cls in DIALECTS.items():
        sql = rollup_sql(MODEL_, "by_customer", BUILT, dialect=name)
        assert "__orphan_customer_key_0" in sql
        c = compile_query(MODEL_, q, {}, name, BUILT_ALL, None, KEYS)
        assert "by_customer" in c.sql and "LEFT JOIN customers" in c.sql and cls is not None
        c2 = compile_query(MODEL_, {"measures": ["revenue"], "by": ["month", "agency"], "as_of": AS_OF}, {}, name, BUILT_ALL,
                           None, {"customers": 0, "campaigns": 0})
        assert "by_campaign" in c2.sql and "LEFT JOIN campaigns" in c2.sql and "LEFT JOIN agencies" in c2.sql
