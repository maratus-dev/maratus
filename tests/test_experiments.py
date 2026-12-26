"""Experiments (docs/design/experiments.md): a request of an A/B test against references written by hand on the raw
tables. The shop's exposures (examples/shop/data.sql) are made to tell the right reading from a plausible wrong one:
customers ordered before their exposure (counted from the exposure, not from the first order); one in three is exposed
again later (the first exposure starts the life); one in twenty also sees the other variant later (in none once that row
is known, in its first variant before); six exposed visitors are no customers; the arms differ in size (per unit, not
totals); a whale in one arm (one threshold for a trim, not one per arm); free_shipping assigns 70/30 against a planned
50/50 (a sample ratio mismatch)."""
from __future__ import annotations

import copy
import math
import re

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, known, shop_engine

from maratus import Engine, build
from maratus.builder.noise_kinds import level_z
from maratus.errors import Conflict, QueryError
from maratus.experiments import chi2_sf
from maratus.model import ModelError

Z = level_z(0.95)
AS_OF = "2026-03-20"

# the units of new_checkout known by as_of: customers whose exposures name one variant, anchored at the first one
UNITS = """x AS (SELECT customer_id, min(variant) AS variant, CAST(min(exposed_at) AS DATE) AS anchor, min(exposed_at) AS moment FROM exposures
                 WHERE experiment_id = 'new_checkout' GROUP BY 1 HAVING count(DISTINCT variant) = 1),
           u AS (SELECT x.* FROM x JOIN customers USING (customer_id)),
           hidden AS (SELECT count(*) FILTER (WHERE variant = 'control') AS v0, count(*) FILTER (WHERE variant = 'treatment') AS v1,
                             (SELECT count(*) FROM (SELECT customer_id FROM exposures WHERE experiment_id = 'new_checkout'
                                                    GROUP BY 1 HAVING count(DISTINCT variant) > 1)) AS mixed,
                             count(*) FILTER (WHERE customer_id NOT IN (SELECT customer_id FROM customers)) AS unknown FROM x)"""


def _rows(engine: Engine, con, query: dict, reference: str, columns: list[str], tol: float = 1e-9) -> list[tuple]:
    """engine.run's columns named in `columns` == the reference's rows (numbers within `tol`)."""
    r = engine.run(query, con=con)
    at = [r.columns.index(c) for c in columns]
    got = [tuple(row[j] for j in at) for row in r.rows]
    want = known(con, query.get("as_of")).execute(reference).fetchall()
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                assert a == pytest.approx(b, rel=tol, abs=tol), (g, w)
            else:
                assert a == b, (g, w)
    return got


def test_per_unit_from_the_first_exposure_with_the_lift_and_its_interval(con):
    """revenue@D14 and buyers@D14 per variant: each unit's own 14 days from its first exposure (day 0 the exposure's day),
    the units that lived 14 days by as_of, a unit in two variants in none; per unit (over those units); the lift against
    control with the delta method's interval over the units (GrowthBook's (2): V_T / m_C^2 + m_T^2 V_C / m_C^4, V the
    variance of a variant's mean, sum (a - m)^2 / n^2). Every column of the statement: the units (a Poisson count's
    interval), the counts `run` reads for its notes (exact). The control's own lift is 0 up to the last bits of its
    interval (x / x of the same units), hence the tolerance."""
    engine = shop_engine("duckdb")
    c = engine.compile({"experiment": "new_checkout", "measures": ["revenue@D14", "buyers@D14"], "as_of": AS_OF})
    assert [n.code for n in c.notes] == ["EXPERIMENT", "EXPOSURE_DAY", "CUPED", "PEEKING", "NOISE"]
    got = [row[:28] for row in con.execute(c.sql).fetchall()]          # CUPED's columns after them: test_cuped_...
    want = known(con, AS_OF).execute(f"""
        WITH {UNITS},
             w AS (SELECT u.variant, u.customer_id, coalesce(sum(o.amount), 0) AS a, CASE WHEN count(o.order_id) > 0 THEN 1.0 ELSE 0.0 END AS b
                   FROM u LEFT JOIN orders o ON o.customer_id = u.customer_id AND o.order_date BETWEEN u.anchor AND u.anchor + 13
                   WHERE u.anchor <= DATE '{AS_OF}' - 13 GROUP BY 1, 2),
             m AS (SELECT variant, count(*) AS n, sum(a) / count(*) AS ma, sum(b) / count(*) AS mb FROM w GROUP BY 1),
             v AS (SELECT m.variant, m.ma, m.mb, sum((w.a - m.ma) * (w.a - m.ma)) / (m.n * m.n) AS va,
                          sum((w.b - m.mb) * (w.b - m.mb)) / (m.n * m.n) AS vb FROM w JOIN m USING (variant) GROUP BY 1, 2, 3, m.n),
             c AS (SELECT * FROM v WHERE variant = 'control'),
             n AS (SELECT variant, count(*) AS units FROM u GROUP BY 1),
             l AS (SELECT v.variant, v.ma / c.ma - 1 AS la, v.mb / c.mb - 1 AS lb,
                          CASE WHEN v.variant = 'control' THEN 0 ELSE sqrt(v.va / (c.ma * c.ma) + v.ma * v.ma * c.va / (c.ma * c.ma * c.ma * c.ma)) END AS sa,
                          CASE WHEN v.variant = 'control' THEN 0 ELSE sqrt(v.vb / (c.mb * c.mb) + v.mb * v.mb * c.vb / (c.mb * c.mb * c.mb * c.mb)) END AS sb
                   FROM v, c)
        SELECT v.variant, n.units, v.ma, v.mb, l.la, l.lb, h.v0, h.v1, h.mixed, h.unknown,
               greatest(n.units - {Z} * sqrt(n.units), 0), n.units + {Z} * sqrt(n.units),
               v.ma - {Z} * sqrt(v.va), v.ma + {Z} * sqrt(v.va), greatest(v.mb - {Z} * sqrt(v.vb), 0), v.mb + {Z} * sqrt(v.vb),
               l.la - {Z} * l.sa, l.la + {Z} * l.sa, l.lb - {Z} * l.sb, l.lb + {Z} * l.sb,
               h.v0, h.v0, h.v1, h.v1, h.mixed, h.mixed, h.unknown, h.unknown
        FROM v JOIN n USING (variant) JOIN l USING (variant), hidden h ORDER BY 1""").fetchall()
    assert len(got) == len(want) == 2
    for g, w in zip(got, want):
        assert len(g) == len(w)
        for a, b in zip(g, w):
            assert a == pytest.approx(b, rel=1e-9, abs=1e-6) if isinstance(b, (int, float)) else a == b, (g, w)


