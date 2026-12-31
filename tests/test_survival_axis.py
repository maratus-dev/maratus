"""survival(x) and projected(x) along a second time axis (docs/design/survival.md, "Along a second time axis"): hours, days
and weeks since the entity's anchor by a key of `entity.axes`. The triangle, its lived cells, the shares and the product are
computed here in Python from the raw rows; the shop's sign-ups by week since the sign-up are also those of its weeks of life."""
from __future__ import annotations

import datetime as dt
import math
from collections import Counter

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, QueryError, build

D0 = dt.datetime(2026, 1, 5)
SMALL = """
name: trials
tables:
  people: {key: pid}
entity: {table: people, key: pid, anchor: began, anchors: {began: began, met: met}, axes: {trial: {since: began, units: [hour, day, week]}, met: {since: met, units: [day]}}}
facts:
  opened: {table: opened, date: opened_at, entity: pid}
  people: {table: people, date: began, entity: pid}
measures:
  opens: {fact: opened, agg: count}
  paid: {fact: opened, agg: sum, expr: amount}
  started: {fact: people, agg: count}
"""


def small(con, backend, people: list[tuple], opened: list[tuple], prefix: str, model: str = SMALL) -> Engine:
    con.execute(f"CREATE OR REPLACE TABLE {prefix}people (pid INTEGER, began TIMESTAMP, met TIMESTAMP)")
    con.execute(f"CREATE OR REPLACE TABLE {prefix}opened (pid INTEGER, opened_at TIMESTAMP, amount DOUBLE)")
    con.executemany(f"INSERT INTO {prefix}people VALUES (?, ?, ?)", people)
    con.executemany(f"INSERT INTO {prefix}opened VALUES (?, ?, ?)", opened)
    names = backend.load(["people", "opened"], prefix=prefix) or {"people": f"{prefix}people", "opened": f"{prefix}opened"}
    return Engine(build(yaml.safe_load(model)), names, dialect=backend.name)


def curves(cells: dict[tuple, float], lived, cohorts: list, steps: range) -> tuple[dict, dict]:
    """The curve per step (from 1 at the first) and x per cell with the cells not lived estimated: every cell of `cohorts` x
    `steps` without a row 0 where lived, the share of a step the sum of x over the sum of x a step before, over the cohorts
    that have lived it; 0 once a share or the value itself is 0."""
    x = {(c, k): cells.get((c, k), 0.0) for c in cohorts for k in steps if lived(c, k)}
    curve, value, share = {}, 1.0, {}
    for k in steps:
        kept = [c for c in cohorts if (c, k) in x]
        before = sum(x[(c, k - 1)] if k > steps[0] else x[(c, k)] for c in kept)
        share[k] = sum(x[(c, k)] for c in kept) / before if kept and before else None
        value = 0.0 if value == 0 or share[k] == 0 else None if value is None or share[k] is None else value * share[k]
        curve[k] = value
    out = dict(x)
    for c in cohorts:
        for k in steps:
            if (c, k) not in x:
                f, before = share[k], out.get((c, k - 1))
                out[(c, k)] = 0.0 if before == 0 or before is not None and f == 0 else None if f is None or before is None else before * f
    return curve, out


