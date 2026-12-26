"""`intervals` of the instances an inner statement counts (docs/design/noise.md, step 19): a count of the groups
of a nested measure per another dimension, a formula per group, a window inside, a group within one entity, and a measure
of another anchor; none for the least, the median and the largest group, a high quantile or the spread. By hand from each customer's totals per group: the bootstrap with each
customer's weights (tests/test_noise.weights), a group none of whose customers is drawn left out and the others weighing for it
(tests/test_noise.centred); the delta method as each customer's pull on each group's value, summed over the groups."""
from __future__ import annotations

import datetime as dt
import math
import random
import statistics
from collections import defaultdict

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, shop_engine
from test_noise import COVERAGE_MODEL, Z, _poisson, _quantile, centred, order_statistics, weights
from test_noise_beyond import customers

from maratus import Engine, build

PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
R = 50
GROUPS = {name: {"agg": agg, "of": of, "per": ["country", "day"]} for name, agg, of in (
    ("least", "min", "revenue"), ("most", "max", "aov"), ("high", "quantile(0.9)", "revenue"), ("spread", "stddev", "revenue"), ("middle", "median", "revenue"),
    ("typical_aov", "avg", "aov"), ("all_aov", "sum", "aov"), ("groups", "count", "revenue@refunded"), ("day_medians", "avg", "median_order"))} | {
    "country_medians": {"agg": "avg", "of": "median_order", "per": "country"}}


def _rows(con, status: str = "") -> dict:
    """month -> (country, day) -> customer -> its orders' amounts (a guest has no country, so no group)."""
    out: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for c, country, day, amount in con.execute(
            "SELECT o.customer_id, c.country, o.order_date, o.amount FROM orders o JOIN customers c USING (customer_id) "
            f"WHERE c.country IS NOT NULL AND o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' {status} ORDER BY o.order_id").fetchall():
        out[day.replace(day=1)][country, day][c].append(amount)
    return out


def test_the_bootstrap_takes_the_aggregate_of_each_replicates_groups(con, backend):
    """The average and the sum over the countries' days of their aov (a ratio per group) and the average of the countries'
    median orders (of a country's days too, a day of fewer than 16 customers: no interval of its median, so none of theirs):
    in each replicate the value of each group from the weights of its customers, none of a group with no customer drawn (many
    have one customer), then the aggregate of the groups drawn, each for the replicates it is absent from too (centred)."""
    names = ["typical_aov", "all_aov", "country_medians", "day_medians"]
    got = backend.query(shop_engine(backend.name).compile({"measures": names, "by": ["month"], **PERIOD, "intervals": {"bootstrap": R}, "define": GROUPS}).sql)
    rows = _rows(con)
    w = {c: weights(str(c), R) for groups in rows.values() for cs in groups.values() for c in cs}
    assert [r[0] for r in got] == sorted(rows)
    absent = 0
    for row in got:
        aovs, medians = [], []
        for r in range(R):
            drawn = {g: [a for c, xs in cs.items() for a in xs for _ in range(w[c][r])] for g, cs in rows[row[0]].items()}
            absent += sum(1 for xs in drawn.values() if not xs)
            aovs.append({g: statistics.fmean(xs) for g, xs in drawn.items() if xs})
            medians.append({country: statistics.median(x for (of, _), xs in drawn.items() if of == country for x in xs) for country in ("DE", "FR", "US")})
        own = {g: [a for xs in cs.values() for a in xs] for g, cs in rows[row[0]].items()}
        whole = {g: statistics.fmean(xs) for g, xs in own.items()}
        middles = {country: statistics.median(x for (of, _), xs in own.items() if of == country for x in xs) for country in ("DE", "FR", "US")}
        want = {"typical_aov": centred(whole, aovs, "avg"), "all_aov": centred(whole, aovs, "sum"), "country_medians": centred(middles, medians, "avg")}
        assert list(row[1:4]) == pytest.approx([statistics.fmean(whole.values()), sum(whole.values()), statistics.fmean(middles.values())], rel=1e-9)
        assert row[7] < row[2] < row[8]      # the sum lies inside: the replicates, each with fewer groups, do not lie below it
        assert list(row[-2:]) == [None, None]
        for j, n in enumerate(names[:-1]):
            assert list(row[5 + 2 * j:7 + 2 * j]) == pytest.approx(order_statistics(want[n], 0.95), rel=1e-9), (row[0], n)
    assert absent > R      # the data has groups that are not there in some replicates


