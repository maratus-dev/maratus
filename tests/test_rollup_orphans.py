"""The ORPHAN_ROWS note when an answer's measures come from several parts, with and without rollups (orphans.py, SEMANTICS
section 11): every part counts every join the answer reads a dimension through, and a join a rollup cannot count is named
in ORPHANS_NOT_COUNTED ("a rollup answers it"), never left out; the measures of a note are in the order of the request."""
from __future__ import annotations

import random

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL

from maratus import Engine, build, rollup_sql

RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["dimensions"].update({
    "customer_key": {"table": "customers", "expr": "customer_id"},
    "campaign_key": {"table": "campaigns", "expr": "campaign_id"},
})
RAW["measures"].update({
    "avg_amount": {"fact": "orders", "agg": "avg", "expr": "amount"},
    "sd_tip": {"fact": "orders", "agg": "stddev", "expr": "tip"},
    "sd_amt": {"fact": "orders", "agg": "stddev", "expr": "amount"},
    "sd_done": {"fact": "orders", "agg": "stddev", "expr": "amount", "where": "status = 'completed'"},
    "max_amt": {"fact": "orders", "agg": "max", "expr": "amount"},
})
RAW["rollups"] = {
    "by_customer": {"measures": ["revenue", "orders", "avg_amount", "sd_amt", "sd_tip", "sd_done", "max_amt"],
                    "dimensions": ["customer_key", "status"]},
    "by_customer_m": {"measures": ["revenue", "orders", "avg_amount", "sd_amt"], "dimensions": ["customer_key"], "grain": "month"},
    "by_campaign": {"measures": ["revenue", "orders", "sd_amt"], "dimensions": ["campaign_key"], "grain": "month"},
    "by_both": {"measures": ["revenue", "orders", "sd_amt", "sd_tip"], "dimensions": ["campaign_key", "customer_key"]},
}
MODEL_ = build(RAW)


def _dirty(built: str) -> tuple[duckdb.DuckDBPyConnection, dict[str, str]]:
    from test_differential import DIRT
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(DIRT)
    con.execute("UPDATE orders SET customer_id=999999 WHERE order_id%37=0")
    con.execute("UPDATE orders SET campaign_id=888888 WHERE order_id%41=0")
    con.execute("UPDATE customers SET acq_campaign_id=999999 WHERE customer_id%23=0")
    con.execute("UPDATE customers SET country=NULL WHERE customer_id%19=0")
    for r in MODEL_.rollups.values():
        con.execute(f"CREATE TABLE {r.table} AS {rollup_sql(MODEL_, r.name, built)}")
    return con, {name: built for name in MODEL_.rollups}


@pytest.fixture(scope="module")
def dirty_pair():
    con, built = _dirty("2026-03-17")
    yield con, Engine(MODEL_, con=con, rollups=built), Engine(MODEL_, con=con, rollups={})
    con.close()


def _same(a, b) -> None:
    assert len(a.rows) == len(b.rows)
    for x, y in zip(a.rows, b.rows):
        assert len(x) == len(y)
        assert all(abs(float(p) - float(q)) <= 1e-6 * max(1, abs(float(q))) if isinstance(p, (int, float)) and isinstance(q, (int, float))
                   and not isinstance(p, bool) and not isinstance(q, bool) else p == q for p, q in zip(x, y)), (x, y)


def test_mixed_parts_count_every_join_of_the_answer(dirty_pair):
    """The four answers of the brief (dirty data, a stale rollup): rows and all note texts equal with and without rollups."""
    _, rolled, plain = dirty_pair
    queries = [
        {"measures": ["avg_amount@de", "sd_tip@ignore(country)"], "by": ["campaign_key", "quarter"], "as_of": "2026-03-04"},
        {"measures": ["buyers@last(7, day)", "orders@paid", "buyers"], "by": ["acq_agency"], "as_of": "2026-03-23"},
        {"measures": ["orders@ignore(country)"], "by": ["month", "customer_key"], "as_of": "2026-05-25",
         "period": ["2026-03-08", "2026-03-19"], "filters": {"channel": ["paid", "organic"], "or": [{"acq_agency": "north"}, {"country": ["US", "FR"]}]}},
        {"measures": ["sd_amt@ignore(country)", "arppu@shift(-1, month)", "orders@total(country)"], "by": ["customer_key", "month"],
         "as_of": "2026-05-19", "filters": {"status": ["completed"], "or": [{"acq_agency": "north"}, {"country": ["US", "FR"]}]}},
    ]
    for q in queries:
        a, b = rolled.run(q), plain.run(q)
        _same(a, b)
        assert [str(n) for n in a.notes if n.code in ("ORPHAN_ROWS", "ORPHANS_NOT_COUNTED")] == \
               [str(n) for n in b.notes if n.code in ("ORPHAN_ROWS", "ORPHANS_NOT_COUNTED")], q