def test_the_answer_run_shows_and_its_notes(con):
    """run: the columns as named, the counts it reads left out, the sample ratio check passing (with its p-value from the
    assigned units, the visitors who are no customers among them), the units in two variants and those the entity table
    does not hold counted in notes."""
    engine = shop_engine("duckdb")
    r = engine.run({"experiment": "new_checkout", "measures": ["revenue@D14"], "as_of": AS_OF}, con=con)
    assert r.columns == ("new_checkout", "new_checkout.units", "revenue@D14", "revenue@D14__lift", "revenue@D14__low", "revenue@D14__high",
                         "revenue@D14__lift_low", "revenue@D14__lift_high", "revenue@D14__cuped", "revenue@D14__cuped_low", "revenue@D14__cuped_high",
                         "revenue@D14__cuped_lift", "revenue@D14__cuped_lift_low", "revenue@D14__cuped_lift_high")
    v0, v1, mixed, unknown = known(con, AS_OF).execute(f"WITH {UNITS} SELECT v0, v1, mixed, unknown FROM hidden").fetchone()
    assert mixed > 0 and unknown > 0             # six visitors exposed, those of them in one variant
    codes = [n.code for n in r.notes]
    assert codes[:5] == ["EXPERIMENT", "EXPOSURE_DAY", "CUPED", "PEEKING", "NOISE"] and {"SAMPLE_RATIO", "VARIANTS_MIXED", "UNITS_UNKNOWN"} <= set(codes)
    stat = (v0 - (v0 + v1) / 2) ** 2 / ((v0 + v1) / 2) * 2
    ratio = next(n for n in r.notes if n.code == "SAMPLE_RATIO")
    assert f"control {v0} (planned {(v0 + v1) / 2:.1f})" in ratio and f"p = {math.erfc(math.sqrt(stat / 2)):.2g}" in ratio
    assert f"{mixed} units were exposed to two variants" in next(n for n in r.notes if n.code == "VARIANTS_MIXED")
    assert f"{unknown} units exposed are not rows of the entity table" in next(n for n in r.notes if n.code == "UNITS_UNKNOWN")


def test_exposures_after_as_of_are_not_read(con):
    """As of 1 March a customer whose other variant comes on 5 March is in its first variant: the units and their
    first-exposure lives as the table stood that evening. The reference reads the exposures known by then."""
    engine = shop_engine("duckdb")
    day = "2026-03-01"
    early = _rows(engine, con, {"experiment": "new_checkout", "measures": ["orders"], "as_of": day},
                  f"""WITH {UNITS},
                           w AS (SELECT u.variant, u.customer_id, count(o.order_id) AS n FROM u
                                 LEFT JOIN orders o ON o.customer_id = u.customer_id AND o.order_date >= u.anchor GROUP BY 1, 2)
                      SELECT variant, count(*), sum(n) / count(*) FROM w GROUP BY 1 ORDER BY 1""", ["new_checkout", "new_checkout.units", "orders"])
    assert early
    mixed_early = known(con, day).execute(f"WITH {UNITS} SELECT mixed FROM hidden").fetchone()[0]
    mixed_late = known(con, AS_OF).execute(f"WITH {UNITS} SELECT mixed FROM hidden").fetchone()[0]
    assert mixed_early < mixed_late


def test_a_ratio_is_read_as_it_is_and_a_measure_without_a_window_from_the_exposure(con):
    """aov@D14 is revenue over orders of the units' 14 days (GrowthBook's ratio metric), not per unit; revenue without a
    life window counts every unit's orders from its exposure day up to as_of, none before it."""
    engine = shop_engine("duckdb")
    _rows(engine, con, {"experiment": "new_checkout", "measures": ["aov@D14", "revenue"], "as_of": AS_OF},
          f"""WITH {UNITS},
                   d AS (SELECT u.variant, sum(o.amount) / count(*) AS aov FROM u JOIN orders o ON o.customer_id = u.customer_id
                         AND o.order_date BETWEEN u.anchor AND u.anchor + 13 WHERE u.anchor <= DATE '{AS_OF}' - 13 GROUP BY 1),
                   a AS (SELECT u.variant, coalesce(sum(o.amount), 0) / count(DISTINCT u.customer_id) AS rev FROM u
                         LEFT JOIN orders o ON o.customer_id = u.customer_id AND o.order_date >= u.anchor GROUP BY 1),
                   c AS (SELECT d.aov AS caov, a.rev AS crev FROM d JOIN a USING (variant) WHERE variant = 'control')
              SELECT variant, aov, rev, aov / caov - 1, rev / crev - 1 FROM d JOIN a USING (variant), c ORDER BY 1""",
          ["new_checkout", "aov@D14", "revenue", "aov@D14__lift", "revenue__lift"])


def test_a_trim_ranks_the_units_of_every_variant_together(con):
    """revenue@D14@no_whales: the 99th percentile of the units' 14-day revenue over both variants (rounded as the
    engine scores), a unit above it left out of the revenue and of the units alike; one threshold per arm would keep
    another set of units."""
    engine = shop_engine("duckdb")
    ref = f"""WITH {UNITS},
                   w AS (SELECT u.variant, u.customer_id, round(coalesce(sum(o.amount), 0), 6) AS a FROM u
                         LEFT JOIN orders o ON o.customer_id = u.customer_id AND o.order_date BETWEEN u.anchor AND u.anchor + 13
                         WHERE u.anchor <= DATE '{AS_OF}' - 13 GROUP BY 1, 2),
                   q AS (SELECT quantile_cont(a, 0.99) AS q FROM w WHERE a > 0),
                   k AS (SELECT w.* FROM w, q WHERE w.a <= q.q),
                   m AS (SELECT variant, sum(a) / count(*) AS m FROM k GROUP BY 1)
              SELECT variant, m.m, m.m / (SELECT m FROM m WHERE variant = 'control') - 1 FROM m ORDER BY 1"""
    got = _rows(engine, con, {"experiment": "new_checkout", "measures": ["revenue@D14@no_whales"], "as_of": AS_OF}, ref,
                ["new_checkout", "revenue@D14@no_whales", "revenue@D14@no_whales__lift"])
    per_arm = known(con, AS_OF).execute(ref.replace("SELECT quantile_cont(a, 0.99) AS q FROM w WHERE a > 0",
                                                    "SELECT variant, quantile_cont(a, 0.99) AS q FROM w WHERE a > 0 GROUP BY 1")
                                           .replace("FROM w, q WHERE w.a <= q.q", "FROM w JOIN q USING (variant) WHERE w.a <= q.q")).fetchall()
    assert [g[1] for g in got] != pytest.approx([p[1] for p in per_arm])     # the data tells the pooled threshold from one per arm
    notes = engine.run({"experiment": "new_checkout", "measures": ["revenue@D14@no_whales"], "as_of": AS_OF}, con=con).notes
    assert "TRIM_POOLED" in [n.code for n in notes]