def test_a_formula_per_group_sums_each_customers_pulls_over_the_groups(con, backend):
    """The average and the sum over the countries' days of aov, revenue / orders: a customer with revenue a and n orders in a
    group of N orders of k customers pulls its aov A by (a - A n) / N, raised by sqrt(k / (k - 1)) (A is taken from the same k);
    one alone in its group takes the whole group away: A from the sum, (A - the average) / G from the average of G groups. The
    sum of these over a customer's groups, squared and summed over the customers."""
    c = shop_engine(backend.name).compile({"measures": ["typical_aov", "all_aov"], "by": ["month"], **PERIOD, "intervals": True, "define": GROUPS})
    got, rows = backend.query(c.sql), _rows(con)
    lone = 0
    for m, value, total, *ends in got:
        aovs = {g: statistics.fmean(a for xs in cs.values() for a in xs) for g, cs in rows[m].items()}
        average = statistics.fmean(aovs.values())
        pull: dict = defaultdict(lambda: [0.0, 0.0])
        for g, cs in rows[m].items():
            n, k = sum(map(len, cs.values())), len(cs)
            lone += k == 1
            for e, xs in cs.items():
                x = (sum(xs) - aovs[g] * len(xs)) / n * math.sqrt(k / (k - 1)) if k > 1 else 0.0
                pull[e][0] += (x if k > 1 else aovs[g] - average) / len(aovs)
                pull[e][1] += x if k > 1 else aovs[g]
        one, two = (math.sqrt(sum(p[j] ** 2 for p in pull.values())) for j in (0, 1))
        assert [value, total, *ends] == pytest.approx([average, sum(aovs.values()), average - Z * one, average + Z * one, total - Z * two, total + Z * two], rel=1e-9), m
    assert lone > 10