def test_a_rollup_that_cannot_count_a_join_says_the_count_is_not_known(dirty_pair):
    """max_amt reads the by_customer rollup (whose keys reach customers) and orders@paid the by_both rollup (campaigns):
    the campaign join's count is one no rollup part can tell, so it is ORPHANS_NOT_COUNTED with the rollup reason, while
    the customer join is still counted."""
    _, rolled, plain = dirty_pair
    q = {"measures": ["max_amt", "orders@paid"], "by": ["customer_key"], "as_of": "2026-03-20"}
    a, b = rolled.run(q), plain.run(q)
    assert "by_customer AS r" in a.sql and "by_both AS r" in a.sql
    said = [str(n) for n in a.notes if n.code == "ORPHANS_NOT_COUNTED"]
    assert said == [("orders -> campaigns: nobody counted whether there are rows whose key finds no row of the joined table (a rollup "
                     "answers it): the rollup cannot tell their number")]
    assert not [n for n in a.notes if n.code == "ORPHAN_ROWS" and "campaign_id" in str(n)]
    assert [n for n in a.notes if n.code == "ORPHAN_ROWS" and "customer_id" in str(n)]
    assert [n for n in b.notes if n.code == "ORPHAN_ROWS" and "campaign_id" in str(n)]
    _same(a, b)


def test_the_measures_of_the_after_as_of_note_follow_the_request(dirty_pair):
    """A drawn request whose measures come from parts of different rollups and rows: the names in the note are in the
    request's order with and without rollups."""
    _, rolled, plain = dirty_pair
    q = {"measures": ["sd_done@no_whales", "avg_amount", "aov"], "by": ["day", "acq_channel"], "as_of": "2026-04-05",
         "period": ["2026-01-25", "2026-04-21"], "having": {"orders": {"gt": 5}}}
    a, b = rolled.run(q), plain.run(q)
    _same(a, b)
    assert [str(n) for n in a.notes] == [str(n) for n in b.notes]
    said = [str(n) for n in a.notes if "empty, not 0, in a row after as_of" in str(n)]
    assert len(said) == 1 and said[0].startswith("sd_done@no_whales, avg_amount, revenue, orders: ")


def test_drawn_requests_with_measures_of_different_parts_compare_rows_and_notes():
    """Drawn requests with several measures at once (rollup and rows, two rollups, a stale rollup): rows equal and every
    note text equal, save a join a rollup cannot count, which is named in ORPHANS_NOT_COUNTED ("a rollup answers it")."""
    con, built = _dirty("2026-03-17")
    try:
        rolled, plain = Engine(MODEL_, con=con, rollups=built), Engine(MODEL_, con=con, rollups={})
        rng = random.Random(11)
        measures = ["revenue", "orders", "avg_amount", "sd_amt", "sd_tip", "sd_done", "max_amt", "aov", "buyers", "arppu"]
        dims = ["country", "acq_channel", "acq_agency", "channel", "agency", "segment", "status", "customer_key", "campaign_key"]
        used = 0
        for _ in range(80):
            ms = list(dict.fromkeys(rng.choice(measures) + rng.choice(["", "", "", "@paid", "@de", "@shift(-1, month)", "@shift(1, week)",
                                                                         "@last(7, day)", "@last(2, month)", "@to_date(month)", "@total(country)",
                                                                         "@ignore(country)", "@D30", "@no_whales"])
                                       for _ in range(rng.randint(1, 3))))
            by = rng.sample(dims, rng.choice([0, 1, 1, 2])) + rng.choice([[], ["month"], ["week"], ["quarter"], ["day"]])
            rng.shuffle(by)
            q: dict = {"measures": ms, "by": by, "as_of": "2026-03-20"}
            if rng.random() < .5:
                q["period"] = ["2026-01-15", "2026-03-28"]
            if rng.random() < .35:
                q["filters"] = {rng.choice(["country", "acq_channel", "channel", "status"]): ["DE", "FR"]}
            if rng.random() < .25:
                q["filters"] = {**q.get("filters", {}), **rng.choice([{"or": [{"country": "DE"}, {"channel": "paid"}]}, {"and": [{"acq_channel": "paid"}]},
                                                                      {"or": [{"acq_agency": "north"}, {"country": ["US", "FR"]}]}])}
            if rng.random() < .15:
                q["having"] = {"orders": {"gt": 5}}
            if rng.random() < .15:
                q["min_group"] = False
            try:
                a, b = rolled.run(q), plain.run(q)
            except Exception as x:
                if type(x).__name__ in ("QueryError", "Conflict", "UnknownDimension"):
                    continue
                raise
            _same(a, b)
            if any(u.verdict == "read" for u in rolled.compile(q).rollups):
                used += 1
            an, bn = sorted(str(n) for n in a.notes), sorted(str(n) for n in b.notes)
            if an != bn:
                rolled_only = [n for n in an if n not in bn]
                plain_only = [n for n in bn if n not in an]
                assert rolled_only and all("(a rollup answers it)" in n for n in rolled_only), (q, an, bn)
                assert all(n.startswith("orders: ") and "rows the answer reads" in n for n in plain_only), (q, an, bn)
        assert used >= 20, used
    finally:
        con.close()