def same(a, b) -> bool:
    return a is None and b is None or a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def test_hours_since_the_start_by_hand(con, backend):
    """Three days of starts and what they open by the hour since each one's own start, as of the night after the third. The
    first day's people have lived 48 hours whole (24 times the two days after it), the second's 24, the third's none: at
    noon nobody knows the third day's hour 0 yet in full. An hour nobody opens anything in is a 0, not a missing row; an
    opening ten minutes before the start, on its day, is hour -1; one the day before belongs to no cohort and is in no row."""
    people = [(1, D0 + dt.timedelta(hours=9), None), (2, D0 + dt.timedelta(hours=15), None), (3, D0 + dt.timedelta(days=1, hours=20), None),
              (4, D0 + dt.timedelta(days=1, hours=8), None), (5, D0 + dt.timedelta(days=2, hours=12), None), (6, None, None)]
    began = {p: b for p, b, _ in people}
    hours = {1: [-1, 0, 0, 1, 2, 24, 30, 47], 2: [-1, 0, 1, 1, 2, 25], 3: [-1, 0, 1, 2, 2, 3, 23], 4: [0, 0, 1, 2, 23], 5: [0, 1, 5]}
    opened = [(p, began[p] + dt.timedelta(hours=h, minutes=50), 1.5 * (h + 2)) for p, hs in hours.items() for h in hs]
    opened += [(1, D0 - dt.timedelta(hours=7), 5.0), (6, D0, 7.0)]
    engine = small(con, backend, people, opened, "sax_")
    c = engine.compile({"formulas": {"s": "survival(opens)", "p": "projected(running(paid))"}, "measures": ["opens", "s", "p"],
                        "by": ["cohort_day", "trial_hour"], "as_of": str((D0 + dt.timedelta(days=2)).date())})
    got = {(r[0], r[1]): r[2:] for r in backend.query(c.sql)}
    days = [(D0 + dt.timedelta(days=n)).date() for n in range(3)]
    counts: Counter = Counter()
    for p, hs in hours.items():
        counts.update((began[p].date(), h) for h in hs)
    lived = lambda day, k: k + 1 <= 24 * (days[2] - day).days
    steps = range(-1, 48)
    curve, _ = curves(counts, lived, days, steps)
    total: dict[tuple, float] = {}
    for day in days:
        value = 0.0
        for k in steps:
            value += sum(1.5 * (h + 2) for p, hs in hours.items() if began[p].date() == day for h in hs if h == k)
            total[(day, k)] = value
    _, estimates = curves(total, lived, days, steps)
    for day in days:
        for k in steps:
            if (day, k) not in got:          # a day that has not lived its first hour has no cells but those with rows
                assert day == days[2] and not counts[(day, k)]
                continue
            opens, s, p, estimate = got[(day, k)]
            assert bool(estimate) == (not lived(day, k)) and opens == (None if estimate else counts[(day, k)]), (day, k)
            assert same(s, curve[k]) or (estimate and s is None and curve[k] is None), (day, k, s, curve[k])
            assert same(p, estimates[(day, k)] if day != days[2] else None), (day, k, p)              # the third day: nothing lived to grow from
    assert curve[2] == pytest.approx(got[(days[0], 2)][1]) and 0 < curve[2] != 1
    assert set(got) <= {(d, k) for d in days for k in steps}


def shop(con, backend=None) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["entity"]["anchors"]["signed"] = "signup_at"
    return Engine(build(raw), backend.tables if backend else None, dialect=backend.name if backend else "duckdb", con=None if backend else con)


WEEKS = {"formulas": {"s": "survival(buyers)", "lo": "survival_low(buyers, signed_up@total({k}), 0.9)", "p": "projected(running(revenue), tail, 2)",
                      "hi": "projected_high(running(revenue), tail, 2)", "m": "survival(subscribers)"},
         "measures": ["buyers", "s", "lo", "p", "hi", "m"], "by": ["cohort_month", "{k}"], "as_of": "2026-03-20", "anchor": "signed"}


def asked(key: str, **more) -> dict:
    return {**WEEKS, "formulas": {n: f.replace("{k}", key) for n, f in WEEKS["formulas"].items()}, "by": ["cohort_month", key], **more}