def test_a_formula_with_a_total_in_it_is_raised_less(con, backend):
    """The sum over the countries' days of revenue - 20 orders, a total written as a formula: the pulls a - 20 n of a group's k
    customers add up to its value X, so d = 1 and nothing is raised; those of revenue - aov add up to the revenue, more than X:
    d = 1 too; those of revenue / 2 + aov to a part of X: d lies between, a pull raised by sqrt((k - d) / (k - 1))."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    formulas = {"net": "revenue - 20 * orders", "less": "revenue - aov", "mixed": "revenue / 2 + aov"}
    raw["measures"] |= {n: {"expr": e} for n, e in formulas.items()} | {f"all_{n}": {"agg": "sum", "of": n, "per": ["country", "day"]} for n in formulas}
    got = backend.query(Engine(build(raw), dialect=backend.name).compile({"measures": [f"all_{n}" for n in formulas], "by": ["month"], **PERIOD, "intervals": True}).sql)
    rows, between = _rows(con), 0
    for m, *values in got:
        for j, n in enumerate(formulas):
            pull, total = defaultdict(float), 0.0
            for cs in rows[m].values():
                s, number, k = sum(map(sum, cs.values())), sum(map(len, cs.values())), len(cs)
                x, slopes = {"net": (s - 20 * number, (1, -20)), "less": (s - s / number, (1 - 1 / number, s / number ** 2)),
                             "mixed": (s / 2 + s / number, (0.5 + 1 / number, -s / number ** 2))}[n]
                own = {e: slopes[0] * sum(xs) + slopes[1] * len(xs) for e, xs in cs.items()}
                d = min(1.0, abs(sum(own.values()) / x)) if x else 0.0
                between += 0.01 < d < 0.99
                total += x
                for e, p in own.items():
                    pull[e] += p * math.sqrt((k - d) / (k - 1)) if k > 1 else x
            se = math.sqrt(sum(p * p for p in pull.values()))
            assert [values[j], *values[3 + 2 * j:5 + 2 * j]] == pytest.approx([total, total - Z * se, total + Z * se], rel=1e-9), (m, n)
    assert between


@pytest.mark.parametrize("intervals", [True, {"bootstrap": R}])
def test_the_least_the_median_the_largest_and_the_spread_of_the_groups_have_no_interval(con, backend, intervals):
    """By either method, alone, inside a formula, without the outliers and under another anchor: the values as without
    `intervals`, both ends empty, the note saying why and naming no method that would give one. (Groups that are close:
    an interval stated at 95 % held the truth 0 to 92 % of the time, bench/noise_coverage.py groups, apart; the median's by the
    sizes and the tails, group_medians.)"""
    names = ["least", "most", "high", "spread", "least@no_whales", "part", "least@anchor(signup)@D30", "middle", "middle@no_whales"]
    request = {"measures": names, "by": ["month"], **PERIOD, "define": GROUPS, "formulas": {"part": "least / most"}}
    c = shop_engine(backend.name).compile({**request, "intervals": intervals})
    got, plain = backend.query(c.sql), backend.query(shop_engine(backend.name).compile(request).sql)
    totals = {m: [sum(map(sum, cs.values())) for cs in groups.values()] for m, groups in _rows(con).items()}
    assert [(r[0], r[1]) for r in got] == [(m, pytest.approx(min(xs), rel=1e-9)) for m, xs in sorted(totals.items())]
    for row, values in zip(got, plain, strict=True):
        assert list(row[:10]) == [values[0], *(pytest.approx(x, rel=1e-9) for x in values[1:10])]
        assert row[10:] == (None,) * 18
    noise = next(n for n in c.notes if n.code == "NOISE")
    for agg, start in (("min", "least: no interval ("), ("max", "most: no interval ("), ("quantile(0.9)", "high: no interval ("),
                       ("stddev", "spread: no interval ("), ("min", "least@anchor(signup)@D30: no interval (a measure of another anchor: ")):
        assert f"{start}a nested measure per country, day: the bootstrap is not consistent for the {agg} of groups whose values are close, " in noise
    for name in ("middle", "middle@no_whales"):
        assert f"{name}: no interval (a nested measure per country, day: the bootstrap's interval of the median of groups stated at 95 % held the truth in " in noise
    assert "part: no interval (" in noise and "the bootstrap gives one" not in noise


@pytest.mark.parametrize("replicates", [None, R])
def test_a_count_of_the_groups_counts_those_a_customer_is_alone_in(con, backend, replicates):
    """The number of the countries' days with a refunded order: only a customer alone in a group takes it away, so each customer's
    component is the number x of the groups it is alone in: V = sum x^2, and in a replicate the count moves by sum (w - 1) x
    (the replicates' own groups would only be fewer: their interval would lie below the value)."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["groups"], "by": ["month"], **PERIOD, "define": GROUPS,
                                                            "intervals": {"bootstrap": R} if replicates else True}).sql)
    rows = _rows(con, "AND o.status = 'refunded'")
    for m, value, lo, hi in got:
        alone: dict = defaultdict(int)
        for cs in rows[m].values():
            if len(cs) == 1:
                alone[next(iter(cs))] += 1
        assert value == len(rows[m]) and alone
        if replicates:
            w = {c: weights(str(c), R) for c in alone}
            want = order_statistics([value + sum((w[c][r] - 1) * x for c, x in alone.items()) for r in range(R)], 0.95)
        else:
            se = math.sqrt(sum(x * x for x in alone.values()))
            want = (max(0.0, value - Z * se), value + Z * se)
        assert [lo, hi] == pytest.approx(want, rel=1e-9), m


