"""Answers as known at a moment (`known_as_of`, a fact's `loaded_at`) and why a number sent then changed since
(`revision`, `revision_drivers`). The shop's orders get a load time: each the day after its date, some March orders
much later, one at the moment itself, one without a time; every number is counted by hand on the raw tables."""
from __future__ import annotations

import datetime as dt
import math

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, TABLES, Backend, said

from maratus import Engine, QueryError, build, compile_query, parse
from maratus.__main__ import main
from maratus.errors import Conflict

SENT = "2026-04-02T09:00"                       # the moment the March report was sent (no zone: the model's, UTC)
MOMENT = "TIMESTAMP '2026-04-02 09:00:00'"
MARCH = ["2026-03-01", "2026-03-31"]
LOADED = f"""
ALTER TABLE orders ADD COLUMN loaded_at TIMESTAMP;
UPDATE orders SET loaded_at = CAST(order_date AS TIMESTAMP) + INTERVAL 30 HOUR;
-- late: a third of the orders of 15-31 March came on 10 April, and every order of 3 March
UPDATE orders SET loaded_at = TIMESTAMP '2026-04-10 08:00:00' WHERE order_date BETWEEN DATE '2026-03-15' AND DATE '2026-03-31' AND order_id % 3 = 0;
UPDATE orders SET loaded_at = TIMESTAMP '2026-04-10 08:00:00' WHERE order_date = DATE '2026-03-03';
-- at the moment itself (known: SQL:2011's AS OF holds a row that starts then), and one without a time (loaded before any)
UPDATE orders SET loaded_at = {MOMENT} WHERE order_id = (SELECT min(order_id) FROM orders WHERE order_date = DATE '2026-03-31');
UPDATE orders SET loaded_at = NULL WHERE order_id = (SELECT max(order_id) FROM orders WHERE order_date = DATE '2026-03-30');
"""
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")
KNOWN = f"(o.loaded_at IS NULL OR o.loaded_at <= {MOMENT})"


def _model():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["loaded_at"] = "loaded_at"
    return build(raw)


@pytest.fixture(scope="module")
def shop():
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(LOADED)
    yield c, Engine(_model(), con=c)
    c.close()


def test_the_data_tells_known_rows_from_late_ones(shop):
    c, _ = shop
    late, edge, blank = c.execute(f"SELECT count(*) FILTER (WHERE NOT {KNOWN}), count(*) FILTER (WHERE o.loaded_at = {MOMENT}), "
                                  "count(*) FILTER (WHERE o.loaded_at IS NULL) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'").fetchone()
    assert late > 100 and edge == 1 and blank == 1


def test_known_as_of_reads_the_rows_loaded_by_then(backend, shop):
    c, _ = shop
    model = _model()
    if backend.other is None:
        engine, run = Engine(model, con=c), c
    else:
        for t in TABLES:
            c.execute(f"CREATE OR REPLACE TABLE kn_{t} AS SELECT * FROM {t}")
        engine = Engine(model, tables=Backend(backend.name, c, backend.other).load(TABLES, prefix="kn_"), dialect=backend.name)
        run = None
    q = {"measures": ["revenue", "orders", "buyers"], "by": ["country"], "period": MARCH, "known_as_of": SENT, "min_group": False}
    compiled = engine.compile(q)
    got = sorted(backend.query(compiled.sql) if run is None else c.execute(compiled.sql).fetchall(), key=lambda r: (r[0] is None, r[0]))
    want = c.execute(f"""SELECT cu.country, sum(o.amount), count(*), count(DISTINCT o.customer_id) FROM orders o JOIN customers cu USING (customer_id)
                         WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND {KNOWN}
                         GROUP BY cu.country ORDER BY cu.country NULLS LAST""").fetchall()
    assert [r[0] for r in got] == [r[0] for r in want]
    for g, w in zip(got, want):
        assert g[1] == pytest.approx(w[1], rel=1e-9) and g[2:] == w[2:], (g, w)
    assert compiled.as_of == dt.date(2026, 4, 1)          # the day it was asked as of then: the moment's day less the lag
    assert [n.code for n in said(compiled.notes, backend)] == ["KNOWN_AS_OF"], compiled.notes
    assert "of orders" in compiled.notes[0]