def test_a_sample_ratio_mismatch_says_the_comparison_must_not_be_read(con):
    """free_shipping plans 50/50 and assigns 70/30: Pearson's chi-square with one degree of freedom, p = erfc(sqrt(x/2)),
    far below 0.001; the numbers are still there."""
    engine = shop_engine("duckdb")
    r = engine.run({"experiment": "free_shipping", "measures": ["orders@D7"], "as_of": AS_OF}, con=con)
    off, on = known(con, AS_OF).execute("""SELECT count(*) FILTER (WHERE v = 'off'), count(*) FILTER (WHERE v = 'on') FROM
        (SELECT customer_id, min(variant) AS v FROM exposures WHERE experiment_id = 'free_shipping' GROUP BY 1 HAVING count(DISTINCT variant) = 1)""").fetchone()
    half = (off + on) / 2
    p = math.erfc(math.sqrt(((off - half) ** 2 / half + (on - half) ** 2 / half) / 2))
    assert p < 0.001
    srm = next(n for n in r.notes if n.code == "SAMPLE_RATIO_MISMATCH")
    assert f"off {off} (planned {half:.1f}), on {on}" in srm and f"p = {p:.2g}" in srm and "must not be read" in srm
    assert len(r.rows) == 2 and all(row[2] is not None for row in r.rows)


def test_other_keys_split_each_variant_against_its_own_control(con):
    """By country too: the lift of each country's treatment is against that country's control."""
    engine = shop_engine("duckdb")
    _rows(engine, con, {"experiment": "new_checkout", "measures": ["orders@D14"], "by": ["country"], "as_of": AS_OF},
          f"""WITH {UNITS},
                   w AS (SELECT u.variant, c.country, u.customer_id, count(o.order_id) AS n FROM u JOIN customers c USING (customer_id)
                         LEFT JOIN orders o ON o.customer_id = u.customer_id AND o.order_date BETWEEN u.anchor AND u.anchor + 13
                         WHERE u.anchor <= DATE '{AS_OF}' - 13 GROUP BY 1, 2, 3),
                   m AS (SELECT variant, country, sum(n) / count(*) AS m FROM w GROUP BY 1, 2)
              SELECT m.variant, m.country, m.m, m.m / c.m - 1 FROM m JOIN m c ON c.country IS NOT DISTINCT FROM m.country AND c.variant = 'control'
              ORDER BY 1, 2 NULLS LAST""", ["new_checkout", "country", "orders@D14", "orders@D14__lift"])


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "clickhouse", "trino", "oracle", "mssql", "pg_duckdb"])
def test_the_statement_compiles_for_every_database(dialect):
    """One statement on each database: the units' derived table and the entity's rows with their variant are standard SQL."""
    engine = Engine.from_file(MODEL, dialect=dialect)
    engine.sql({"experiment": "new_checkout", "measures": ["revenue@D14@no_whales", "aov", "buyers@D7", "checkouts@D7"], "by": ["country"], "as_of": AS_OF})
    engine.sql({"experiment": "free_shipping", "measures": ["revenue@D14", "aov@D14"], "by": ["country"], "as_of": AS_OF})     # always valid
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["loaded_at"] = "loaded_at"
    raw["experiments"]["new_checkout"]["loaded_at"] = "loaded_at"
    known_engine = Engine(build(raw), dialect=dialect)
    sql = known_engine.sql({"experiment": "new_checkout", "measures": ["orders@D7"], "known_as_of": MOMENT})
    assert "2026-03-05 12:00:00" in sql


@pytest.mark.parametrize(("query", "says"), [
    ({"measures": ["spend"]}, "spend has no entity"),
    ({"measures": ["campaigns_used"]}, "do not add up over units"),
    ({"measures": ["revenue@shift(-1, month)"]}, "reads other days"),
    ({"measures": ["revenue@total(country)"]}, "@total, @by and @ignore"),
    ({"measures": ["revenue@share(country)"]}, "a share of a dimension"),
    ({"measures": ["revenue@paid@no_whales"]}, "a filter the units have no link to"),
    ({"measures": ["revenue@life(7, 13)@no_whales"]}, "without the exposure day"),
    ({"measures": ["revenue"], "period": "last 3 months"}, "period: not in a request of an experiment"),
    ({"measures": ["revenue@same_entities(all)"]}, "like-for-like is not built for an experiment"),
    ({"measures": ["revenue@same_entities(-1, month)"]}, "like-for-like is not built for an experiment"),
    ({"measures": ["revenue"], "totals": True}, "totals: not in a request"),
    ({"measures": ["revenue"], "intervals": False}, "read with its interval"),
    ({"measures": ["revenue"], "filters": {"new_checkout": ["control"]}}, "every variant is a row"),
    ({"measures": ["revenue"], "formulas": {"odd": "revenue - aov"}, "by": []}, None),
])
def test_what_an_experiment_refuses(query, says):
    engine = shop_engine("duckdb")
    body = {"experiment": "new_checkout", "as_of": AS_OF, **query}
    if says is None:                              # a formula of mixed degree, asked
        body["measures"] = ["odd"]
        says = "mixes measures that add up over units with ratios"
    with pytest.raises((Conflict, QueryError), match=None) as e:
        engine.sql(body)
    assert says in str(e.value)


def test_an_unknown_experiment_and_other_ways_of_asking():
    engine = shop_engine("duckdb")
    with pytest.raises(QueryError, match="unknown experiment 'nope'"):
        engine.sql({"experiment": "nope", "measures": ["revenue"]})
    with pytest.raises(Conflict, match="answered by run, sql and compile"):
        engine.change_by({"experiment": "new_checkout", "measures": ["revenue"]}, "country")