def test_a_count_of_the_groups_under_a_trim_counts_the_kept_customers(con, backend):
    """The number of the countries' days with a refunded order without the outliers: every scored customer pulls on the threshold in
    each group, but alone in a group is a customer kept that is the only one with rows there. The threshold is taken as given,
    and `NOISE` says so."""
    request = {"measures": ["groups@no_whales"], "by": ["month"], **PERIOD, "define": GROUPS}
    c = shop_engine(backend.name).compile({**request, "intervals": True})
    noise = next(n for n in c.notes if n.code == "NOISE")
    assert "groups@no_whales: a count of groups or of distinct values under a trim or a cap: its threshold is taken as given" in noise and "its own noise is in the interval" not in noise
    rows = _rows(con, "AND o.status = 'refunded'")
    for m, value, lo, hi in backend.query(c.sql):
        score: dict = defaultdict(float)
        for c_, amount in con.execute("SELECT customer_id, amount FROM orders WHERE customer_id IS NOT NULL AND date_trunc('month', order_date) = ?", [m]).fetchall():
            score[c_] += amount
        th = _quantile([round(x, 6) for x in score.values()], 0.99)
        kept = [{e for e in cs if round(score[e], 6) <= th} for cs in rows[m].values()]
        alone: dict = defaultdict(int)
        for cs in kept:
            if len(cs) == 1:
                alone[next(iter(cs))] += 1
        assert value == sum(1 for cs in kept if cs) and alone
        se = math.sqrt(sum(x * x for x in alone.values()))
        assert [lo, hi] == pytest.approx([max(0.0, value - Z * se), value + Z * se], rel=1e-9), m


def _alive(con) -> dict:
    """country -> customer -> its orders' amounts on its first 30 days from the sign-up, of customers who signed up by 1
    April (30 days lived on 30 April)."""
    out: dict = defaultdict(lambda: defaultdict(list))
    for c, country, day, signup, amount in con.execute(
            "SELECT o.customer_id, c.country, o.order_date, c.signup_date, o.amount FROM orders o JOIN customers c USING (customer_id) ORDER BY o.order_id").fetchall():
        if signup + dt.timedelta(days=29) <= dt.date(2026, 4, 30) and 0 <= (day - signup).days < 30:
            out[country][c].append(amount)
    return out


@pytest.mark.parametrize("replicates", [None, R])
def test_a_measure_of_another_anchor_reads_its_own_statements_customers(con, backend, replicates):
    """revenue, aov and the median order of the first 30 days from the sign-up (@anchor(signup), an inner statement under
    that anchor): each customer's revenue there squared and summed, aov's residuals; under the bootstrap each customer's
    weight on its orders there, the median too."""
    names = [f"{m}@anchor(signup)@D30" for m in ("revenue", "aov", "median_order")]
    got = backend.query(shop_engine(backend.name).compile({"measures": names, "by": ["country"], "as_of": "2026-04-30",
                                                            "intervals": {"bootstrap": R} if replicates else True}).sql)
    alive = _alive(con)
    assert {r[0] for r in got} == set(alive) and len(got) == 4
    for country, revenue, aov, _, *ends in got:
        mine = alive[country]
        a, n = sum(map(sum, mine.values())), sum(map(len, mine.values()))
        assert [revenue, aov] == pytest.approx([a, a / n], rel=1e-9)
        if replicates is None:
            v = math.sqrt(sum(sum(xs) ** 2 for xs in mine.values()))
            u = math.sqrt(sum((sum(xs) - a / n * len(xs)) ** 2 for xs in mine.values())) / n
            assert ends[:4] == pytest.approx([max(0.0, a - Z * v), a + Z * v, max(0.0, a / n - Z * u), a / n + Z * u], rel=1e-9), country
            assert ends[4:] == [None, None]
            continue
        w = {c: weights(str(c), R) for c in mine}
        want: list[list[float]] = [[], [], []]
        for r in range(R):
            xs = [x for c, amounts in mine.items() for x in amounts for _ in range(w[c][r])]
            for values, x in zip(want, (sum(xs), sum(xs) / len(xs), statistics.median(xs))):
                values.append(x)
        if customers(c for c, xs in mine.items() for _ in xs) < 16:       # the guests: too few for the interval of a median
            assert ends[4:] == [None, None] and country is None
            want, ends = want[:2], ends[:4]
        assert ends == pytest.approx([x for values in want for x in order_statistics(values, 0.95)], rel=1e-9), country