def test_the_answer_with_known_as_of_is_the_report_of_then(shop):
    """The report computed on 2 April, on the data as it was then, against today's data read as known then."""
    _, engine = shop
    then = duckdb.connect()
    then.execute(DATA)
    then.execute(LOADED)
    then.execute(f"DELETE FROM orders WHERE NOT (loaded_at IS NULL OR loaded_at <= {MOMENT})")
    q = {"measures": ["revenue", "aov", "buyers"], "by": ["channel"], "period": "last 1 month"}
    sent = Engine(_model(), con=then).run({**q, "as_of": "2026-04-01"})
    again = engine.run({**q, "known_as_of": SENT})
    assert again.dates is not None and again.dates["period"] == (dt.date(2026, 3, 1), dt.date(2026, 3, 31))
    assert again.to_dict()["dates"]["known_as_of"] == "2026-04-02T09:00:00+00:00"
    assert len(sent.rows) == len(again.rows)
    for a, b in zip(sent.rows, again.rows):
        assert a[0] == b[0] and all(math.isclose(x, y, rel_tol=1e-9) for x, y in zip(a[1:], b[1:])), (a, b)
    now = engine.run({**q, "as_of": "2026-04-01"})
    assert now.rows[0][1] != pytest.approx(again.rows[0][1])          # the late rows changed it


def test_the_moment_in_a_zone_and_a_date_alone(shop):
    c, engine = shop
    hour = {"measures": ["orders"], "period": MARCH}
    # 11:00 in Berlin (summer time, +02:00) is 09:00 UTC; a date alone is the end of that day
    for given, moment in (("2026-04-02T11:00:00+02:00", MOMENT), ("2026-04-02", "TIMESTAMP '2026-04-03 00:00:00'"),
                          ("2026-04-02T11:00", MOMENT)):
        body = {**hour, "known_as_of": given, **({"timezone": "Europe/Berlin"} if given == "2026-04-02T11:00" else {})}
        n = c.execute(f"SELECT count(*) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' "
                      f"AND (o.loaded_at IS NULL OR o.loaded_at <= {moment})").fetchone()[0]
        assert engine.run(body).rows[0][0] == n, given
    assert parse(engine.model, {**hour, "known_as_of": "2026-04-02"}).as_of == dt.date(2026, 4, 1)
    assert parse(engine.model, {**hour, "known_as_of": SENT, "as_of": "2026-03-20"}).as_of == dt.date(2026, 3, 20)


def test_a_fact_without_loaded_at_is_read_whole_with_a_note(shop):
    c, engine = shop
    r = engine.run({"measures": ["revenue", "spend"], "period": MARCH, "known_as_of": SENT})
    spend = c.execute("SELECT sum(cost) FROM ad_spend WHERE day BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'").fetchone()[0]
    revenue = c.execute(f"SELECT sum(amount) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND {KNOWN}").fetchone()[0]
    assert r.rows[0] == (pytest.approx(revenue), pytest.approx(spend))
    note = next(n for n in r.notes if n.code == "KNOWN_AS_OF")
    assert "of orders" in note and "spend read whole" in note


def test_a_fact_only_a_dimension_reads_is_named_too(shop):
    """New customers by a dimension from the orders: the orders are read as known then, though no measure of the request is theirs."""
    _, engine = shop
    note = engine.run({"measures": ["new_customers"], "by": ["orders_d7"], "period": MARCH, "known_as_of": SENT}).notes[0]
    assert note.code == "KNOWN_AS_OF" and "of orders" in note and "customers read whole" in note, note


def test_the_rows_behind_a_cell_as_known_then(shop):
    c, engine = shop
    rows = engine.rows({"measures": ["revenue"], "period": ["2026-03-03", "2026-03-04"], "known_as_of": SENT}, {}, limit=1000)
    want = c.execute(f"SELECT count(*) FROM orders o WHERE order_date BETWEEN DATE '2026-03-03' AND DATE '2026-03-04' AND {KNOWN}").fetchone()[0]
    assert len(rows.rows) == want and all(r[1] == dt.date(2026, 3, 4) for r in rows.rows)      # every order of 3 March came late


def test_known_as_of_is_refused_where_it_cannot_hold(shop):
    _, engine = shop
    with pytest.raises(Conflict, match="give one of them"):
        engine.compile({"measures": ["revenue"], "known_as_of": SENT, "snapshot": 3})
    with pytest.raises(QueryError, match="known_as_of: expected a moment"):
        engine.compile({"measures": ["revenue"], "known_as_of": "yesterday"})
    with pytest.raises(QueryError, match="known_as_of: a feature table"):
        engine.compile_features({"measures": ["revenue"], "known_as_of": SENT}, ["2026-03-31"])


def test_known_as_of_compiles_on_every_dialect(shop):
    _, engine = shop
    for dialect in DIALECTS:            # the orders and the inner statement of orders_d7 read the rows known then
        sql = compile_query(engine.model, {"measures": ["revenue"], "by": ["orders_d7"], "period": MARCH, "known_as_of": SENT}, dialect=dialect).sql
        assert sql.count("2026-04-02 09:00:00") >= 2, dialect


def test_a_difference_takes_known_as_of_as_one_difference(shop):
    c, engine = shop
    base = {"measures": ["revenue"], "period": MARCH, "as_of": "2026-04-01"}
    r = engine.difference({**base, "known_as_of": SENT}, base)
    late = c.execute(f"SELECT sum(amount) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND NOT {KNOWN}").fetchone()[0]
    assert r.rows[1][1].startswith("known_as_of: ") and r.rows[1][2] == pytest.approx(late)


