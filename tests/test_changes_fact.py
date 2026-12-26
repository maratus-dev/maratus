"""A fact of changes (`changes:` on a fact): a fact of intervals the engine derives from a column of another fact's rows,
instead of a change table built upstream (REES46's prices, a music service's plan). The shop's price tags: a product's price
moves every ten days through three values, so a price comes back to one it had before and most tags repeat the price in
force; some tags have no price or 0, two tags of one product at one moment carry two prices, one a price and none.
Every engine test compares with SQL written by hand against the raw tables."""
from __future__ import annotations

import duckdb
import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build

AS_OF = "2026-04-30"
# the prices in force, by hand: of the tags above 0, per product and moment the highest; a row where it differs from the
# product's price before; each until the product's next row
CHANGES = """(WITH s AS (SELECT product_id, seen_at, price,
                               row_number() OVER (PARTITION BY product_id, seen_at ORDER BY price DESC NULLS LAST) AS r
                        FROM price_tags WHERE price > 0),
                   k AS (SELECT product_id, seen_at, price, lag(price) OVER (PARTITION BY product_id ORDER BY seen_at) AS prev,
                                row_number() OVER (PARTITION BY product_id ORDER BY seen_at) AS n FROM s WHERE r = 1),
                   c AS (SELECT product_id, seen_at AS f, price, prev FROM k WHERE n = 1 OR price IS DISTINCT FROM prev)
              SELECT *, lead(f) OVER (PARTITION BY product_id ORDER BY f) AS t FROM c)"""
MONTHS = "(SELECT CAST(m AS DATE) AS m, least(CAST(m + INTERVAL 1 MONTH AS DATE), DATE '2026-05-01') AS e FROM range(DATE '2025-12-01', DATE '2026-05-01', INTERVAL 1 MONTH) t(m))"


def _raw(facts: dict | None = None, dimensions: dict | None = None, measures: dict | None = None) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"].update(facts or {})
    raw["dimensions"].update(dimensions or {})
    raw["measures"].update(measures or {})
    return raw


def _rows(backend, raw: dict | None, q: dict) -> list[tuple]:
    engine = Engine(build(raw), dialect=backend.name) if raw is not None else Engine.from_file(MODEL, dialect=backend.name)
    return backend.query(engine.compile(q).sql)


def test_the_tags_tell_the_right_rule_from_plausible_wrong_ones(con):
    """A tag per row, the distinct prices, the lowest of a tie, a tag without a price as a change: each gives other rows."""
    tags, rows, distinct = con.execute(f"""SELECT (SELECT count(*) FROM price_tags WHERE price > 0), (SELECT count(*) FROM {CHANGES} x),
                                                  (SELECT count(*) FROM (SELECT DISTINCT product_id, price FROM price_tags WHERE price > 0))""").fetchone()
    assert tags > 3 * rows and rows > distinct                 # most tags repeat the price in force; prices come back
    ties = con.execute("SELECT count(*) FROM (SELECT product_id, seen_at FROM price_tags GROUP BY ALL HAVING count(DISTINCT coalesce(price, -1)) > 1)").fetchone()[0]
    assert ties == 2
    assert con.execute(f"SELECT price FROM {CHANGES} x WHERE product_id = 2 AND f = TIMESTAMP '2026-02-03 12:00:00'").fetchall() in ([(41.0,)], [])
    assert con.execute("SELECT count(*) FROM price_tags WHERE price IS NULL OR price = 0").fetchone()[0] > 20


def test_prices_in_force_and_their_starts_by_month(con, backend):
    """Products priced at the end of each month, their average price, the prices that started in it (a first price, then
    each change), from the data start (31 December) to as_of."""
    got = _rows(backend, None, {"measures": ["priced_products", "avg_price", "price_starts"], "by": ["month"], "as_of": AS_OF})
    want = con.execute(f"""SELECT m.m, count(c.product_id), avg(c.price), (SELECT count(*) FROM {CHANGES} x WHERE x.f >= m.m AND x.f < m.e)
                           FROM {MONTHS} m LEFT JOIN {CHANGES} c ON c.f < m.e AND (c.t IS NULL OR c.t >= m.e)
                           GROUP BY m.m, m.e ORDER BY 1""").fetchall()
    assert len(got) == len(want) == 5
    for g, w in zip(got, want):
        assert g[0] == w[0] and g[1] == w[1] and g[3] == w[3] and g[2] == pytest.approx(w[2], rel=1e-9)