def test_a_window_inside_a_nested_measure(con, backend):
    """The average of the countries' aov of the 30 days up to the month's last day (`of: aov@last(30, day)`), by the bootstrap,
    and of their revenue by the delta method: each customer's orders on the days of each row's window."""
    define = {"typical": {"agg": "avg", "of": "aov@last(30, day)", "per": "country"}, "mean": {"agg": "avg", "of": "revenue@last(30, day)", "per": "country"}}
    spec = {"measures": ["typical", "mean"], "by": ["month"], **PERIOD, "define": define}
    boot = backend.query(shop_engine(backend.name).compile({**spec, "intervals": {"bootstrap": R}}).sql)
    delta = backend.query(shop_engine(backend.name).compile({**spec, "intervals": True}).sql)
    orders = con.execute("SELECT o.customer_id, c.country, o.order_date, o.amount FROM orders o JOIN customers c USING (customer_id) WHERE c.country IS NOT NULL").fetchall()
    for (m, typical, _, lo, hi, *_), (_, _, mean, *ends) in zip(boot, delta):
        last = (m.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
        groups: dict = defaultdict(lambda: defaultdict(list))
        for c, country, day, amount in orders:
            if last - dt.timedelta(days=30) < day <= last:
                groups[country][c].append(amount)
        w = {c: weights(str(c), R) for cs in groups.values() for c in cs}
        assert typical == pytest.approx(statistics.fmean(statistics.fmean(x for xs in cs.values() for x in xs) for cs in groups.values()), rel=1e-9), m
        whole = {g: statistics.fmean(x for xs in cs.values() for x in xs) for g, cs in groups.items()}
        want = order_statistics(centred(whole, [{g: sum(sum(xs) * w[c][r] for c, xs in cs.items()) / sum(len(xs) * w[c][r] for c, xs in cs.items())
                                                 for g, cs in groups.items()} for r in range(R)], "avg"), 0.95)
        assert [lo, hi] == pytest.approx(want, rel=1e-9), m
        se = math.sqrt(sum((sum(xs) / len(groups)) ** 2 for cs in groups.values() for xs in cs.values()))
        assert ends[2:] == pytest.approx([max(0.0, mean - Z * se), mean + Z * se], rel=1e-9), m


@pytest.mark.parametrize("replicates", [None, R])
def test_a_group_within_one_customer_is_that_customers(con, backend, replicates):
    """The average revenue of a customer's day (`per: [entity, day]`): a ratio of each customer's revenue and its number of
    days with orders; the median of the customers' days, each there as often as its customer is drawn (the bootstrap only)."""
    define = {"own_day": {"agg": "avg", "of": "revenue", "per": ["entity", "day"]}, "usual_day": {"agg": "median", "of": "revenue", "per": ["entity", "day"]}}
    got = backend.query(shop_engine(backend.name).compile({"measures": ["own_day", "usual_day"], "by": ["country"], **PERIOD, "define": define,
                                                            "intervals": {"bootstrap": R} if replicates else True}).sql)
    per: dict = defaultdict(lambda: defaultdict(dict))
    for country, c, day, a in con.execute("SELECT c.country, o.customer_id, o.order_date, sum(o.amount) FROM orders o JOIN customers c USING (customer_id) WHERE "
                                          "o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1, 2, 3").fetchall():
        per[country][c][day] = a
    for country, value, usual, lo, hi, *most in got:
        if country is None:        # the guests' orders are in this row too: a customer the model does not know
            continue
        mine = {c: (sum(days.values()), len(days), list(days.values())) for c, days in per[country].items()}
        a, n = sum(x for x, _, _ in mine.values()), sum(k for _, k, _ in mine.values())
        assert [value, usual] == pytest.approx([a / n, statistics.median(x for _, _, xs in mine.values() for x in xs)], rel=1e-9)
        if replicates is None:
            se = math.sqrt(sum((x - a / n * k) ** 2 for x, k, _ in mine.values())) / n
            assert [lo, hi, *most] == [pytest.approx(max(0.0, value - Z * se), rel=1e-9), pytest.approx(value + Z * se, rel=1e-9), None, None]
            continue
        w = {c: weights(str(c), R) for c in mine}
        ratio = [sum(w[c][r] * x for c, (x, _, _) in mine.items()) / sum(w[c][r] * k for c, (_, k, _) in mine.items()) for r in range(R)]
        middle = [statistics.median(x for c, (_, _, xs) in mine.items() for x in xs for _ in range(w[c][r])) for r in range(R)]
        assert [lo, hi, *most] == pytest.approx([*order_statistics(ratio, 0.95), *order_statistics(middle, 0.95)], rel=1e-9), country


def _runs(sizes: dict[str, float]):
    """400 runs, each with a Poisson number of customers per country (its mean in `sizes`), each customer with 1 +
    Poisson(1) orders of Exp(mean 50) amounts."""
    import duckdb
    rng = random.Random(20261222)
    customers, orders = [], []
    for run in range(400):
        for country, mean in sizes.items():
            for _ in range(_poisson(rng, mean)):
                customers.append((len(customers) + 1, run, country))
                orders += [(len(customers), rng.expovariate(1 / 50)) for _ in range(1 + _poisson(rng, 1))]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, unnest($3) AS country, DATE '2026-01-01' AS first_day",
                [list(x) for x in zip(*customers)])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS amount, DATE '2026-01-05' AS day", [list(x) for x in zip(*orders)])
    return con