def test_the_planned_end_caps_as_of(con):
    """With `ends`, a request as of a later day is read up to the end (EXPERIMENT_ENDED), the same numbers as asked as
    of the end."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["experiments"]["new_checkout"]["ends"] = "2026-03-10"
    engine = Engine(build(raw), con=con)
    later = engine.run({"experiment": "new_checkout", "measures": ["orders@D7"], "as_of": AS_OF})
    at_end = engine.run({"experiment": "new_checkout", "measures": ["orders@D7"], "as_of": "2026-03-10"})
    assert later.rows == at_end.rows and "EXPERIMENT_ENDED" in [n.code for n in later.notes]


MOMENT = "2026-03-05T12:00"
MOMENT_SQL = "TIMESTAMP '2026-03-05 12:00:00'"
LOADED = """
ALTER TABLE orders ADD COLUMN loaded_at TIMESTAMP;
UPDATE orders SET loaded_at = CAST(order_date AS TIMESTAMP) + INTERVAL 30 HOUR;
UPDATE orders SET loaded_at = TIMESTAMP '2026-04-10 08:00:00' WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-20' AND order_id % 3 = 0;
ALTER TABLE exposures ADD COLUMN loaded_at TIMESTAMP;
UPDATE exposures SET loaded_at = CAST(exposed_at AS TIMESTAMP) + INTERVAL 2 HOUR;
UPDATE exposures SET loaded_at = TIMESTAMP '2026-04-15 08:00:00' WHERE customer_id % 5 = 0;
"""


def test_known_as_of_reads_exposures_and_facts_loaded_by_then():
    """`known_as_of` in an experiment: the exposures and the facts as loaded by the moment, as of its day (the moment's
    day less as_of_lag): late exposures leave the units and the late orders leave their arms' values; without it the
    same tables read whole differ."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(LOADED)
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["loaded_at"] = "loaded_at"
    raw["experiments"]["new_checkout"]["loaded_at"] = "loaded_at"
    engine = Engine(build(raw), con=c)
    query = {"experiment": "new_checkout", "measures": ["orders@D7"], "known_as_of": MOMENT}
    ref = f"""WITH x AS (SELECT customer_id, min(variant) AS variant, CAST(min(exposed_at) AS DATE) AS anchor, min(exposed_at) AS moment
                     FROM exposures WHERE experiment_id = 'new_checkout' AND CAST(exposed_at AS DATE) <= DATE '2026-03-04'
                        AND (loaded_at IS NULL OR loaded_at <= {MOMENT_SQL})
                     GROUP BY 1 HAVING count(DISTINCT variant) = 1),
                     u AS (SELECT x.* FROM x JOIN customers USING (customer_id)),
                     w AS (SELECT u.variant, u.customer_id, count(o.order_id) AS n
                           FROM u LEFT JOIN orders o ON o.customer_id = u.customer_id AND o.order_date BETWEEN u.anchor AND u.anchor + 6
                              AND (o.loaded_at IS NULL OR o.loaded_at <= {MOMENT_SQL})
                           WHERE u.anchor <= DATE '2026-03-04' - 6 GROUP BY 1, 2),
                     m AS (SELECT variant, sum(n) / count(*) AS mean FROM w GROUP BY 1),
                     n AS (SELECT variant, count(*) AS units FROM u GROUP BY 1)
                SELECT m.variant, n.units, m.mean FROM m JOIN n USING (variant) ORDER BY 1"""
    _rows(engine, c, query, ref, ["new_checkout", "new_checkout.units", "orders@D7"])
    r = engine.run(query, con=c)
    assert r.dates is not None and r.dates["as_of"].isoformat() == "2026-03-04"
    note = r.notes[0]
    assert note.code == "KNOWN_AS_OF" and "of orders" in str(note) and "the exposures of new_checkout loaded by then" in str(note)
    plain = engine.run({"experiment": "new_checkout", "measures": ["orders@D7"], "as_of": "2026-03-04"}, con=c)
    known_units = sum(int(row[1]) for row in r.rows)
    plain_units = sum(int(row[1]) for row in plain.rows)
    assert plain_units > known_units


def test_known_as_of_without_loaded_at_on_the_experiment_reads_exposures_whole():
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(LOADED)
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["loaded_at"] = "loaded_at"
    engine = Engine(build(raw), con=c)
    r = engine.run({"experiment": "new_checkout", "measures": ["orders@D7"], "known_as_of": MOMENT}, con=c)
    note = r.notes[0]
    assert note.code == "KNOWN_AS_OF" and "of orders" in str(note)
    assert "the exposures of new_checkout read whole" in str(note)


@pytest.mark.parametrize(("change", "says"), [
    (lambda x: x.update(split={"control": 0.5, "treatment": 0.6}), "add up to 1.1"),
    (lambda x: x.update(control="nobody"), "is not a variant of split"),
    (lambda x: x.update(split={"control": 1.0}), "a number above 0 and below 1"),
    (lambda x: x.pop("exposed"), "needs exposed"),
    (lambda x: x.update(colour="red"), "unknown key 'colour'"),
    (lambda x: x.update(cuped=0), "cuped is the number of days before the exposure"),
    (lambda x: x.update(cuped="14 days"), "cuped is the number of days before the exposure"),
    (lambda x: x.update(sequential=True), "sequential is the number of units"),
    (lambda x: x.update(loaded_at=5), "loaded_at is a column"),
])
def test_a_model_s_experiment_is_checked_when_loaded(change, says):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    change(raw["experiments"]["new_checkout"])
    with pytest.raises(ModelError, match=None) as e:
        build(raw)
    assert says in str(e.value)


def test_an_experiment_named_as_a_dimension_is_refused():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["experiments"]["country"] = copy.deepcopy(raw["experiments"]["new_checkout"])
    with pytest.raises(ModelError, match="experiment country: the name is a dimension"):
        build(raw)


@pytest.mark.parametrize(("x", "k"), [(3.0, 1), (7.5, 2), (2.2, 4), (30.0, 5), (0.5, 3)])
def test_the_chi_square_tail(x, k):
    """Closed forms for one, two and four degrees of freedom; three and five by the recurrence Q(a + 1) = Q(a) + z^a e^-z / Gamma(a + 1)."""
    z = x / 2
    exact = {1: math.erfc(math.sqrt(z)), 2: math.exp(-z), 4: (1 + z) * math.exp(-z)}
    if k in exact:
        assert chi2_sf(x, k) == pytest.approx(exact[k], rel=1e-10)
    else:
        a = k / 2 - 1
        assert chi2_sf(x, k) == pytest.approx(chi2_sf(x, k - 2) + z ** a * math.exp(-z) / math.gamma(a + 1), rel=1e-10)


def test_an_assistant_sees_the_experiments_and_asks_one(con):
    """The catalog, the markdown for a system prompt and the request schema name the experiments; the MCP server's query
    answers one (its row cap would add `limit`, which an experiment refuses: a cut row would hide an arm)."""
    import asyncio
    import json

    import jsonschema
    mcp = pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.catalog import catalog, markdown, request_schema
    from maratus.mcp_server import server
    engine = Engine.from_file(MODEL, con=con)
    assert {x["name"]: x["variants"] for x in catalog(engine.model)["experiments"]} == {"new_checkout": ["control", "treatment"],
                                                                                         "free_shipping": ["off", "on"]}
    assert "- `free_shipping`" in markdown(engine.model)
    query = {"experiment": "new_checkout", "measures": ["revenue@D14"], "as_of": AS_OF}
    schema = jsonschema.Draft202012Validator(request_schema(engine.model))
    assert not list(schema.iter_errors(query)) and list(schema.iter_errors({**query, "experiment": "nope"}))

    async def run():
        async with Client(server(engine, max_rows=3)) as c:
            return await c.call_tool("query", {"request": query})
    assert mcp is not None
    got = asyncio.run(run())
    data = got.structured_content or json.loads("".join(getattr(x, "text", "") for x in got.content))
    assert not got.is_error and [r[0] for r in data["rows"]] == ["control", "treatment"]
    assert "revenue@D14__lift" in [c if isinstance(c, str) else c["name"] for c in data["columns"]]


# each unit of new_checkout that lived 14 days by AS_OF: its checkouts in its 14 days from the exposure (y), in the 14
# days before it (x), and whether its entity was there before it (i: its first order before the exposure day)
CUPED_UNITS = f"""WITH {UNITS}
    SELECT u.variant, coalesce(sum(k.amount) FILTER (WHERE k.checked_out_at >= u.moment AND CAST(k.checked_out_at AS DATE) <= u.anchor + 13), 0) AS y,
           coalesce(sum(k.amount) FILTER (WHERE CAST(k.checked_out_at AS DATE) BETWEEN u.anchor - 14 AND u.anchor - 1), 0) AS x,
           CASE WHEN c.first_order_date < u.anchor THEN 1 ELSE 0 END AS i
    FROM u JOIN customers c USING (customer_id) LEFT JOIN checkouts k ON k.customer_id = u.customer_id
    WHERE u.anchor <= DATE '{AS_OF}' - 13 GROUP BY u.variant, u.customer_id, u.anchor, u.moment, c.first_order_date"""


