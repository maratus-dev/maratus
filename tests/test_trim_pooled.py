"""A trim's or a cap's threshold in a comparison, read over both sides (SEMANTICS 6; 20 Dec 2026).

`x@trim@delta(-1, month)` compares two draws: cut each at its own quantile and the two cuts differ by chance,
which moves the difference (an A/A comparison of two months of one population then shows a change 15-17 % of the time
at a nominal 10 %). The threshold of each group is read over the scores of both sides (Wang and Burke 2019: winsorize
both arms at one pooled quantile), so both are cut at one value; a plain breakdown keeps each row's own threshold.
Every number is computed here from each customer's monthly totals."""
from __future__ import annotations

import math

import duckdb
import pytest
import yaml
from conftest import shop_engine
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from thresholds_ref import Threshold, quantile

from maratus import Engine, build

Z = 1.959963984540054


def _months(con) -> tuple[dict, dict]:
    """Each month's customers' revenue (rounded as scores are) and its guests' revenue (not ranked: kept, not capped)."""
    totals: dict = {}
    guests: dict = {}
    for m, c, a in con.execute("SELECT date_trunc('month', order_date)::DATE, customer_id, sum(amount) FROM orders GROUP BY ALL").fetchall():
        if c is None:
            guests[m] = guests.get(m, 0.0) + a
        else:
            totals.setdefault(m, {})[c] = a
    return totals, guests


def _before(m):
    return m.replace(year=m.year - 1, month=12) if m.month == 1 else m.replace(month=m.month - 1)


def test_a_comparison_cuts_both_sides_at_one_threshold(con, backend):
    """revenue@no_whales (top 0.99) and revenue@capped (cap at 0.95) by month: in @delta both months' customers are cut
    at the quantile of their scores together; revenue@no_whales alone keeps each month's own quantile."""
    sql = shop_engine(backend.name).compile({"measures": ["revenue@no_whales@delta(-1, month)", "revenue@no_whales", "revenue@capped@delta(-1, month)"],
                                             "by": ["month"]}).sql
    got = {r[0]: r[1:] for r in backend.query(sql)}
    totals, guests = _months(con)
    differs = 0
    for m, now in totals.items():
        then = totals.get(_before(m))
        if then is None:
            continue
        both = [round(a, 6) for a in [*now.values(), *then.values()]]
        q, qc = quantile(both, 0.99), quantile(both, 0.95)
        kept = {k: sum(a for a in side.values() if round(a, 6) <= q) + guests.get(mm, 0.0) for k, side, mm in (("now", now, m), ("then", then, _before(m)))}
        capped = {k: sum(a * qc / round(a, 6) if round(a, 6) > qc else a for a in side.values()) + guests.get(mm, 0.0)
                  for k, side, mm in (("now", now, m), ("then", then, _before(m)))}
        own = quantile([round(a, 6) for a in now.values()], 0.99)
        alone = sum(a for a in now.values() if round(a, 6) <= own) + guests.get(m, 0.0)
        delta, plain, cdelta = got[m]
        assert delta == pytest.approx(kept["now"] - kept["then"], rel=1e-9), m
        assert plain == pytest.approx(alone, rel=1e-9), m
        assert cdelta == pytest.approx(capped["now"] - capped["then"], rel=1e-9), m
        differs += abs(kept["now"] - alone) > 1e-6
    assert differs >= 1       # the pooled threshold leaves out another set of customers than the month's own in some month