def _held(con, measure: dict, intervals, truth: float) -> float:
    model = {**COVERAGE_MODEL, "dimensions": {**COVERAGE_MODEL["dimensions"], "country": {"table": "customers", "expr": "country"}},
             "measures": {**COVERAGE_MODEL["measures"], "aov": {"expr": "revenue / nullif(orders, 0)"}, "m": measure}}
    rows = Engine(build(model), con=con).run({"measures": ["m"], "by": ["run"], "as_of": "2026-01-31", "intervals": intervals, "min_group": False}).rows
    assert len(rows) == 400
    return sum(1 for r in rows if r[2] <= truth <= r[3]) / 400


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_about_95_percent_of_the_averages_of_a_ratio_hold_the_truth(intervals):
    """By run, the average over three countries of their aov (expected 50 in each, 40 to 90 customers)."""
    assert 0.92 <= _held(_runs({"A": 90, "B": 60, "C": 40}), {"agg": "avg", "of": "aov", "per": "country"}, intervals, 50) <= 0.98


@pytest.mark.parametrize("agg, truth", [("avg", 50), ("sum", 50 * 40 * (1 - math.exp(-2)))])
@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_most_intervals_hold_with_few_customers_a_group(intervals, agg, truth):
    """The average and the sum over 40 countries of their aov, a Poisson(2) number of customers each, many with one or none: 50
    expected in each country with any. Before step 24 the sum's held it in 56 % of these runs by the delta method and in 51 % by the
    bootstrap, the average's in 61 and 89 %; now 95 and 94, 93 and 89 % (the last is below its level: the design says so)."""
    con = _runs({f"C{n}": 2 for n in range(40)})
    assert 0.88 <= _held(con, {"agg": agg, "of": "aov", "per": "country"}, intervals, truth) <= 0.98


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_the_counts_of_the_groups_hold_the_expected_number(intervals):
    """40 countries of a Poisson(2) number of customers each: 40 (1 - exp(-2)) = 34.6 expected to have any. The interval
    from the customers alone in their country holds it at least as often as its level (V is above the variance: a group of
    two customers is counted safe)."""
    con = _runs({f"C{n}": 2 for n in range(40)})
    assert 0.94 <= _held(con, {"agg": "count", "of": "revenue", "per": "country"}, intervals, 40 * (1 - math.exp(-2))) <= 1


@pytest.mark.parametrize("intervals", [True, {"bootstrap": R}])
def test_a_sample_of_the_customers_is_the_shop_of_the_sampled(con, intervals):
    """`sample: 0.5`: the same numbers and intervals as asked of a shop where only the sampled customers are (those whose
    key's md5 begins below 0.5 of its range), a total of money twice as large; the groups' aggregates and a measure of
    another anchor."""
    small = duckdb.connect()
    small.execute(DATA)
    for table in ("customers", "orders"):
        small.execute(f"DELETE FROM {table} WHERE customer_id IS NULL OR substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) >= '80000000'")
    asked = {"typical_aov": 1, "mean_day": 2, "revenue@anchor(signup)@D30": 2, "aov@anchor(signup)@D30": 1}
    if intervals is not True:
        asked |= {"all_aov": 1, "country_medians": 1}
    define = {**GROUPS, "mean_day": {"agg": "avg", "of": "revenue", "per": ["country", "day"]}}
    request = {"measures": list(asked), "by": ["month"], **PERIOD, "define": define, "intervals": intervals}
    engine, n = shop_engine("duckdb"), len(asked)
    got = con.execute(engine.compile({**request, "sample": 0.5}).sql).fetchall()
    want = small.execute(engine.compile(request).sql).fetchall()
    assert len(got) == len(want) == 3
    times = [*asked.values(), *(k for k in asked.values() for _ in range(2))]
    for row, plain in zip(got, want):
        assert list(row[1:1 + 3 * n]) == [None if x is None else pytest.approx(x * k, rel=1e-9) for x, k in zip(plain[1:], times)], row[0]
        ends = list(zip(row[1:], row[1 + n::2], row[2 + n::2]))
        if intervals is not True and row[0].month == 1:        # half of January's countries: fewer than 16 customers each
            assert ends.pop()[1:] == (None, None)
        assert all(lo < value < hi for value, lo, hi in ends)