@pytest.mark.parametrize("unit", ["week", "day"])
def test_the_shop_by_steps_since_the_sign_up_are_its_steps_of_life(con, unit):
    """With the lives counted from the sign-up, step k since it is step k of life: the same buyers, curves,
    bands and estimates, a tail and a state (the subscribers at the end of each step) among them, in every cell of the life's."""
    engine = shop(con)
    axis = {(r[0], r[1]): r[2:] for r in engine.run(asked(f"account_{unit}")).rows}
    life = {(r[0], r[1]): r[2:] for r in engine.run(asked(f"life_{unit}")).rows}
    top = max(k for _, k in life) - 2                       # the steps of life found: a step a part of a cohort has lived is a row of the axis only
    cells = {c: v for c, v in life.items() if c[1] <= top}
    assert len(cells) > 30
    for (month, k), v in cells.items():
        assert all(same(x, y) if not isinstance(x, bool) else x == y for x, y in zip(axis[(month, k)], v)), (month, k)


def test_the_curve_of_the_shop_by_hand(con):
    """Buyers by week since the sign-up and sign-up month from the raw orders: the curve and the estimates of the cells the
    month's last day has not lived."""
    as_of = dt.date(2026, 3, 20)
    rows = con.execute("SELECT date_trunc('month', c.signup_at)::DATE, date_diff('day', c.signup_at::DATE, o.order_date) // 7, count(DISTINCT o.customer_id) "
                       "FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date >= c.signup_at::DATE AND o.order_date <= ? GROUP BY 1, 2", [as_of]).fetchall()
    cells = {(m, k): n for m, k, n in rows}
    months, top = sorted({m for m, _ in cells}), max(k for _, k in cells)
    last = lambda m: min((m.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1), as_of)
    lived = lambda m, k: last(m) + dt.timedelta(days=7 * k + 6) <= as_of
    curve, estimates = curves(cells, lived, months, range(top + 1))
    got = shop(con).run({"formulas": {"s": "survival(buyers)", "p": "projected(buyers)"}, "measures": ["s", "p"], "by": ["cohort_month", "account_week"],
                         "as_of": str(as_of), "anchor": "signed"}).rows
    of = {(r[0], r[1]): r[2:] for r in got if r[0] is not None}
    young = [m for m in months if not lived(m, 0)]
    assert young == [dt.date(2026, 3, 1)] and any(r[4] for r in got)
    for m in months:
        for k in range(top + 1):
            if m not in young:
                assert same(of[(m, k)][0], curve[k]) and same(of[(m, k)][1], estimates[(m, k)]) and bool(of[(m, k)][2]) == (not lived(m, k)), (m, k)


def test_a_filter_on_the_axis_keeps_its_steps(con):
    """Weeks 1 to 3 since the sign-up: only their rows, and a curve that starts at week 1."""
    engine = shop(con)
    q = {"formulas": {"s": "survival(buyers)"}, "measures": ["buyers", "s"], "by": ["cohort_month", "account_week"], "as_of": "2026-03-20", "anchor": "signed"}
    all_, cut = engine.run(q).rows, engine.run({**q, "filters": {"account_week": {"between": [1, 3]}}}).rows
    whole, part = {(r[0], r[1]): r[2:] for r in all_}, {(r[0], r[1]): r[2:] for r in cut}
    assert {k for _, k in part} == {1, 2, 3}
    oldest = min(m for m, _ in part)
    assert part[(oldest, 1)][1] == 1 and all(part[(oldest, k)][0] == whole[(oldest, k)][0] for k in (1, 2, 3))