def _by_day(c, flag: str) -> dict[dt.date, float]:
    return dict(c.execute(f"SELECT order_date, sum(amount) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' "
                          f"AND {flag} GROUP BY order_date").fetchall())


def test_revision_by_day_names_the_late_rows_and_their_days(shop):
    c, engine = shop
    r = engine.revision({"measures": ["revenue"], "period": "last 1 month"}, SENT, "day", limit=40)
    then, now = _by_day(c, KNOWN), _by_day(c, "TRUE")
    assert r.columns == ("day", "then", "now", "change", "share", "is_total")
    total = sum(now.values()) - sum(then.values())
    body = [x for x in r.rows if not x[-1]]
    assert len(body) == len(now)
    for day, a, b, ch, share, _ in body:
        assert a == pytest.approx(then.get(day, 0.0)) and b == pytest.approx(now[day]) and ch == pytest.approx(now[day] - then.get(day, 0.0))
        assert share == pytest.approx(ch / total)
    changes = [abs(x[3]) for x in body]
    assert changes == sorted(changes, reverse=True) and body[0][0] == dt.date(2026, 3, 3)     # every order of 3 March came late
    assert r.rows[-1][1:] == (pytest.approx(sum(then.values())), pytest.approx(sum(now.values())), pytest.approx(total), 1.0, True)
    late = c.execute(f"SELECT count(*) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND NOT {KNOWN}").fetchone()[0]
    note = next(n for n in r.notes if n.code == "REVISION")
    assert f"{late:,} of orders" in note and "as of 2026-04-01" in note and "by day, the largest: 2026-03-03" in note


def test_revision_of_a_ratio_by_country_without_a_share(shop):
    c, engine = shop
    r = engine.revision({"measures": ["aov"], "period": MARCH, "filters": {"country": ["DE", "FR"]}}, SENT, "country")
    sql = """SELECT cu.country, sum(o.amount) / count(*) FROM orders o JOIN customers cu USING (customer_id)
             WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND cu.country IN ('DE', 'FR') AND {} GROUP BY cu.country"""
    then, now = dict(c.execute(sql.format(KNOWN)).fetchall()), dict(c.execute(sql.format("TRUE")).fetchall())
    assert r.columns == ("country", "then", "now", "change", "is_total")
    assert {x[0]: x[1:3] for x in r.rows if not x[-1]} == {k: (pytest.approx(then[k]), pytest.approx(now[k])) for k in now}
    assert [n.code for n in r.notes][:2] == ["REVISION", "REVISION_NOT_ADDITIVE"]


def test_revision_drivers_ranks_the_split_of_a_ratio_between_the_readings(shop):
    c, engine = shop
    r = engine.revision_drivers({"measures": ["aov"], "period": MARCH}, SENT, dimensions=["country", "channel"])
    assert r.columns == ("dimension", "groups", "mix", "rate", "top", "top_lift", "explained") and {x[0] for x in r.rows} <= {"country", "channel"}
    then, now = (c.execute(f"SELECT sum(amount) / count(*) FROM orders o WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND {f}")
                 .fetchone()[0] for f in (KNOWN, "TRUE"))
    country = next(x for x in r.rows if x[0] == "country")
    assert country[2] + country[3] == pytest.approx(now - then)          # mix and rate add up to the change between the readings
    assert r.notes[0].code == "REVISION" and f"{now - then:,.6g}" in r.notes[0]
    with pytest.raises(Conflict, match="each group's own change is `revision`"):
        engine.revision_drivers({"measures": ["revenue"], "period": MARCH}, SENT)


def test_revision_refuses_what_its_readings_set(shop):
    _, engine = shop
    with pytest.raises(Conflict, match="`sent`"):
        engine.revision({"measures": ["revenue"], "known_as_of": SENT}, SENT)
    with pytest.raises(Conflict, match="the dimension is the breakdown"):
        engine.revision({"measures": ["revenue"], "by": ["country"]}, SENT)
    with pytest.raises(QueryError, match="needs `period`"):
        engine.revision_drivers({"measures": ["aov"]}, SENT)


def test_the_command_revision(shop, tmp_path, capsys):
    c, _ = shop
    path = tmp_path / "shop.duckdb"
    c.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in TABLES:
        c.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    c.execute("DETACH f")
    model = tmp_path / "model.yaml"
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["loaded_at"] = "loaded_at"
    model.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    assert main(["revision", str(model), str(path), "--request", '{"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"]}',
                 "--sent", SENT, "--dimension", "country"]) == 0
    assert "revision: revenue over 2026-03-01 to 2026-03-31 as of 2026-04-01" in capsys.readouterr().out