@pytest.mark.parametrize("above, plain", [(-1, None), (1e12, 0.5)])
def test_a_sample_that_keeps_every_customer_or_none_whole_is_the_shop_or_the_plain_sample(con, above, plain):
    """`sample: {fraction, whole}`: with every customer of a revenue kept whole the values and the intervals of the whole shop,
    with none those of the plain sample, of what an inner statement counts too (its units weigh by their own stratum)."""
    asked = ["typical_aov", "all_aov", "revenue@anchor(signup)@D30", "aov@anchor(signup)@D30"]
    request = {"measures": asked, "by": ["month"], **PERIOD, "period": ["2026-01-01", "2026-04-30"], "define": GROUPS, "intervals": True}      # who buys later is large too
    engine = shop_engine("duckdb")
    got = con.execute(engine.compile({**request, "sample": {"fraction": 0.5, "whole": {"measure": "revenue", "above_value": above}}}).sql).fetchall()
    want = con.execute(engine.compile({**request, **({"sample": plain} if plain else {})}).sql).fetchall()
    assert len(got) == len(want) == 4 and None not in want[0][:13]
    assert [r[:13] for r in got] == [(r[0], *(None if x is None else pytest.approx(x, rel=1e-9) for x in r[1:13])) for r in want]


def test_what_an_inner_statement_cannot_give_is_said(con):
    """The reason of the inner statement goes into the note: a formula without a slope per group, and the count of the groups of a
    share (its whole reads other rows than the group's)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"a": {"agg": "avg", "of": "median_order", "per": "country"}, "part": {"expr": "revenue / revenue@total"},
                        "b": {"agg": "count", "of": "part", "per": "country"}}
    c = Engine(build(raw), con=con).compile({"measures": ["a", "b", "weakest_country@anchor(signup)@D30"], "by": ["month"], **PERIOD, "intervals": True})
    noise = next(n for n in c.notes if n.code == "NOISE")
    assert "a: no interval (a nested measure per country: a quantile or a standard deviation; the bootstrap gives one" in noise
    assert "b: no interval (a nested measure per country: the count of the groups of a measure that reads other rows than the group's)" in noise
    assert "weakest_country@anchor(signup)@D30: no interval (a measure of another anchor: a nested measure per country: the bootstrap is not " in noise


@pytest.mark.parametrize("measure, intervals", [("typical_aov", True), ("groups", True), ("revenue@anchor(signup)@D30", True), ("typical_aov", {"bootstrap": R}),
                                                ("all_aov", {"bootstrap": R}), ("median_order@no_whales", {"bootstrap": R})])
def test_a_differences_start_and_end_have_their_requests_intervals(con, measure, intervals):
    """A difference between all orders and a channel's: its start's and its end's interval are the two requests' own (the
    normal ones, which a difference does not keep above 0), and each part and the difference have one."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= GROUPS
    engine = Engine(build(raw), con=con)
    start = {"measures": [measure], **PERIOD, "intervals": intervals}
    end = {**start, "filters": {"channel": ["organic"]}}
    rows = engine.difference(start, end).rows
    assert all(None not in r[-2:] and r[-2] <= r[-1] for r in rows)
    for row, request in ((rows[0], start), (rows[-2], end)):
        value, lo, hi = engine.run({**request}).rows[0]
        assert row[2] == pytest.approx(value) and row[-1] == pytest.approx(hi), measure
        assert row[-2] == pytest.approx(lo) or lo == 0 > row[-2], measure