def test_a_price_in_force_read_on_other_facts_rows(con, backend):
    """Carts at the price of their product in force when carted (a dimension of a state per product): an ASOF join by hand."""
    got = _rows(backend, None, {"measures": ["cart_value"], "by": ["month"], "as_of": AS_OF})
    want = con.execute(f"""SELECT CAST(date_trunc('month', e.event_time) AS DATE), sum(c.price) FROM events e
                           LEFT JOIN {CHANGES} c ON c.product_id = e.product_id AND c.f <= e.event_time AND (c.t IS NULL OR e.event_time < c.t)
                           WHERE e.event_type = 'cart' AND e.event_time < DATE '2026-05-01' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[0], pytest.approx(float(g[1]))) for g in got] == [(w[0], float(w[1])) for w in want] and len(got) == 4


def test_by_a_dimension_of_the_derived_table_and_filtered(con, backend):
    """By the product's name (a table the fact joins), filtered, on one day: the state of a fact of changes is any state."""
    q = {"measures": ["avg_price", "price_starts"], "by": ["product_name"], "period": ["2026-02-01", "2026-02-28"],
         "filters": {"product_name": ["Kite", "Atlas"]}, "as_of": AS_OF}
    got = _rows(backend, None, q)
    want = con.execute(f"""SELECT p.product_name, avg(c.price) FILTER (WHERE c.f < DATE '2026-03-01' AND (c.t IS NULL OR c.t >= DATE '2026-03-01')),
                                  count(*) FILTER (WHERE c.f >= DATE '2026-02-01' AND c.f < DATE '2026-03-01')
                           FROM {CHANGES} c JOIN products p USING (product_id) WHERE p.product_name IN ('Kite', 'Atlas') GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[0], pytest.approx(g[1]), g[2]) for g in got] == [tuple(w) for w in want]


# the customer's campaign, from the campaign of each event: keyed by the entity, so a fact of the entity, without `where`
CAMPAIGNS = {"campaign_log": {"changes": {"of": "events", "key": "customer_id", "value": {"campaign": "campaign_id"}, "pick": "min"}}}
CAMPAIGN_ROWS = """(WITH s AS (SELECT customer_id, event_time, campaign_id,
                                     row_number() OVER (PARTITION BY customer_id, event_time ORDER BY campaign_id NULLS LAST) AS r FROM events),
                        k AS (SELECT *, lag(campaign_id) OVER (PARTITION BY customer_id ORDER BY event_time) AS prev,
                                     row_number() OVER (PARTITION BY customer_id ORDER BY event_time) AS n FROM s WHERE r = 1),
                        c AS (SELECT customer_id, event_time AS f, campaign_id FROM k WHERE n = 1 OR campaign_id IS DISTINCT FROM prev)
                   SELECT *, lead(f) OVER (PARTITION BY customer_id ORDER BY f) AS t FROM c)"""


def test_a_fact_of_changes_of_the_entity(con, backend):
    """Keyed by the entity of the events: the customers by the campaign of their latest event, at the end of each month
    (a dimension of a state of the entity), and the changes of campaign by the customer's country."""
    raw = _raw(CAMPAIGNS, {"campaign_now": {"fact": "campaign_log", "expr": "campaign"}},
               {"on_campaign": {"fact": "campaign_log", "agg": "count", "read": "closing"}, "campaign_switches": {"fact": "campaign_log", "agg": "count", "read": "started"},
                "campaign_customers": {"fact": "campaign_log", "agg": "count_distinct", "expr": "customer_id", "read": "closing", "where": "campaign = 3"}})
    assert build(raw).facts["campaign_log"].entity == "customer_id"
    got = _rows(backend, raw, {"measures": ["on_campaign", "campaign_customers"], "by": ["month"], "as_of": AS_OF})
    want = con.execute(f"""SELECT m.m, count(c.customer_id), count(DISTINCT c.customer_id) FILTER (WHERE c.campaign_id = 3)
                           FROM (SELECT * FROM {MONTHS} WHERE m >= DATE '2026-01-01') m
                           LEFT JOIN {CAMPAIGN_ROWS} c ON c.f < m.e AND (c.t IS NULL OR c.t >= m.e) GROUP BY m.m ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == [tuple(w) for w in want] and len(got) == 4
    got = _rows(backend, raw, {"measures": ["campaign_switches"], "by": ["country"], "as_of": AS_OF, "period": ["2026-02-01", "2026-03-31"]})
    want = con.execute(f"""SELECT u.country, count(*) FROM {CAMPAIGN_ROWS} c JOIN customers u USING (customer_id)
                           WHERE c.f >= DATE '2026-02-01' AND c.f < DATE '2026-04-01' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == [tuple(w) for w in want] and len(got) > 3


def test_an_empty_value_is_a_change(con, backend):
    """Without `where`, a tag without a price is a value: the price becomes empty there (a row starts), and a tie of a
    price with none takes the price under `max` (an empty value is below every other), none under `min`."""
    def rows(ties: str) -> str:
        order = "price DESC NULLS LAST" if ties == "max" else "price ASC NULLS LAST"
        return f"""(WITH s AS (SELECT product_id, seen_at, price, row_number() OVER (PARTITION BY product_id, seen_at ORDER BY {order}) AS r FROM price_tags),
                         k AS (SELECT *, lag(price) OVER (PARTITION BY product_id ORDER BY seen_at) AS prev,
                                      row_number() OVER (PARTITION BY product_id ORDER BY seen_at) AS n FROM s WHERE r = 1)
                    SELECT product_id, seen_at AS f, price FROM k WHERE n = 1 OR price IS DISTINCT FROM prev)"""
    for ties in ("max", "min"):
        raw = _raw({"raw_prices": {"changes": {"of": "price_tags", "key": "product_id", "value": "price", "pick": ties}}},
                   measures={"raw_starts": {"fact": "raw_prices", "agg": "count", "read": "started"},
                             "emptied": {"fact": "raw_prices", "agg": "count", "read": "started", "where": "price IS NULL"}})
        got = _rows(backend, raw, {"measures": ["raw_starts", "emptied"], "by": ["month"], "as_of": AS_OF})
        want = con.execute(f"""SELECT CAST(date_trunc('month', f) AS DATE), count(*), count(*) FILTER (WHERE price IS NULL)
                               FROM {rows(ties)} x GROUP BY 1 ORDER BY 1""").fetchall()
        assert [tuple(g) for g in got] == [tuple(w) for w in want] and sum(w[2] for w in want) > 10


def test_check_reads_the_derived_table(con):
    """`check` reads the derived table's columns as a table's: the model agrees with the tables."""
    report = Engine.from_file(MODEL, con=con).check()
    assert report.ok, report


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_compiles_on_every_dialect(dialect):
    """SQL for each of the seven databases, no database needed: the derivation is standard SQL with the dialect's `same`."""
    engine = Engine(build(_raw(CAMPAIGNS, {"campaign_now": {"fact": "campaign_log", "expr": "campaign"}},
                               {"on_campaign": {"fact": "campaign_log", "agg": "count", "read": "closing"}})), dialect=dialect)
    for q in [{"measures": ["priced_products", "avg_price", "price_starts"], "by": ["month"], "as_of": AS_OF},
              {"measures": ["cart_value"], "by": ["week"], "as_of": AS_OF},
              {"measures": ["on_campaign", "revenue"], "by": ["campaign_now"], "as_of": AS_OF}]:
        sql = engine.compile(q).sql
        assert "price_tags" in sql or "events" in sql
        # the change of a value is the dialect's `same`: PostgreSQL's two equalities a hash join takes, IS NOT DISTINCT
        # FROM elsewhere (ClickHouse's `<=>`, SQL Server 2022's own; Oracle's written by the dialect)
        assert ("IS NOT DISTINCT FROM" in sql) == (dialect not in ("postgres", "oracle"))


@pytest.mark.parametrize(("change", "error"), [
    ({"pick": None}, "pick says which"),
    ({"of": "nothing"}, "of names the fact"),
    ({"of": "subscriptions"}, "a fact of intervals"),
    ({"value": "product_id"}, "the name is the key"),
    ({"value": {"valid_from": "price"}}, "the moment a row starts"),
    ({"where": "{country} = 'DE'"}, "reads {country}"),
    ({"where": "orders.amount > 0"}, "reads orders"),
    ({"key": "lower(x)"}, "expected a plain name"),
    ({"by": "x"}, "unknown key 'by'"),
])
def test_a_wrong_derivation_is_refused(change, error):
    spec = {"of": "price_tags", "key": "product_id", "value": "price", "where": "price > 0", "pick": "max", **change}
    with pytest.raises(ModelError, match=error):
        build(_raw({"prices": {"changes": {k: v for k, v in spec.items() if v is not None}, "joins": {"products": "product_id"}}}))


@pytest.mark.parametrize(("fact", "error"), [
    ({"table": "price_tags"}, "`table` does not go with `changes`"),
    ({"from": "seen_at"}, "`from` does not go with `changes`"),
    ({"entity": "customer_id"}, "`entity` does not go with `changes`"),
    ({"joins": {"products": "sku"}}, "is no column of the derived table"),
    ({"previous": {"previous_price": "amount"}}, "amount is no column of the derived table"),
])
def test_keys_of_a_fact_of_changes(fact, error):
    spec = {"changes": {"of": "price_tags", "key": "product_id", "value": "price", "pick": "max"}, **fact}
    with pytest.raises(ModelError, match=error):
        build(_raw({"prices": spec}))


def test_the_derived_table_takes_no_other_table_name():
    """A fact reading a table named as a fact of changes, or a fact of changes named as a table read: refused."""
    with pytest.raises(ModelError, match="derived table of a fact of changes"):
        build(_raw({"more": {"table": "prices", "date": "valid_from"}}))
    with pytest.raises(ModelError, match="give the fact of changes another name"):
        build(_raw({"ad_spend": {"changes": {"of": "events", "key": "customer_id", "value": "campaign_id", "pick": "max"}}}))


def test_price_cuts_read_the_previous_row_of_the_product(con, backend):
    """`previous_per: product_id`: the previous row of the same product (the fact has no entity), so a cut is a price below
    the product's price before it; the product's first price is no cut."""
    got = _rows(backend, None, {"measures": ["price_cuts", "price_starts"], "by": ["month"], "as_of": AS_OF})
    want = con.execute(f"""SELECT m.m, (SELECT count(*) FROM {CHANGES} x WHERE x.f >= m.m AND x.f < m.e AND x.price < x.prev),
                                  (SELECT count(*) FROM {CHANGES} x WHERE x.f >= m.m AND x.f < m.e) FROM {MONTHS} m ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == [tuple(w) for w in want] and 0 < sum(w[1] for w in want) < sum(w[2] for w in want)


def test_previous_per_on_a_fact_without_an_entity(con, backend):
    """The ad spend of a campaign the day before it spent (a fact without an entity: refused before `previous_per`)."""
    raw = _raw(measures={"spend_up": {"fact": "spend", "agg": "count", "where": "cost > previous_cost"},
                         "spend_change": {"fact": "spend", "agg": "sum", "expr": "cost - previous_cost"}})
    raw["facts"]["spend"].update(previous={"previous_cost": "cost"}, previous_per="campaign_id")
    got = _rows(backend, raw, {"measures": ["spend_up", "spend_change"], "by": ["month"], "period": ["2026-01-01", AS_OF], "as_of": AS_OF})
    want = con.execute("""SELECT CAST(date_trunc('month', day) AS DATE), count(*) FILTER (WHERE cost > p), sum(cost - p)
                          FROM (SELECT *, lag(cost) OVER (PARTITION BY campaign_id ORDER BY day) AS p FROM ad_spend)
                          WHERE day <= DATE '2026-04-30' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[0], g[1], pytest.approx(float(g[2]))) for g in got] == [(w[0], w[1], float(w[2])) for w in want] and len(got) >= 3
    assert con.execute("SELECT count(*) FROM (SELECT campaign_id, day FROM ad_spend GROUP BY ALL HAVING count(*) > 1)").fetchone()[0] == 0


def test_previous_per_needs_previous_and_previous_needs_a_sequence():
    raw = _raw()
    raw["facts"]["spend"]["previous"] = {"previous_cost": "cost"}
    with pytest.raises(ModelError, match="previous_per names the column whose rows"):
        build(raw)
    raw = _raw()
    raw["facts"]["orders"]["previous_per"] = "campaign_id"
    with pytest.raises(ModelError, match="the fact has none of them"):
        build(raw)


def test_ties_by_the_mean(con, backend):
    """`pick: avg`: the mean of a product's prices at one moment (41 and 39.5 at noon on 3 February: 40.25), a change
    where the mean differs from the price before (a hospital's weights of one day)."""
    raw = _raw({"mean_prices": {"changes": {"of": "price_tags", "key": "product_id", "value": "price", "where": "price > 0", "pick": "avg"}}},
               measures={"mean_price": {"fact": "mean_prices", "agg": "sum", "expr": "price", "read": "closing"},
                         "mean_starts": {"fact": "mean_prices", "agg": "count", "read": "started"}})
    got = _rows(backend, raw, {"measures": ["mean_price", "mean_starts"], "by": ["day"], "period": ["2026-02-01", "2026-02-06"], "as_of": AS_OF})
    want = con.execute("""WITH s AS (SELECT product_id, seen_at, avg(price) AS price FROM price_tags WHERE price > 0 GROUP BY ALL),
                               k AS (SELECT *, lag(price) OVER (PARTITION BY product_id ORDER BY seen_at) AS prev,
                                            row_number() OVER (PARTITION BY product_id ORDER BY seen_at) AS n FROM s),
                               c AS (SELECT product_id, seen_at AS f, price FROM k WHERE n = 1 OR price <> prev),
                               iv AS (SELECT *, lead(f) OVER (PARTITION BY product_id ORDER BY f) AS t FROM c)
                          SELECT d, (SELECT sum(price) FROM iv WHERE f < d + 1 AND (t IS NULL OR t >= d + 1)),
                                 (SELECT count(*) FROM iv WHERE CAST(f AS DATE) = d)
                          FROM (SELECT CAST(x AS DATE) AS d FROM range(DATE '2026-02-01', DATE '2026-02-07', INTERVAL 1 DAY) t(x)) ORDER BY 1""").fetchall()
    assert [(g[0], pytest.approx(float(g[1])), g[2]) for g in got] == [(w[0], float(w[1]), w[2]) for w in want]
    assert con.execute("SELECT avg(price) FROM price_tags WHERE product_id = 2 AND seen_at = TIMESTAMP '2026-02-03 12:00:00'").fetchone()[0] == 40.25


# the tags known up to 1 March: 40 days before the latest one (10 April), said on the source and taken by its fact of changes
MARK, KNOWN = "max(seen_at) - INTERVAL 40 DAY", "DATE '2026-03-01'"


def _marked(tags: object = MARK, prices: object = None) -> dict:
    raw = _raw()
    raw["facts"]["price_tags"]["watermark"] = tags
    if prices is not None:
        raw["facts"]["prices"]["watermark"] = prices
    return raw


@pytest.mark.parametrize("raw", [_marked(), _marked(prices=True), _marked(tags=False, prices=MARK)], ids=["the source's", "true", "its own SQL"])
def test_the_last_day_of_the_tags_is_the_last_day_of_the_prices(con, backend, raw):
    """A price is known no later than the tags it is seen on: March is read at the end of its first day, the last day
    known, April is not there. Without the watermark each price held on to the end of April."""
    got = _rows(backend, raw, {"measures": ["priced_products", "avg_price", "price_starts"], "by": ["month"], "as_of": AS_OF})
    months = MONTHS.replace("DATE '2026-05-01')", f"{KNOWN} + 1)")
    want = con.execute(f"""SELECT m.m, count(c.product_id), avg(c.price), (SELECT count(*) FROM {CHANGES} x WHERE x.f >= m.m AND x.f < m.e)
                           FROM {months} m LEFT JOIN {CHANGES} c ON c.f < m.e AND (c.t IS NULL OR c.t >= m.e)
                           WHERE m.m <= {KNOWN} GROUP BY m.m, m.e ORDER BY 1""").fetchall()
    assert [str(w[0]) for w in want] == ["2025-12-01", "2026-01-01", "2026-02-01", "2026-03-01"] and len(got) == 4
    for g, w in zip(got, want):
        assert (g[0], g[1], g[3]) == (w[0], w[1], w[3]) and g[2] == pytest.approx(w[2], rel=1e-9)


def test_a_price_without_the_sources_last_day_holds_on(con, backend):
    """`watermark: false` on the fact of changes: each price holds until the next one up to as_of, whatever its source says."""
    q = {"measures": ["priced_products", "avg_price", "price_starts"], "by": ["month"], "as_of": AS_OF}
    assert _rows(backend, _marked(prices=False), q) == _rows(backend, None, q)


def test_true_reads_every_tag_not_only_those_with_a_price(con, backend):
    """`true` on a source without a watermark: the day of the latest tag, one without a price too (a page read that day
    showed none), not of the latest price or change."""
    last, changed = con.execute(f"SELECT max(CAST(seen_at AS DATE)), (SELECT max(CAST(f AS DATE)) FROM {CHANGES} x) FROM price_tags").fetchone()
    assert changed < last
    got = _rows(backend, _marked(tags=False, prices=True), {"measures": ["priced_products"], "by": ["day"], "as_of": AS_OF})
    assert max(r[0] for r in got) == last


def test_a_tag_after_as_of_changes_no_price(con):
    """The last day of the tags may come after as_of: as_of comes first, and a tag dated after it changes nothing."""
    q = {"measures": ["priced_products", "avg_price", "price_starts", "price_cuts"], "by": ["month", "product_name"], "as_of": "2026-02-20"}
    sql = Engine(build(_marked(tags=True))).compile(q).sql
    before = con.execute(sql).fetchall()
    con.execute("BEGIN")
    try:
        con.execute("INSERT INTO price_tags SELECT 900000 + product_id, product_id, TIMESTAMP '2026-02-21 00:00:00' + INTERVAL (product_id) HOUR, 7.5 FROM products")
        assert con.execute(sql).fetchall() == before and len(before) > 10
    finally:
        con.execute("ROLLBACK")


def test_a_watermark_of_changes_reads_the_sources_columns():
    with pytest.raises(ModelError, match="fact prices: watermark: true .* aggregate over price_tags"):
        build(_marked(prices=3))


# by hand: a tag without a product and a tag without a price above 0 come before the first price (4 January); the data of
# the fact starts with that price, so 1-3 January have no value (not 0 products priced)
FEW_TAGS = """CREATE TABLE price_tags (product_id INTEGER, seen_at TIMESTAMP, price DOUBLE);
INSERT INTO price_tags VALUES (NULL, TIMESTAMP '2026-01-01 10:00:00', 9), (1, TIMESTAMP '2026-01-02 10:00:00', 0),
    (1, TIMESTAMP '2026-01-04 12:00:00', 10), (1, TIMESTAMP '2026-01-05 09:00:00', 10), (2, TIMESTAMP '2026-01-05 10:00:00', 20),
    (1, TIMESTAMP '2026-01-06 08:00:00', 12)"""
FEW = {"facts": {"tags": {"table": "price_tags", "date": "seen_at"},
                 "prices": {"changes": {"of": "tags", "key": "product_id", "value": "price", "where": "price > 0", "pick": "max"}}},
       "measures": {"priced": {"fact": "prices", "agg": "count", "read": "closing"},
                    "mean_price": {"fact": "prices", "agg": "avg", "expr": "price", "read": "closing"}}}


def test_the_first_day_of_a_fact_of_changes_is_that_of_its_source_rows_which_carry_a_value():
    con = duckdb.connect()
    con.execute(FEW_TAGS)
    sql = Engine(build(FEW)).compile({"measures": ["priced", "mean_price"], "by": ["day"], "period": ["2026-01-01", "2026-01-06"],
                                      "as_of": "2026-01-06"}).sql
    got = {str(r[0]): r[1:] for r in con.execute(sql).fetchall() if r[1] is not None}
    assert got == {"2026-01-04": (1, 10.0), "2026-01-05": (2, 15.0), "2026-01-06": (2, 16.0)}
    assert sql.count("row_number() OVER (PARTITION BY price_tags.product_id") == 1     # derived once: the first day reads the source
