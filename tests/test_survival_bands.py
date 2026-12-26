"""The bands of survival curves and projections (docs/design/survival.md, "Bands"): Greenwood's band of the curve against
SciPy's Kaplan-Meier on the same entities, each one's time and censoring written out by hand; Mack's standard error of
the chain-ladder against the numbers Mack (1993) published for the triangle of Taylor and Ashe."""
from __future__ import annotations

import datetime as dt
import random

import pytest
import yaml
from conftest import MODEL
from scipy.stats import CensoredData, ecdf

from maratus import Engine, QueryError, build

Z95 = 1.959963984540054          # the normal quantile of a 95 % interval (tables)

SUBS = """
name: subs
tables:
  users: {key: uid}
entity: {table: users, key: uid, anchor: joined}
facts:
  users: {table: users, date: joined, entity: uid}
  subs: {table: subs, from: started_on, to: ended_on, entity: uid}
measures:
  users: {fact: users, agg: count}
  active: {fact: subs, agg: count_distinct, expr: uid}
"""
W0 = dt.date(2026, 1, 5)                      # a Monday: cohort week i starts 7 i days after
AS_OF = W0 + dt.timedelta(days=7 * 8 + 5)     # the last day of cohort week i plus k weeks is by as_of when i + k <= 8


def test_greenwood_band_of_the_curve_as_scipy_has_it(con, backend):
    """600 users in six weekly cohorts, each subscribed from the day they join for an exponential number of days (15 %
    never end): survival(active, users) by cohort week and week of life is Kaplan-Meier's curve of the weeks they stay,
    each cohort censored after the weeks it has lived; its band at 95 % (and the upper bound at 90 %) is Greenwood's
    variance through log(-log), as SciPy's ecdf gives it for the same times."""
    rnd = random.Random(20261215)
    users, subs, times = [], [], []
    for u in range(600):
        i = u % 6
        joined = W0 + dt.timedelta(days=7 * i + rnd.randrange(7))
        days = int(rnd.expovariate(1 / 30))
        ended = joined + dt.timedelta(days=days) if rnd.random() < 0.85 else None
        users.append((u, joined))
        subs.append((u, joined, ended))
        # active at the end of week k (held on its last day, the end day not held) while days >= 7 k (k from 1 here, as SciPy's times; the answer's weeks from 0)
        times.append((days // 7 + 1 if ended is not None else 10 ** 6, 8 - i))
    con.execute("CREATE OR REPLACE TABLE gw_users (uid INTEGER, joined DATE)")
    con.execute("CREATE OR REPLACE TABLE gw_subs (uid INTEGER, started_on DATE, ended_on DATE)")
    con.executemany("INSERT INTO gw_users VALUES (?, ?)", users)
    con.executemany("INSERT INTO gw_subs VALUES (?, ?, ?)", subs)
    tables = backend.load(["users", "subs"], prefix="gw_") or {"users": "gw_users", "subs": "gw_subs"}
    engine = Engine(build(yaml.safe_load(SUBS)), tables, dialect=backend.name)
    c = engine.compile({"formulas": {"km": "survival(active, users)", "lo": "survival_low(active, users)", "hi": "survival_high(active, users, 0.9)"},
                        "measures": ["km", "lo", "hi"], "by": ["cohort_week", "life_week"], "as_of": str(AS_OF)})
    curve = {r[1]: r[2:5] for r in backend.query(c.sql)}
    km = ecdf(CensoredData(uncensored=[t for t, lived in times if t <= lived], right=[lived for t, lived in times if t > lived])).sf
    low, high = km.confidence_interval(0.95, method="log-log").low, km.confidence_interval(0.9, method="log-log").high
    assert sorted(curve) == list(range(8))
    for k, (s, lo, hi) in curve.items():
        assert (s, lo, hi) == pytest.approx((float(km.evaluate(k + 1)), float(low.evaluate(k + 1)), float(high.evaluate(k + 1))), rel=1e-9), k


def test_the_band_is_empty_where_a_share_is_above_1(con):
    """Buyers come back: a week of life can keep more buyers than the week before, which is no share of the ones at
    risk, so Greenwood's variance means nothing from that step on; the curve keeps its value, and before that step the
    band holds it."""
    rows = Engine.from_file(MODEL, con=con).run({"formulas": {"km": "survival(buyers)", "lo": "survival_low(buyers)", "hi": "survival_high(buyers)"},
                                                 "measures": ["km", "lo", "hi"], "by": ["life_week", "cohort_month"], "as_of": "2026-04-20"}).rows
    curve = {r[0]: r[2:5] for r in rows}
    above = min(k for k in curve if k > 0 and curve[k][0] > curve[k - 1][0])      # the first step whose share is above 1
    assert 1 < above < max(curve)
    assert all(lo is None and hi is None for k, (_, lo, hi) in curve.items() if k >= above)
    assert all(lo < km < hi for k, (km, lo, hi) in curve.items() if 0 < k < above)


# Taylor and Ashe's triangle of cumulative claims, as Mack (1993) analysed it (ten years of origin, ten of development)
GENINS = [[357848, 1124788, 1735330, 2218270, 2745596, 3319994, 3466336, 3606286, 3833515, 3901463],
          [352118, 1236139, 2170033, 3353322, 3799067, 4120063, 4647867, 4914039, 5339085],
          [290507, 1292306, 2218525, 3235179, 3985995, 4132918, 4628910, 4909315],
          [310608, 1418858, 2195047, 3757447, 4029929, 4381982, 4588268],
          [443160, 1136350, 2128333, 2897821, 3402672, 3873311],
          [396132, 1333217, 2180715, 2985752, 3691712],
          [440832, 1288463, 2419861, 3483130],
          [359480, 1421128, 2864498],
          [376686, 1363294],
          [344014]]
# ... and Mack's results for years 2 to 10: the reserve (the ultimate less the latest) and its standard error
RESERVES = [94634, 469511, 709638, 984889, 1419459, 2177641, 3920301, 4278972, 4625811]
ERRORS = [75535, 121699, 133549, 261406, 411010, 558317, 875328, 971258, 1363155]
TRIANGLE = """
name: triangle
tables:
  origins: {key: oid}
entity: {table: origins, key: oid, anchor: opened}
facts:
  payments: {table: payments, date: paid_on, entity: oid}
measures:
  paid: {fact: payments, agg: sum, expr: amount}
"""


def test_mack_standard_error_of_the_chain_ladder_as_mack_published(con, backend):
    """Each year of origin a cohort week (one entity), each year of development a week of life, the increments paid on
    its days: projected(running(paid)) at week 9 (the tenth) is the chain-ladder's ultimate, and its band at 95 % is the ultimate ±
    1.96 Mack's standard error (the last step, with one cohort, extrapolated as Mack does): Mack's reserves and errors to
    the unit."""
    con.execute("CREATE OR REPLACE TABLE mk_origins (oid INTEGER, opened DATE)")
    con.execute("CREATE OR REPLACE TABLE mk_payments (oid INTEGER, paid_on DATE, amount DOUBLE)")
    for i, row in enumerate(GENINS):
        con.execute("INSERT INTO mk_origins VALUES (?, ?)", [i, W0 + dt.timedelta(days=7 * i)])
        con.executemany("INSERT INTO mk_payments VALUES (?, ?, ?)",
                        [(i, W0 + dt.timedelta(days=7 * (i + j)), c - (row[j - 1] if j else 0)) for j, c in enumerate(row)])
    tables = backend.load(["origins", "payments"], prefix="mk_") or {"origins": "mk_origins", "payments": "mk_payments"}
    engine = Engine(build(yaml.safe_load(TRIANGLE)), tables, dialect=backend.name)
    c = engine.compile({"formulas": {"p": "projected(running(paid))", "lo": "projected_low(running(paid))", "hi": "projected_high(running(paid))"},
                        "measures": ["p", "lo", "hi"], "by": ["cohort_week", "life_week"], "as_of": str(W0 + dt.timedelta(days=7 * 10 + 5))})
    rows = backend.query(c.sql)
    last = sorted((r for r in rows if r[1] == 9), key=lambda r: r[0])
    assert last[0][2:5] == (3901463, None, None)                     # the oldest year has lived it: its value, no band
    for row, latest, reserve, error in zip(last[1:], (r[-1] for r in GENINS[1:]), RESERVES, ERRORS):
        assert round(row[2] - latest) == reserve and round((row[4] - row[3]) / 2 / Z95) == error, row
        assert row[2] - row[3] == pytest.approx(row[4] - row[2], rel=1e-9)
    assert all(r[3] is None for r in rows if not r[-1])              # a lived cell has no band


@pytest.mark.parametrize("formula, message", [
    ("survival_low(buyers, new_customers, 0.42)", "the level of the band is one of 0.8, 0.9, 0.95, 0.99"),
    ("projected_high(buyers, 0.5)", "the level of the band is one of"),
    ("projected_low(buyers, new_customers)", "is not allowed"),
    ("survival_high(buyers, new_customers, buyers)", "is not allowed"),
])
def test_bands_refused_with_what_to_do(engine, formula, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["cohort_month", "life_week"], "as_of": "2026-03-20"})