def _cuped(rows: list[tuple], indicator: bool = True) -> dict[str, tuple[float, float]]:
    """By hand: per variant the adjusted mean and the variance of it. theta by least squares of y on (x, i), each
    variant's units centered on its own means (one theta for all); adjusted = ybar - theta . (zbar_v - zbar of all units);
    the variance of y - theta . z over the variant's units / n (sum of squares / n^2)."""
    arms: dict[str, list[tuple[float, float, float]]] = {}
    for v, y, x, i in rows:
        arms.setdefault(v, []).append((float(y), float(x), float(i) if indicator else 0.0))
    sxx = sii = sxi = sxy = siy = 0.0
    for us in arms.values():
        my, mx, mi = (sum(u[j] for u in us) / len(us) for j in range(3))
        for y, x, i in us:
            sxx += (x - mx) ** 2
            sii += (i - mi) ** 2
            sxi += (x - mx) * (i - mi)
            sxy += (x - mx) * (y - my)
            siy += (i - mi) * (y - my)
    det = sxx * sii - sxi * sxi
    if sxx > 1e-9 and sii > 1e-9 and det > 1e-9 * sxx * sii:
        tx, ti = (sii * sxy - sxi * siy) / det, (sxx * siy - sxi * sxy) / det
    elif sxx > 1e-9:                     # the indicator does not vary (or goes with x): x alone
        tx, ti = sxy / sxx, 0.0
    else:
        tx, ti = 0.0, (siy / sii if sii > 1e-9 else 0.0)
    every = [u for us in arms.values() for u in us]
    ax, ai = sum(u[1] for u in every) / len(every), sum(u[2] for u in every) / len(every)
    out = {}
    for v, us in arms.items():
        my, mx, mi = (sum(u[j] for u in us) / len(us) for j in range(3))
        r = [y - tx * x - ti * i for y, x, i in us]
        mr = sum(r) / len(r)
        out[v] = (my - tx * (mx - ax) - ti * (mi - ai), sum((a - mr) ** 2 for a in r) / len(r) ** 2)
    return out


def test_cuped_adjusts_each_variant_by_its_units_values_before_the_exposure(con):
    """checkout_value@D14 adjusted by each unit's checkouts in the 14 days before its exposure and by whether its entity
    was there before it (Deng et al. 2013, 4.2: a unit with no first order before its exposure has no value before it of
    its own), theta pooled over the variants. The data: every customer checks out at a rate of their own, so the 14 days
    before go with the 14 after; the control's units happened to check out more before (a chance imbalance the plain
    lift carries and the adjusted one removes). Against the reference by hand: the adjusted values, their intervals
    (narrower than the plain ones), the lift and its interval; a reading without the indicator (the missing value as 0,
    one covariate) differs."""
    engine = shop_engine("duckdb")
    r = engine.run({"experiment": "new_checkout", "measures": ["checkout_value@D14"], "as_of": AS_OF}, con=con)
    rows = known(con, AS_OF).execute(CUPED_UNITS).fetchall()
    seen = [i for *_, i in rows]
    assert 0 < sum(seen) < len(seen)                              # some units have no entity before their exposure
    by_hand, plain = _cuped(rows), _cuped(rows, indicator=False)
    a, va = by_hand["control"]
    got = {row[0]: dict(zip(r.columns, row)) for row in r.rows}
    for v, (adj, var) in by_hand.items():
        g = got[v]
        assert g["checkout_value@D14__cuped"] == pytest.approx(adj, rel=1e-9)
        assert g["checkout_value@D14__cuped_low"] == pytest.approx(adj - Z * math.sqrt(var), rel=1e-9)
        assert g["checkout_value@D14__cuped_high"] == pytest.approx(adj + Z * math.sqrt(var), rel=1e-9)
        assert abs(adj - plain[v][0]) > 0.01
        assert g["checkout_value@D14__cuped_high"] - g["checkout_value@D14__cuped_low"] < 0.9 * (g["checkout_value@D14__high"] - g["checkout_value@D14__low"])
        lift = adj / a - 1
        sd = 0.0 if v == "control" else math.sqrt(var / a ** 2 + adj ** 2 * va / a ** 4)
        assert g["checkout_value@D14__cuped_lift"] == pytest.approx(lift, abs=1e-12)
        assert g["checkout_value@D14__cuped_lift_low"] == pytest.approx(lift - Z * sd, abs=1e-9)
        assert g["checkout_value@D14__cuped_lift_high"] == pytest.approx(lift + Z * sd, abs=1e-9)
    assert got["treatment"]["checkout_value@D14__cuped_lift"] > got["treatment"]["checkout_value@D14__lift"] + 0.1
    assert "14 days before its exposure" in next(n for n in r.notes if n.code == "CUPED")


def test_cuped_by_another_key_and_the_measures_it_leaves_as_they_are(con):
    """By country: each country's variants adjusted with that country's theta, their lifts against that country's control
    (0 in the control's rows). A ratio and a trimmed measure are not adjusted: no columns, the note says why; a request of
    none of them says no measure is."""
    engine = shop_engine("duckdb")
    r = engine.run({"experiment": "new_checkout", "measures": ["checkout_value@D14", "aov@D14", "revenue@D14@no_whales"], "by": ["country"],
                    "as_of": AS_OF}, con=con)
    assert next(c for c in r.columns if "cuped" in c) == "checkout_value@D14__cuped" and not any(c.startswith(("aov", "revenue")) and "cuped" in c for c in r.columns)
    note = next(n for n in r.notes if n.code == "CUPED")
    assert "aov@D14 (a ratio" in note and "revenue@D14@no_whales (a trim or a cap" in note
    rows = known(con, AS_OF).execute(CUPED_UNITS.replace("SELECT u.variant,", "SELECT u.variant || '/' || coalesce(c.country, ''),")
                                     .replace("GROUP BY u.variant,", "GROUP BY u.variant, c.country,")).fetchall()
    for country in {v.split("/")[1] for v, *_ in rows}:
        mine = [(v.split("/")[0], *rest) for v, *rest in rows if v.split("/")[1] == country]
        if len({v for v, *_ in mine}) < 2:
            continue
        want = _cuped(mine)
        for row in r.rows:
            g = dict(zip(r.columns, row))
            if (g["country"] or "") == country:
                assert g["checkout_value@D14__cuped"] == pytest.approx(want[g["new_checkout"]][0], rel=1e-9)
                if g["new_checkout"] == "control":
                    assert g["checkout_value@D14__cuped_lift"] == 0
    none = engine.run({"experiment": "new_checkout", "measures": ["aov@D14"], "as_of": AS_OF}, con=con)
    assert not any("cuped" in c for c in none.columns)
    assert "no measure of the request is adjusted by CUPED" in next(n for n in none.notes if n.code == "CUPED")
    # a filter value in no row: run's probe of the values is the same statement with CUPED's columns
    probed = engine.run({"experiment": "new_checkout", "measures": ["checkout_value@D14"], "filters": {"country": ["DE", "Atlantis"]}, "as_of": AS_OF},
                        con=con)
    assert "FILTER_MATCHED_NOTHING" in [n.code for n in probed.notes] and len(probed.rows) == 2
    assert all(dict(zip(probed.columns, row))["checkout_value@D14__cuped"] is not None for row in probed.rows)