def test_a_total_and_a_fact_whose_data_ends_earlier(con, backend):
    """The totals of a projection along an axis add up its cells; a fact with a watermark two days before as_of has lived
    fewer cells, and only its own values are estimated there."""
    people = [(i, D0 + dt.timedelta(days=i // 3, hours=i), None) for i in range(12)]
    opened = [(p, b + dt.timedelta(days=k, minutes=1), 10.0 / (k + 1)) for p, b, _ in people for k in range(9) if (p + k) % 4]
    model = SMALL.replace("opened: {table: opened, date: opened_at, entity: pid}", "opened: {table: opened, date: opened_at, entity: pid, watermark: \"max(DATE '2026-01-11')\"}")
    engine = small(con, backend, people, opened, "saw_", model)
    c = engine.compile({"formulas": {"p": "projected(paid)"}, "measures": ["p"], "by": ["cohort_day", "trial_day"], "as_of": "2026-01-13", "totals": True})
    got = backend.query(c.sql)
    cells = [r for r in got if not r[-1]]
    mark = dt.date(2026, 1, 11)
    assert all(bool(r[3]) == (r[0] + dt.timedelta(days=r[1]) > mark) for r in cells) and any(r[3] for r in cells)
    of: dict[tuple, float] = {}
    for p, at, amount in opened:
        if at.date() <= mark:
            key = (people[p][1].date(), (at.date() - people[p][1].date()).days)
            of[key] = of.get(key, 0.0) + amount
    days = sorted({b.date() for _, b, _ in people})
    _, estimates = curves(of, lambda d, k: d + dt.timedelta(days=k) <= mark, days, range(max(r[1] for r in cells) + 1))
    assert all(same(r[2], estimates[(r[0], r[1])]) for r in cells)
    empty = any(r[2] is None for r in cells)
    assert got[-1][-1] and (got[-1][2] is None if empty else same(got[-1][2], sum(r[2] for r in cells)))


@pytest.mark.parametrize(("change", "words"), [
    ({"anchor": "signup"}, 'ask with "anchor": "signed"'),
    ({"period": ["2026-01-01", "2026-02-28"]}, "choose the cohorts with `cohort`"),
    ({"formulas": {"s": "survival(buyers@shift(-1, month))"}}, "a shift moves"),
    ({"formulas": {"s": "survival(buyers@before(2026-02-01))"}}, "cut its days"),
    ({"formulas": {"s": "projected(buyers@last(7, day))"}}, "a window over dates"),
    ({"by": ["cohort_month", "account_week", "account_day"]}, "one key of an axis"),
    ({"by": ["account_week"]}, "a cohort key"),
    ({"fill": False}, "without rows as 0"),
])
def test_refused(con, change, words):
    with pytest.raises(QueryError, match=words):
        shop(con).compile({"formulas": {"s": "survival(buyers)"}, "measures": ["s"], "by": ["cohort_month", "account_week"], "as_of": "2026-03-20",
                           "anchor": "signed", **change})


def test_the_model_is_told_to_name_the_anchor(engine):
    with pytest.raises(QueryError, match="name signup_at in the model's entity.anchors"):
        engine.compile({"formulas": {"s": "survival(buyers)"}, "measures": ["s"], "by": ["cohort_month", "account_week"], "as_of": "2026-03-20"})


def test_a_subtotal_that_adds_the_step_of_life_up_has_no_curve(con, backend):
    """The curve goes along the weeks of life for each day of another axis; the subtotals of that axis's days have no step of life left. Empty with a note there, as where a level
    keeps no axis; the whole request was refused, since the level's own statement looked for a curve along the day. One cohort, 3 opens in the week 0 of life and 1 in the week 1."""
    people = [(1, D0, D0 + dt.timedelta(days=1)), (2, D0, D0)]
    opened = [(1, D0 + dt.timedelta(days=n), 1.0) for n in (1, 2, 8)] + [(2, D0 + dt.timedelta(days=1), 1.0)]
    engine = small(con, backend, people, opened, "su_")
    q = {"measures": ["kept"], "formulas": {"kept": "survival(opens)"}, "by": ["cohort_day", "met_day", "life_week"], "as_of": "2026-03-31"}
    alone = {tuple(r[:3]): r[3] for r in backend.query(engine.compile(q).sql)}
    got = engine.compile({**q, "subtotals": True})
    rows = backend.query(got.sql)
    assert {tuple(r[:3]): r[3] for r in rows if not any(r[4:])} == alone and len(alone) > 2
    assert {r[3] for r in rows if any(r[4:])} == {None} and [n.code for n in got.notes].count("CALC_NOT_IN_TOTALS") >= 1