MODEL = """
name: pooled
tables:
  customers: {key: customer_id}
entity: {table: customers, key: customer_id, anchor: first_order_date}
facts:
  orders: {table: orders, date: order_date, entity: customer_id}
  customers: {table: customers, date: first_order_date, entity: customer_id}
dimensions:
  side: {table: customers}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
  orders: {fact: orders, agg: count}
  aov: {expr: "revenue / nullif(orders, 0)"}
  net: {expr: "revenue - 2 * orders"}
  typical: {agg: avg, of: aov, per: entity}
  mean_net: {agg: avg, of: net, per: entity}
  mean_revenue: {agg: avg, of: revenue, per: entity}
  all_aov: {agg: sum, of: aov, per: entity}
  with_aov: {agg: count, of: aov, per: entity}
  capped_inside: {agg: avg, of: aov@c, per: entity}
  part_cut: {agg: avg, of: "without_part", per: entity}
  without_part: {expr: "revenue - 0.5 * coalesce(revenue@t, 0)"}
  sides_with: {agg: count, of: aov@t, per: side}
  by_side: {agg: avg, of: aov@t, per: side}
  typical_cut: {agg: avg, of: aov@t, per: entity}
  typical_twice: {agg: max, of: typical_cut, per: week}
modifiers:
  t: {trim: {measure: revenue, drop_above: 0.8}}
  c: {cap: {measure: revenue, quantile: 0.8}}
  n1: {trim: {measure: revenue, drop_largest: 1}}
"""

JAN = {0: 1.0, 1: 2.0, 2: 3.5, 3: 4.0, 4: 6.0, 5: 7.5, 6: 9.0, 7: 30.0, 8: 120.0}
FEB = {0: 2.0, 1: 2.5, 3: 5.0, 5: 6.5, 6: 11.0, 9: 14.0, 10: 18.0, 11: 45.0, 12: 60.0, 13: 300.0}


@pytest.fixture()
def months():
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INTEGER, first_order_date DATE, side VARCHAR)")
    con.execute("CREATE TABLE orders (customer_id INTEGER, amount DOUBLE, order_date DATE)")
    con.executemany("INSERT INTO customers VALUES (?, DATE '2026-01-01', ?)", [(c, "even" if c % 2 == 0 else "odd") for c in range(14)])
    con.executemany("INSERT INTO orders VALUES (?, ?, DATE '2026-01-10')", list(JAN.items()))
    con.executemany("INSERT INTO orders VALUES (?, ?, DATE '2026-02-10')", list(FEB.items()))
    return Engine(build(yaml.safe_load(MODEL)), con=con, check_keys=False)


def _side(kind: str, mine: dict, theirs: dict, top: float) -> dict:
    """One side's components: its own kept (capped) totals plus each entity's pull on the pooled threshold."""
    th = Threshold([*((c, s, True) for c, s in mine.items()), *((c, s, False) for c, s in theirs.items())], kind, top=top)
    assert th.qh is not None
    x = ({c: s for c, s in mine.items() if th.kept(c)} if kind == "trim" else {c: min(s, th.qh) for c, s in mine.items()})
    corr = th.corrections(x)
    return {c: x.get(c, 0.0) + corr.get(c, 0.0) for c in {*mine, *theirs}}


@pytest.mark.parametrize("mod, kind", [("t", "trim"), ("c", "cap")])
def test_the_interval_of_a_pooled_comparison_counts_both_sides_pull(months, mod, kind):
    """February against January, both cut at the 0.8 quantile of the 19 scores together: each customer's component of
    the difference is its February component less its January one, each with its pull on the one threshold (a
    customer of both months pulls it twice). V = the sum of their squares."""
    r = months.run({"measures": [f"revenue@{mod}@delta(-1, month)"], "by": ["month"], "intervals": True, "min_group": False})
    row = next(x for x in r.rows if x[0].month == 2)
    q = quantile([*JAN.values(), *FEB.values()], 0.8)
    if kind == "trim":
        value = sum(a for a in FEB.values() if a <= q) - sum(a for a in JAN.values() if a <= q)
    else:
        value = sum(min(a, q) for a in FEB.values()) - sum(min(a, q) for a in JAN.values())
    now, then = _side(kind, FEB, JAN, 0.8), _side(kind, JAN, FEB, 0.8)
    v = sum((now[c] - then[c]) ** 2 for c in {*now, *then})
    assert row[1] == pytest.approx(value, rel=1e-9)
    assert [row[2], row[3]] == pytest.approx([value - Z * math.sqrt(v), value + Z * math.sqrt(v)], rel=1e-9)
    assert any(n.code == "TRIM_POOLED" for n in r.notes)


ORDERS = {(1, 0): 2, (1, 4): 3, (1, 6): 2, (2, 1): 2, (2, 6): 4, (2, 9): 3, (2, 11): 5}       # (month, customer): orders, 1 where not named