def test_cuped_takes_out_the_share_of_the_variance_the_past_explains(con):
    """Two identities by hand. The variance: over both variants, sum of n_v^2 V_v (V_v the variance of variant v's
    adjusted mean, read off its interval) is the within-variant sum of squares of y - theta . z, which for the least
    squares theta is S_yy (1 - R^2), R^2 the share of the within-variant variance of y that (x, seen) explain; so the
    ratio to the plain variances is 1 - R^2 (with x alone, 1 - rho^2). Here R^2 is about 0.30, rho about 0.55 within the
    variants (0.60 in control, 0.52 in treatment, where the adjusted variance falls by 37 % and 26 %): the intervals are
    some 16 % narrower, not more. The lift: the adjusted difference treatment - control is the plain one minus
    theta . (zbar_treatment - zbar_control), here + 0.54 * 27 (the control's units checked out more before)."""
    engine = shop_engine("duckdb")
    r = engine.run({"experiment": "new_checkout", "measures": ["checkout_value@D14"], "as_of": AS_OF}, con=con)
    arms: dict[str, list[tuple[float, float, float]]] = {}
    for v, y, x, i in known(con, AS_OF).execute(CUPED_UNITS).fetchall():
        arms.setdefault(v, []).append((float(y), float(x), float(i)))
    s = dict.fromkeys(("yy", "xx", "ii", "xy", "iy", "xi"), 0.0)
    means = {}
    for v, us in arms.items():
        means[v] = [sum(u[j] for u in us) / len(us) for j in range(3)]
        for u in us:
            d = {"y": u[0] - means[v][0], "x": u[1] - means[v][1], "i": u[2] - means[v][2]}
            for k in s:
                s[k] += d[k[0]] * d[k[1]]
    det = s["xx"] * s["ii"] - s["xi"] ** 2
    tx, ti = (s["ii"] * s["xy"] - s["xi"] * s["iy"]) / det, (s["xx"] * s["iy"] - s["xi"] * s["xy"]) / det
    r2 = (tx * s["xy"] + ti * s["iy"]) / s["yy"]
    assert 0.2 < r2 < 0.4
    got = {row[0]: dict(zip(r.columns, row)) for row in r.rows}
    def var(g: dict, col: str) -> float:
        return ((g[f"{col}_high" if "cuped" in col else f"{col}__high"] - g[f"{col}_low" if "cuped" in col else f"{col}__low"]) / (2 * Z)) ** 2
    adjusted = sum(len(arms[v]) ** 2 * var(g, "checkout_value@D14__cuped") for v, g in got.items())
    plain = sum(len(arms[v]) ** 2 * var(g, "checkout_value@D14") for v, g in got.items())
    assert adjusted / plain == pytest.approx(1 - r2, rel=1e-9)
    t, c = got["treatment"], got["control"]
    shift = tx * (means["treatment"][1] - means["control"][1]) + ti * (means["treatment"][2] - means["control"][2])
    assert (t["checkout_value@D14__cuped"] - c["checkout_value@D14__cuped"]) == pytest.approx(
        t["checkout_value@D14"] - c["checkout_value@D14"] - shift, rel=1e-9)
    assert shift < -10                     # the control's units checked out more before their exposure


def test_a_fact_with_moments_is_read_from_the_exposure_s_moment(con):
    """checkouts say their moment (`time`): on a unit's exposure day only those at or after the exposure count (the ones
    before it are not the variant's doing; GrowthBook and Eppo cut by the timestamp). Some units checked out on their
    exposure day before it, so reading the day whole gives more. orders have dates only: counted by day, with a note."""
    engine = shop_engine("duckdb")
    got = _rows(engine, con, {"experiment": "new_checkout", "measures": ["checkouts@DAY0"], "as_of": AS_OF},
                f"""WITH {UNITS},
                         w AS (SELECT u.variant, u.customer_id, count(k.checkout_id) AS n FROM u LEFT JOIN checkouts k
                               ON k.customer_id = u.customer_id AND k.checked_out_at >= u.moment AND CAST(k.checked_out_at AS DATE) = u.anchor
                               GROUP BY 1, 2)
                    SELECT variant, sum(n) / count(*) FROM w GROUP BY 1 ORDER BY 1""", ["new_checkout", "checkouts@DAY0"])
    early = known(con, AS_OF).execute(f"""WITH {UNITS} SELECT count(*) FROM u JOIN checkouts k ON k.customer_id = u.customer_id
                                          AND CAST(k.checked_out_at AS DATE) = u.anchor AND k.checked_out_at < u.moment""").fetchone()[0]
    assert early > 0 and got
    r = engine.run({"experiment": "new_checkout", "measures": ["orders@D7", "checkouts@D7"], "as_of": AS_OF}, con=con)
    note = next(n for n in r.notes if n.code == "EXPOSURE_DAY")
    assert "orders has dates, not moments" in note and "checkouts" not in note



# units, the day of March in the books, the time at the till: the unit of `new` was exposed on 10 March at 12:00
BOOKED = [(1, 10, "10 13:00"), (2, 10, "10 09:00"),       # after the exposure; before it on its day
          (4, 10, "09 20:00"), (8, 12, "09 20:00"),       # of the evening before, booked on the exposure day and two days after it
          (16, 11, "10 09:00"), (32, 11, "11 08:00"),     # before the exposure, booked the day after it; of the day after
          (64, 9, "10 09:00"), (128, 9, "09 08:00"),      # dated the day before the exposure: no day of the life after it
          (256, 10, None)]                                # nobody knows when: counted by its date, as a fact with dates only


def test_a_row_timed_before_the_exposure_is_not_the_variants_whatever_day_it_is_booked_on():
    """A row's day is its date, and nothing before the exposure's moment is its effect. By hand: from the exposure on 1 + 32 + 256 = 289, on its day
    1 + 256 = 257, the six days before it 64 + 128 = 192. By the day of the time alone: 301, 261 and 128. The statement of every database asks the date."""
    c = duckdb.connect()
    c.execute("CREATE TABLE xm_people AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01')) p(id, joined)")
    c.execute("""CREATE TABLE xm_seen AS SELECT * FROM (VALUES (1, 'new', TIMESTAMP '2026-03-10 12:00'), (2, 'old', TIMESTAMP '2026-03-10 12:00'))
                 x(person, variant, seen_at)""")
    c.execute("CREATE TABLE xm_sales AS SELECT * FROM (VALUES " + ", ".join(
        f"({u}, 1, DATE '2026-03-{day:02}', CAST({repr(f'2026-03-{t}') if t else 'NULL'} AS TIMESTAMP))" for u, day, t in BOOKED) + ") s(units, person, booked, sold_at)")
    model = build({"name": "tills", "tables": {"xm_people": {"key": "id"}}, "entity": {"table": "xm_people", "key": "id", "anchor": "joined"},
                   "facts": {"sales": {"table": "xm_sales", "date": "booked", "time": "sold_at", "entity": "person"}},
                   "measures": {"units": {"fact": "sales", "agg": "sum", "expr": "units"}},
                   "experiments": {"till": {"table": "xm_seen", "entity": "person", "variant": "variant", "exposed": "seen_at", "control": "old", "split": {"old": 0.5, "new": 0.5}}}})
    for measure, want in (("units", 289), ("units@DAY0", 257), ("units@life(-6, -1)", 192)):
        q = {"experiment": "till", "measures": [measure], "as_of": "2026-03-31"}
        r = Engine(model).run(q, con=c)
        at = r.columns.index(measure)
        assert {row[0]: row[at] for row in r.rows} == {"new": want, "old": 0}, measure
        for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
            assert re.search(r'__f"?\.\W?booked', Engine(model, dialect=dialect).sql(q)), dialect


def test_read_before_its_end_an_interval_is_for_one_reading(con):
    """new_checkout has no planned end: its intervals hold for one reading, the note says so and why; at the planned end
    of a copy with `ends` the note says the reading is the one they hold for."""
    engine = shop_engine("duckdb")
    note = next(n for n in engine.run({"experiment": "new_checkout", "measures": ["orders@D7"], "as_of": AS_OF}, con=con).notes if n.code == "PEEKING")
    assert "without a planned end" in note and "sequential" in note
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["experiments"]["new_checkout"]["ends"] = "2026-03-20"
    ended = Engine(build(raw)).run({"experiment": "new_checkout", "measures": ["orders@D7"], "as_of": "2026-04-30"}, con=con)
    assert "read at its planned end 2026-03-20" in next(n for n in ended.notes if n.code == "PEEKING")
    early = Engine(build(raw)).run({"experiment": "new_checkout", "measures": ["orders@D7"], "as_of": "2026-03-10"}, con=con)
    assert "read on 2026-03-10, before its planned end 2026-03-20" in next(n for n in early.notes if n.code == "PEEKING")


def test_a_sequential_experiment_s_lifts_have_always_valid_intervals(con):
    """free_shipping is read every day (`sequential: 2000`): each lift's interval is the mSPRT's (Johari et al. 2017) with
    the normal mixture tightest at 2000 units, lift +- se sqrt((1 + r) / r (log(1 + r) - 2 log alpha)), r = n rho^2,
    n the units the two rows compare. By hand from the units' rows: the fixed interval's standard error (the delta method
    of two means), then the always-valid one, wider. The values' intervals stay. The bootstrap is refused."""
    from maratus.experiments_sql import Mixture
    engine = shop_engine("duckdb")
    r = engine.run({"experiment": "free_shipping", "measures": ["revenue@D14"], "as_of": AS_OF}, con=con)
    codes = [n.code for n in r.notes]
    assert "SEQUENTIAL" in codes and "PEEKING" not in codes
    rows = known(con, AS_OF).execute(f"""
        WITH u AS (SELECT x.customer_id, min(x.variant) AS variant, CAST(min(x.exposed_at) AS DATE) AS anchor FROM exposures x
                   JOIN customers USING (customer_id) WHERE x.experiment_id = 'free_shipping' GROUP BY 1 HAVING count(DISTINCT x.variant) = 1)
        SELECT u.variant, coalesce(sum(o.amount), 0) FROM u LEFT JOIN orders o ON o.customer_id = u.customer_id
               AND o.order_date BETWEEN u.anchor AND u.anchor + 13
        WHERE u.anchor <= DATE '{AS_OF}' - 13 GROUP BY u.variant, u.customer_id""").fetchall()
    arms: dict[str, list[float]] = {}
    for v, a in rows:
        arms.setdefault(v, []).append(float(a))
    m = {v: sum(a) / len(a) for v, a in arms.items()}
    var = {v: sum((x - m[v]) ** 2 for x in a) / len(a) ** 2 for v, a in arms.items()}
    lift = m["on"] / m["off"] - 1
    se = math.sqrt(var["on"] / m["off"] ** 2 + m["on"] ** 2 * var["off"] / m["off"] ** 4)
    half = Mixture(2000, 0.95).half(se, len(arms["on"]) + len(arms["off"]))
    assert half > 1.5 * Z * se                                    # wider than the interval for one reading
    g = {row[0]: dict(zip(r.columns, row)) for row in r.rows}
    assert g["on"]["revenue@D14__lift"] == pytest.approx(lift, rel=1e-9)
    assert g["on"]["revenue@D14__lift_low"] == pytest.approx(lift - half, rel=1e-9)
    assert g["on"]["revenue@D14__lift_high"] == pytest.approx(lift + half, rel=1e-9)
    assert g["on"]["revenue@D14__high"] == pytest.approx(m["on"] + Z * math.sqrt(var["on"]), rel=1e-9)
    with pytest.raises(Conflict, match="always-valid intervals"):
        engine.compile({"experiment": "free_shipping", "measures": ["revenue@D14"], "intervals": {"bootstrap": 50}})


def test_peeking_at_a_fixed_interval_errs_and_at_an_always_valid_one_does_not():
    """The point of SEQUENTIAL, by a small simulation (seeded): 400 A/A tests of normal units, 50 per variant added at
    each of 40 looks, stopped at the first look whose interval for the difference leaves 0. The fixed 95 % interval
    calls a difference in far more than 5 % of them; the always-valid one (tightest at 2000 units) in at most 5 %."""
    import random

    from maratus.experiments_sql import Mixture
    mix = Mixture(2000, 0.95)
    rnd = random.Random(20261221)
    fixed = valid = 0
    for _ in range(400):
        sa = sb = qa = qb = 0.0
        n = 0
        hit_fixed = hit_valid = False
        for _look in range(40):
            for _ in range(50):
                a, b = rnd.gauss(0, 1), rnd.gauss(0, 1)
                sa, sb, qa, qb = sa + a, sb + b, qa + a * a, qb + b * b
            n += 50
            diff = sb / n - sa / n
            se = math.sqrt((qa / n - (sa / n) ** 2) / n + (qb / n - (sb / n) ** 2) / n)
            hit_fixed = hit_fixed or abs(diff) > Z * se
            hit_valid = hit_valid or abs(diff) > mix.half(se, 2 * n)
        fixed += hit_fixed
        valid += hit_valid
    assert fixed / 400 > 0.15 and valid / 400 <= 0.05, (fixed, valid)