@pytest.fixture()
def split_months(months):
    """The same totals by month, those customers' in several equal orders: a customer's aov is not its score."""
    con = months.con
    con.execute("DELETE FROM orders")
    for m, totals in ((1, JAN), (2, FEB)):
        con.executemany(f"INSERT INTO orders VALUES (?, ?, DATE '2026-0{m}-10')",
                        [(c, s / n) for c, s in totals.items() for n in [ORDERS.get((m, c), 1)] for _ in range(n)])
    return months


ASKED = {"by": ["month"], "intervals": True, "min_group": False}
# a customer's value from its revenue r (as capped) and its n orders: (the measure's aggregate, the value, the part of it that goes with r)
PER_CUSTOMER = {"typical": ("avg", lambda r, n: r / n, lambda r, n: r / n), "mean_net": ("avg", lambda r, n: r - 2 * n, lambda r, n: r),
                "mean_revenue": ("avg", lambda r, n: r, lambda r, n: r), "all_aov": ("sum", lambda r, n: r / n, lambda r, n: r / n),
                "with_aov": ("count", lambda r, n: 1.0, lambda r, n: 0.0)}


@pytest.mark.parametrize("measure, mod, kind, asked", [*((m, mod, kind, f"{m}@{mod}") for m in PER_CUSTOMER for mod, kind in (("t", "trim"), ("c", "cap"))),
                                                       ("typical", "t", "trim", "typical_cut")])        # the trim in the formula, `of: aov@t`
def test_the_interval_of_a_measure_per_customer_counts_the_thresholds_pull(split_months, measure, mod, kind, asked):
    """A measure of each customer's value, in January alone (cut at its own 0.8 quantile) and February against January (both cut
    at that of the 19 scores together). A side's value is a sum of the customers' values x, or their average A = sum of x / N; a
    customer pulls the sum by its x and its pull on the threshold times the sum's slope there, the average by (that - A (its 1 + its
    pull times N's slope)) / N. Under a cap the sum's slope is that of the part of x that goes with the capped revenue, and N's
    is 0. Until 22 Dec 2026 each compared side's pull was read at its own month's quantile, a cap was taken to scale
    all of x and N, and the threshold of a trim in the formula was taken as given, with no word of it."""
    _held(split_months, JAN, FEB, ORDERS, measure, kind, asked)
    if measure != "with_aov":          # the data tell a threshold of each side's own from the one of both
        want, apart = (_compared(JAN, FEB, ORDERS, measure, kind, pooled) for pooled in (True, False))
        assert abs(apart[2] - want[2]) > 0.02 * (want[2] - want[0])


def _ends(value: float, pulls: list[float]) -> list[float]:
    half = Z * math.sqrt(sum(x * x for x in pulls))
    return [value, value - half, value + half]


def _scores(mine: dict[int, float], theirs: dict[int, float], kind: str) -> Threshold:
    return Threshold([*((c, s, True) for c, s in mine.items()), *((c, s, False) for c, s in theirs.items())], kind, top=0.8)


def _pulls(totals: dict[int, float], orders: dict[int, int], measure: str, threshold: Threshold) -> tuple[float, dict[int, float]]:
    """A month's value of the measure (from its customers' totals and orders) and each customer's pull on it."""
    agg, value_of, moving = PER_CUSTOMER[measure]
    q = threshold.qh
    assert q is not None
    stays = {c: s if threshold.kind == "trim" else min(s, q) for c, s in totals.items() if threshold.kind == "cap" or s <= q}
    xs = {c: value_of(r, orders.get(c, 1)) for c, r in stays.items()}
    ones = dict.fromkeys(xs, 1.0)
    cs = threshold.corrections(xs if threshold.kind == "trim" else {c: moving(r, orders.get(c, 1)) for c, r in stays.items()})
    cn = threshold.corrections(ones) if threshold.kind == "trim" else dict.fromkeys(cs, 0.0)
    total = {c: xs.get(c, 0.0) + cs[c] for c in cs}
    if agg != "avg":
        return sum(xs.values()), total
    a = sum(xs.values()) / len(xs)
    return a, {c: (total[c] - a * (ones.get(c, 0.0) + cn[c])) / len(xs) for c in cs}