def test_the_cut_at_the_moment_keeps_no_state_between_calls():
    """The cut of a fact at the exposure's moment reads the fact's own table inside it with a guard (a context
    variable): reset when the read fails, so a later call, or another engine, cuts the table again."""
    from maratus import derived
    engine = shop_engine("duckdb")
    query = {"experiment": "new_checkout", "measures": ["checkouts@D7"], "as_of": AS_OF}
    first = engine.sql(query)
    trial = engine.model.trials["new_checkout"]
    def failing(table: str) -> str:            # the fact's own table fails to read, inside the guard
        if table == "checkouts":
            assert derived._AS_IS.get() == frozenset({"checkouts"})
            raise RuntimeError(table)
        return table
    with pytest.raises(RuntimeError):
        derived.trial_relation(trial, engine.model.experiments["new_checkout"], "checkouts", failing, engine.dialect)
    assert derived._AS_IS.get() == frozenset()
    assert engine.sql(query) == first == shop_engine("duckdb").sql(query)
    assert "__u.exposed" in first


def test_a_formula_of_the_request_is_a_measure_of_the_experiment(con):
    """It was refused as a name of the model: the request built for the experiment holds the formulas, and the model it is
    compiled on held them already. Read as the model's ratio of the same parts."""
    engine = shop_engine("duckdb")
    body = {"experiment": "new_checkout", "as_of": AS_OF}
    got = engine.run({**body, "measures": ["per_order"], "formulas": {"per_order": "revenue / orders"}}, con=con)
    want = engine.run({**body, "measures": ["aov"]}, con=con)
    assert [r[1:] for r in got.rows] == [pytest.approx(r[1:], abs=1e-6) for r in want.rows] and got.rows


def test_a_formula_nothing_names_is_said_of_the_request_as_written():
    """The request built for the experiment holds formulas of its own; the note speaks of the ones written."""
    engine = shop_engine("duckdb")
    used = engine.compile({"experiment": "new_checkout", "measures": ["per_order"], "formulas": {"per_order": "revenue / orders"}, "as_of": AS_OF})
    assert not [n for n in used.notes if n.code == "UNUSED_NAME"], used.notes
    other = engine.compile({"experiment": "new_checkout", "measures": ["orders@D7"], "formulas": {"twice": "2 * orders"}, "as_of": AS_OF})
    assert [str(n).split()[0] for n in other.notes if n.code == "UNUSED_NAME"] == ["formulas.twice"], other.notes


@pytest.mark.parametrize("how", [{"cuped": 4}, {"cuped": None, "sequential": 100}])
def test_the_counts_of_the_notes_are_read_in_an_answer_written_around(how):
    """The best store of each arm leaves out the orders without a store: three, of units 1, 3 and 6 (by hand). The statement is written around the answer's
    for CUPED and for always-valid intervals, and its probe carries that count and the filter's (no row has the store z) in columns of their own."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE users AS SELECT i AS u, DATE '2026-01-01' AS born FROM range(1, 9) t(i);
        CREATE TABLE shown AS SELECT i AS u, CASE WHEN i % 2 = 0 THEN 'a' ELSE 'b' END AS variant, DATE '2026-01-05' AS at FROM range(1, 9) t(i);
        CREATE TABLE orders AS SELECT *, DATE '2026-01-06' AS day FROM (VALUES (1, 'x', 10), (1, NULL, 20), (2, 'x', 30), (2, 'y', 5), (3, NULL, 7), (4, 'y', 9),
            (5, 'x', 1), (6, NULL, 2)) t(u, store, amount)""")
    raw = {"entity": {"table": "users", "key": "u", "anchor": "born"}, "facts": {"orders": {"table": "orders", "date": "day", "entity": "u"}},
           "dimensions": {"store": {"table": "orders"}},
           "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "best_store": {"agg": "max", "of": "revenue", "per": "store"}},
           "experiments": {"trial": {"table": "shown", "entity": "u", "variant": "variant", "exposed": "at", "control": "a", "split": {"a": 0.5, "b": 0.5}, **how}}}
    r = Engine(build(raw), con=con).run({"experiment": "trial", "measures": ["revenue@D3", "best_store"], "as_of": "2026-01-31",
                                         "filters": {"or": [{"store": {"not": ["z"]}}, {"store": ["z"]}]}})
    assert [row[r.columns.index("best_store")] for row in r.rows] == [30, 11]
    said = {n.code: str(n) for n in r.notes}
    assert "3 rows of orders the answer reads have none" in said["PER_EMPTY_LEFT_OUT"], said["PER_EMPTY_LEFT_OUT"]
    assert "z" in said["FILTER_MATCHED_NOTHING"]


@pytest.mark.parametrize("first", ["sales", "refunds"])
def test_two_facts_of_one_table_are_cut_each_by_its_own_time(first):
    """Unit 1 bought for 10 at 09:00, was exposed at 12:00 and sent it back at 15:00; unit 2 did both after its exposure, 6. Sold since the exposure: 0 and 6;
    sent back: 10 and 6, by the fact dated by the refund, and by the sales' other date, which has no moment (its whole day counts). The order of the facts
    in the model changes nothing: it used to choose the cut of both."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE users AS SELECT i AS u, DATE '2026-01-01' AS born FROM range(1, 3) t(i);
        CREATE TABLE shown AS SELECT i AS u, CASE WHEN i = 1 THEN 'a' ELSE 'b' END AS variant, TIMESTAMP '2026-01-05 12:00' AS at FROM range(1, 3) t(i);
        CREATE TABLE orders AS SELECT * FROM (VALUES (1, TIMESTAMP '2026-01-05 09:00', TIMESTAMP '2026-01-05 15:00', 10),
            (2, TIMESTAMP '2026-01-05 13:00', TIMESTAMP '2026-01-05 14:00', 6)) t(u, bought, returned, amount)""")
    facts = {"sales": {"table": "orders", "date": "bought", "time": "bought", "entity": "u", "dates": {"back": "returned"}},
             "refunds": {"table": "orders", "date": "returned", "time": "returned", "entity": "u"}}
    total = {"agg": "sum", "expr": "amount"}
    raw = {"entity": {"table": "users", "key": "u", "anchor": "born"}, "facts": {first: facts[first], **facts},
           "measures": {"sold": {"fact": "sales", **total}, "refunded": {"fact": "refunds", **total}, "back": {"fact": "sales", "date": "back", **total}, "orders": {"fact": "sales", "agg": "count"}},
           "experiments": {"trial": {"table": "shown", "entity": "u", "variant": "variant", "exposed": "at", "control": "a", "split": {"a": 0.5, "b": 0.5}, "cuped": None}}}
    engine = Engine(build(raw), con=con)

    def of(*measures: str) -> list[tuple]:
        r = engine.run({"experiment": "trial", "measures": list(measures), "as_of": "2026-01-31"})
        return [tuple(row[r.columns.index(m)] for m in measures) for row in r.rows]
    assert of("sold", "orders") == [(0, 0), (6, 1)]
    assert of("refunded") == of("back") == [(10,), (6,)]
    for two in (("sold", "refunded"), ("sold", "back")):
        with pytest.raises(Conflict, match="are the same rows of orders, and which of them"):
            of(*two)