def _compared(jan: dict[int, float], feb: dict[int, float], orders: dict[tuple[int, int], int], measure: str, kind: str, pooled: bool = True) -> list[float]:
    """February against January: the value and its interval; `pooled` False: each side pulls on its own month's scores (wrong)."""
    (now, up), (then, down) = (_pulls(mine, {c: n for (m, c), n in orders.items() if m == month}, measure, _scores(mine, theirs if pooled else {}, kind))
                               for month, mine, theirs in ((2, feb, jan), (1, jan, feb)))
    return _ends(now - then, [up.get(c, 0.0) - down.get(c, 0.0) for c in {*up, *down}])


def _held(e: Engine, jan: dict[int, float], feb: dict[int, float], orders: dict[tuple[int, int], int], measure: str, kind: str, asked: str) -> None:
    """The engine's January alone and its February against January, held to the customers' pulls."""
    answer = e.run({**ASKED, "measures": [asked]})
    assert any(f"{asked}: the threshold of the trim or the cap is read from the data, and its own noise is in the interval" in n for n in answer.notes)
    value, pulls = _pulls(jan, {c: n for (m, c), n in orders.items() if m == 1}, measure, _scores(jan, {}, kind))
    assert list(next(x for x in answer.rows if x[0].month == 1)[1:4]) == pytest.approx(_ends(value, list(pulls.values())), rel=1e-9, abs=1e-6)
    compared = next(x for x in e.run({**ASKED, "measures": [f"{asked}@delta(-1, month)"]}).rows if x[0].month == 2)
    assert list(compared[1:4]) == pytest.approx(_compared(jan, feb, orders, measure, kind), rel=1e-9, abs=1e-6)        # abs: the root of a variance of 0 plus dust


SPENT = st.dictionaries(st.integers(0, 13), st.integers(1, 60).map(lambda n: n / 2), min_size=4, max_size=14)


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(jan=SPENT, feb=SPENT, orders=st.dictionaries(st.tuples(st.sampled_from([1, 2]), st.integers(0, 13)), st.integers(1, 4), max_size=20),
       measure=st.sampled_from(sorted(PER_CUSTOMER)), how=st.sampled_from([("trim", "@t"), ("cap", "@c"), ("trim", None)]))
def test_drawn_months_against_each_customers_pull(months, jan, feb, orders, measure, how):
    """Two drawn months by the same hand, the scores with ties; None: the trim in the formula, `of: aov@t`."""
    kind, mod = how
    measure, asked = (measure, f"{measure}{mod}") if mod else ("typical", "typical_cut")
    con = months.con
    con.execute("DELETE FROM orders")
    for m, totals in ((1, jan), (2, feb)):
        con.executemany(f"INSERT INTO orders VALUES (?, ?, DATE '2026-0{m}-10')",
                        [(c, s / n) for c, s in totals.items() for n in [orders.get((m, c), 1)] for _ in range(n)])
    event(f"{kind} {'on the measure' if mod else 'in the formula'}")
    want, apart = (_compared(jan, feb, orders, measure, kind, pooled) for pooled in (True, False))
    event(f"a pull on one threshold {'tells itself from' if abs(want[2] - apart[2]) > 1e-6 else 'equals'} each month's own")
    _held(months, jan, feb, orders, measure, kind, asked)


def test_a_threshold_taken_as_given_is_said(split_months):
    """A cap in the formula, a trim of a part of it, and a trim in the formula of a count of groups: the interval takes the threshold as
    given, and NOISE says so; not of a trim in the groups of another dimension, whose noise the groups' statement counts.
    Both sides have several people each, so nothing moves their number, and it has no interval (step 29)."""
    given = "taken as given, its own noise is not in the interval"
    for boot in (True, {"bootstrap": 20}):
        for m, said in (("capped_inside", True), ("part_cut", True), ("sides_with", True), ("by_side", False), ("typical_cut", False)):
            r = split_months.run({**ASKED, "intervals": boot, "measures": [m]})
            assert (r.rows[0][2] is None) == (m == "sides_with"), m
            assert any(given in n for n in r.notes) == said, (m, boot, r.notes)


def test_top_n_keeps_each_sides_own(months):
    """`drop_largest: 1` leaves out a number of entities, not those above a value: each month leaves out its own top customer."""
    r = months.run({"measures": ["revenue@n1@delta(-1, month)"], "by": ["month"], "min_group": False})
    row = next(x for x in r.rows if x[0].month == 2)
    assert row[1] == pytest.approx(sum(sorted(FEB.values())[:-1]) - sum(sorted(JAN.values())[:-1]))
    assert not any(n.code == "TRIM_POOLED" for n in r.notes)


@pytest.mark.parametrize("ref", ["typical@t@delta(-1, month)", "typical@delta(-1, month)@t", "typical_cut@delta(-1, month)",
                                 "typical_twice@delta(-1, month)", "typical_twice@t@delta(-1, month)"])
def test_the_groups_of_a_nested_measure_are_cut_at_the_one_threshold(months, ref):
    """The average over customers of each one's revenue per order, each side counted by an inner statement of its own: the
    0.8 quantile is read over the scores of both months there too, also when the trim is written in the nested measure's
    formula, or in that of a nested measure under it. Until 22 Dec 2026 each side kept its own, and no note said so."""
    r = months.run({"measures": [ref, "typical@t"], "by": ["month"], "min_group": False})
    row = next(x for x in r.rows if x[0].month == 2)

    def mean(side: dict, q: float) -> float:
        kept = [a for a in side.values() if a <= q]
        return sum(kept) / len(kept)
    both, feb, jan = (quantile(list(x), 0.8) for x in ([*JAN.values(), *FEB.values()], FEB.values(), JAN.values()))
    assert row[1] == pytest.approx(mean(FEB, both) - mean(JAN, both), rel=1e-9)
    assert mean(FEB, both) - mean(JAN, both) != pytest.approx(mean(FEB, feb) - mean(JAN, jan))      # its own cuts would show
    assert row[2] == pytest.approx(mean(FEB, feb), rel=1e-9)       # asked beside the comparison: cut at its own month's threshold
    assert any(n.code == "TRIM_POOLED" for n in r.notes)


def test_the_change_that_changes_shows_is_cut_at_the_one_threshold(months):
    """`change_by` of a trimmed measure: each period's value as asked alone, cut at its own quantile, and their change with
    both cut at the quantile of the two together, as `@delta` gives it (until 22 Dec 2026 the two values' difference)."""
    r = months.change_by({"measures": ["revenue@t"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-02-28"}, "side")
    rows = {x[0]: x[1:4] for x in r.rows}
    apart = 0
    for side, odd in (("even", 0), ("odd", 1)):
        feb, jan = ([a for c, a in x.items() if c % 2 == odd] for x in (FEB, JAN))

        def cut(amounts: list[float], scores: list[float]) -> float:
            return sum(a for a in amounts if a <= quantile(scores, 0.8))
        assert rows[side] == pytest.approx((cut(feb, feb), cut(jan, jan), cut(feb, [*feb, *jan]) - cut(jan, [*feb, *jan])), rel=1e-9)
        apart += abs(rows[side][0] - rows[side][1] - rows[side][2]) > 1
    assert apart and any(n.code == "TRIM_POOLED" for n in r.notes)


@pytest.mark.parametrize("amount", [6.69, 7.03, 7.29])
def test_an_entity_whose_score_is_the_threshold_is_kept(months, amount):
    """Nine customers who spent the same: the 0.8 quantile of their scores is that amount and nobody is above it. DuckDB
    interpolates between two equal scores to the amount less a last bit, which left all nine out until 22 Dec 2026; in a
    comparison most customers are scored alike on both sides, so the threshold is often such a pair."""
    con = months.con
    con.execute("DELETE FROM orders")
    con.executemany("INSERT INTO orders VALUES (?, ?, DATE '2026-02-10')", [(c, amount) for c in range(9)])
    r = months.run({"measures": ["revenue@t", "revenue@c", "typical@t"], "by": ["month"], "min_group": False, "as_of": "2026-02-28"})
    assert r.rows[0][1:] == pytest.approx((9 * amount, 9 * amount, amount), rel=1e-12)
