"""Invariants: checks generated from the model, with no SQL written by hand. Each must hold on the shop on every
backend, and each must catch an engine (or data) made wrong on purpose."""
from __future__ import annotations

import warnings
from dataclasses import replace

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL
from sqlglot import exp

from maratus import Engine, QueryError, build
from maratus import sqltree as t
from maratus.__main__ import main
from maratus.builder import _Builder
from maratus.invariants import invariants
from maratus.model import GRAINS

AS_OF = {"as_of": "2026-06-30"}


def test_the_invariants_of_the_shop_model_hold_on_every_database(backend, con):
    db = {"duckdb": con}.get(backend.name) or getattr(backend.other, "con", None) or backend.other.client
    report = Engine.from_file(MODEL, dialect=backend.name).invariants(db, AS_OF)
    refused = [o for o in report.outcomes if o.problems and all("QUERY_HAS_TOO_MANY_STAGES" in p for p in o.problems)]
    if refused:                         # Trino's limit of 150 stages (its server's setting), said in the warnings of the run
        assert backend.name == "trino", str(report)
        warnings.warn(f"trino refused {len(refused)} of {len(report.outcomes)} invariants: too many stages", stacklevel=1)
    assert all(o.ok for o in report.outcomes if o not in refused), str(report)
    names = [o.name for o in report.outcomes]
    for name in ("total = groups by country", "total = groups by visit_orders", "total = groups by stage_month", "month = sum of day",
                 "cohort_month = sum of cohort_day", "life_week = sum of life_day", "month = last(1, month) by month", "formulas", "formula @paid", "formula @no_whales", "formula @D7"):
        assert name in names, names
    assert not any("cohort_month" in n or "life_" in n for n in names if n.startswith("total"))   # not partitions: no cohort before the anchor
    rows = {o.name: o.rows for o in report.outcomes}
    held = {o.name for o in report.outcomes if o not in refused}
    assert rows["life_week = sum of life_day"] > 20 or "life_week = sum of life_day" not in held
    assert rows["formulas"] == 8 or "formulas" not in held


@pytest.fixture(scope="module")
def zero_tip(backend):
    """(database, model table -> name to read): the shop with one tip of 0.00 in January, where no other order has a tip."""
    from conftest import Backend
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("UPDATE orders SET tip = 0 WHERE order_id = 159")       # 2 January; 3 and 4 January have orders without a tip
    if backend.other is None:
        yield c, {}
    else:
        c.execute("CREATE TABLE zt_orders AS SELECT * FROM orders")
        tables = Backend(backend.name, c, backend.other).load(["orders"], prefix="zt_")
        yield getattr(backend.other, "con", None) or backend.other.client, tables
    c.close()


def test_a_true_0_among_empty_days_adds_up_to_0_not_empty(backend, zero_tip):
    """a week of one line of 0.00 and lines with no value is 0.00, as the engine says; the check
    added the days to 0 and, since some day was empty, expected empty. It now counts the days' rows with a value."""
    db, tables = zero_tip
    engine = Engine.from_file(MODEL, tables=tables, dialect=backend.name)
    days = engine.run({"measures": ["tips"], "by": ["day"], "period": ["2026-01-01", "2026-01-04"], **AS_OF}, db).rows
    assert [v for _, v in days] == [0, 0, None, None]             # 1 January: no orders; 2 January: 0.00; 3, 4: no tip
    assert engine.run({"measures": ["tips"], "by": ["month"], "period": ["2026-01-01", "2026-01-31"], **AS_OF}, db).rows[0][1] == 0
    report = engine.invariants(db, AS_OF, only="sum of day")
    assert report.ok and {"week = sum of day", "month = sum of day"} <= {o.name for o in report.outcomes}, str(report)


def _engine(c) -> Engine:
    return Engine.from_file(MODEL, con=c)


def _wrong(engine: Engine, change):
    """invariants of an engine whose compile changes some requests first."""
    def compile_(q: dict):
        q = dict(q)
        change(q)
        return engine.compile(q)
    return lambda only: invariants(engine.model, compile_, engine._rows, engine.dialect.finish, AS_OF, only)


def test_a_duplicated_key_in_a_dimension_table_breaks_total_equals_groups():
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("INSERT INTO campaigns SELECT * FROM campaigns WHERE campaign_id = (SELECT min(campaign_id) FROM campaigns)")
    assert _engine(c).invariants(request=AS_OF, only="total = groups by channel").ok         # its profile knows of the copy: read one row per key
    report = Engine.from_file(MODEL, con=c, check_keys=False).invariants(request=AS_OF, only="total = groups by")
    bad = {o.name: o for o in report.outcomes if not o.ok}
    assert set(bad) == {f"total = groups by {d}" for d in ("channel", "acq_channel", "agency", "acq_agency")}, str(report)   # and behind it
    assert any(p.startswith("revenue: the groups add up to ") for p in bad["total = groups by channel"].problems)
    assert "DIFFERS total = groups by channel" in str(report)


def test_a_modifier_lost_on_a_derived_measure_breaks_its_formula(con):
    def lose(q):
        if q.get("by") == ["month"] and any(m.startswith("arpu@") for m in q["measures"]):
            q["measures"] = [m.replace("arpu@de", "arpu") for m in q["measures"]]
    report = _wrong(_engine(con), lose)("formula")
    bad = [o for o in report.outcomes if not o.ok]
    assert [o.name for o in bad] == ["formula @de"] and all(p.startswith("row (2026-0") for p in bad[0].problems), str(report)


def test_the_guard_is_counted_in_the_formula_s_context(con):
    """A guard that fails in some months (buyers >= 20 nearly never does by month): with it ignored on one side they differ."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["arppu"]["guard"] = "buyers >= 150"
    engine = Engine(build(raw), con=con)
    assert engine.invariants(request=AS_OF, only="formula @paid").ok
    values = engine.run({"measures": ["arppu@paid"], "by": ["month"], **AS_OF}).rows
    assert any(v is None for _, v in values) and any(v is not None for _, v in values)

    def off(q):
        if q.get("by") == ["month"] and "arppu@paid" in q["measures"]:
            q["guards"] = False
    problems = _wrong(engine, off)("formula @paid").outcomes[0].problems
    assert problems and all(p.startswith("row (2026-0") and ", by hand (" in p for p in problems), problems


def test_a_month_that_is_not_the_sum_of_its_days_is_caught(con):
    def cut(q):
        if q.get("by") == ["month"]:
            q["period"] = ["2025-11-23", "2026-07-31"]       # 22 November: the first sign-up
    problems = _wrong(_engine(con), cut)("month = sum of day").outcomes[0].problems
    # July is no problem: the cut period reaches past as_of (30 June), so a count without rows is empty there, and the days,
    # asked without a period, have no rows there (one rule since 11 Dec 2026; before, the days were 0 and July a second
    # problem; since 16 Dec 2026 the starts and ends of rows of intervals after as_of are not counted either)
    assert len(problems) == 1 and problems[0].startswith("row (2025-11-01): engine ("), problems


def test_steps_of_life_are_lived_through_by_the_dates_not_by_the_engine_s_word(con):
    def early(q):
        if q.get("by") == ["cohort_month", "life_week"]:
            q["as_of"] = "2026-05-31"
    problems = _wrong(_engine(con), early)("life_week").outcomes[0].problems
    assert problems and all(p.startswith("missing row (") for p in problems), problems


def test_a_window_of_a_month_that_reaches_into_the_month_before_is_caught(con, monkeypatch):
    """The rule before 5 Dec 2026: the end moved a month back, plus a day; 28 February then starts on 29 January."""
    engine = _engine(con)
    assert engine.invariants(request=AS_OF, only="last(1").ok
    monkeypatch.setattr(_Builder, "last_start_t", lambda self, end, n, unit: self.d.shift_t(self.d.shift_t(end, -n, unit), 1, "day"))
    monkeypatch.setattr(_Builder, "step_day_t", lambda self, i, cal: t.col("__t", "r", quoted=False))     # by days: rows of whole months never meet that day
    bad = {o.name: o.problems for o in engine.invariants(request=AS_OF, only="last(1").outcomes if not o.ok}
    assert set(bad) == {"month = last(1, month) by month", "quarter = last(1, quarter) by quarter",
                        "fiscal_quarter = last(1, fiscal_quarter) by fiscal_quarter"}, bad      # the shop's fiscal quarters are months too
    # no order on 31 May, a subscription that ends there
    assert [p[:16] for p in bad["month = last(1, month) by month"]] == ["row (2026-02-01)", "row (2026-04-01)", "row (2026-06-01)"]


def test_a_modifier_no_measure_can_be_asked_with_is_a_problem(con):
    """As a filter modifier written as a mapping was before 5 Dec 2026: it loaded, and every request with it was refused."""
    engine = _engine(con)

    def compile_(q: dict):
        if any(m.endswith("@de") or "@de@" in m for m in q["measures"]):
            raise QueryError("unsupported filter value")
        return engine.compile(q)
    report = invariants(engine.model, compile_, engine._rows, engine.dialect.finish, AS_OF, "formula @de")
    assert [o.problems for o in report.outcomes] == [("no measure of the model can be asked with @de: unsupported filter value",)], str(report)


def test_the_command_line_runs_the_invariants(tmp_path, capsys, monkeypatch):
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    assert main(["invariants", str(MODEL), str(db), "--request", '{"as_of": "2026-06-30"}', "--only", "sum of"]) == 0
    out = capsys.readouterr().out.splitlines()
    # the cohort and life ones twice (by first order, by sign-up); the periods of the shop's fiscal year and retail calendar too
    assert out[0].startswith("ok      week = sum of day") and len(out) == 38, out
    assert any(line.startswith("ok      life_month = sum of life_day (anchor signup)") for line in out), out
    monkeypatch.setattr(_Builder, "last_start_t", lambda self, end, n, unit: self.d.shift_t(self.d.shift_t(end, -n - 1, unit), 1, "day"))     # a month too long
    assert main(["invariants", str(MODEL), str(db), "--request", '{"as_of": "2026-06-30"}', "--only", "month = last(1, month) by month"]) == 1
    assert "DIFFERS month = last(1, month) by month" in capsys.readouterr().out


def test_an_end_on_the_last_day_held_breaks_opening_plus_flows_equals_closing(con, monkeypatch):
    """The rule before 6 Dec 2026 (OULAD, a bank): a row ended on the last day it touched, not on the day of `to`, so
    opening + starts - ends was not the closing. The check counts all the rows of each fact of intervals, by day and month."""
    engine = _engine(con)
    report = engine.invariants(request=AS_OF, only="opening")
    assert report.ok and [o.name for o in report.outcomes] == [f"opening + starts - ends = closing of {f} by {g}"
                                                             for f in ("subscriptions", "tickets", "wallet", "rates", "prices") for g in ("day", "month")], str(report)
    assert all(o.rows > 5 for o in report.outcomes)
    end_cte = _Builder.end_cte_t

    def last_day(self, f, dims, columns):
        cte = end_cte(self, f, dims, columns)
        for name in cte.find_all(exp.Identifier):
            if name.this == "__eve":
                name.set("this", "__last")
        return cte
    monkeypatch.setattr(_Builder, "end_cte_t", last_day)
    bad = {o.name: o.problems for o in engine.invariants(request=AS_OF, only="opening").outcomes if not o.ok}
    assert "opening + starts - ends = closing of tickets by day" in bad, bad
    assert all(" + starts " in p and ", closing " in p for ps in bad.values() for p in ps)


def test_the_invariants_of_a_big_model_can_be_cut_to_some_measures_and_a_sample_of_dimensions(tmp_path, capsys, con):
    """63 additive measures by 136 dimensions did not finish in 30 minutes. `measures` asks only
    these; `sample` asks "total = groups" by a few of the model's dimensions, spread over them (every calendar grain too);
    `only` takes several texts."""
    engine = _engine(con)
    dims = list(engine.model.dimensions)
    report = engine.invariants(request=AS_OF, only=["total = groups by", "month = sum of day"], measures=["revenue", "orders"], sample=3)
    names = [o.name for o in report.outcomes]
    picked = [n.removeprefix("total = groups by ") for n in names if n.startswith("total = groups by ")]
    assert report.ok and picked[:3] == [dims[0], dims[len(dims) // 3], dims[2 * len(dims) // 3]] and "month" in picked[3:], names
    assert "month = sum of day" in names and not any("formula" in n or "last(1" in n for n in names)
    m = engine.model                   # a sampled dimension orders cannot reach has no rows (session_carts, of the events)
    unreached = {f"total = groups by {d}" for d in dims if not m.reachable(m.facts["orders"], m.dimensions[d])}
    assert all(o.rows > 0 for o in report.outcomes if o.name not in unreached)
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    assert main(["invariants", str(MODEL), str(db), "--request", '{"as_of": "2026-06-30"}', "--measures", "revenue,orders", "--sample", "2",
                 "--only", "total = groups by, month = last(1, month)"]) == 0
    out = capsys.readouterr().out.splitlines()
    units = Engine.from_file(MODEL).model.calendar.units
    assert len(out) == 2 + len(units) * 2 + len(GRAINS) + 1, out     # two dimensions, the calendar (the shop's fiscal and retail periods too), the stages, the lifecycles, one window
    assert main(["invariants", str(MODEL), str(db), "--measures", "nope"]) == 2
    assert "unknown measure 'nope'" in capsys.readouterr().err


def test_a_share_of_all_that_does_not_add_up_to_1_is_caught(con):
    """The share of all by a dimension (`m / m@total(d)`) adds up to 1 over the groups; an `@total` lost on the way makes
    each share 1."""
    def lose(q):
        for k, f in (q.get("formulas") or {}).items():
            q["formulas"] = {**q["formulas"], k: f.replace("@total(channel)", "")}
    engine = _engine(con)
    assert engine.invariants(request=AS_OF, only="share of all = 1 by channel").ok
    bad = _wrong(engine, lose)("share of all = 1 by channel").outcomes[0].problems
    assert bad and bad[0] == "revenue: the shares of all by channel add up to 2, not 1", bad


def test_a_count_in_seven_days_above_the_count_in_thirty_is_caught(con):
    def shorter(q):
        q["measures"] = [m.replace("@D30", "@D3") for m in q["measures"]]
    engine = _engine(con)
    report = engine.invariants(request=AS_OF, only="D7 <= D30")
    assert report.ok and report.outcomes[0].rows > 3, str(report)
    bad = _wrong(engine, shorter)("D7 <= D30").outcomes[0].problems
    assert bad and all(" > @D30 " in p for p in bad) and any(p.startswith("orders: row (") for p in bad), bad


def test_a_cohort_month_lived_in_part_is_not_compared_for_d7_and_d30(con):
    """As of 5 March, February's @D30 counts its cohorts up to 4 February (122 orders) and its @D7 those up to
    26 February (522): other cohorts, not a shorter window above a longer one. Only January has lived 30 days whole."""
    engine = _engine(con)
    asked = engine.run({"measures": ["orders@D7", "orders@D30"], "by": ["cohort_month"], "as_of": "2026-03-05", "min_group": False}).rows
    assert any(d7 > d30 for _, d7, d30 in asked if d30 is not None), asked            # the data holds the trap
    report = engine.invariants(request={"as_of": "2026-03-05"}, only="D7 <= D30", measures=["orders"])
    assert report.ok and report.outcomes[0].rows == 1, str(report)


CUT = {"measures": ["revenue", "aov@paid"], "by": ["month"], "as_of": "2026-02-10"}       # as_of inside February


def _renamed(engine: Engine, ref: str, formula: str):
    """invariants of an engine that counts the reference `ref` as `formula` (its column keeps the name)."""
    def compile_(q: dict):
        if ref not in q["measures"]:
            return engine.compile(q)
        c = engine.compile({**q, "measures": ["wrong" if m == ref else m for m in q["measures"]], "formulas": {**(q.get("formulas") or {}), "wrong": formula}})
        return replace(c, columns=tuple(ref if n == "wrong" else n for n in c.columns))
    return lambda only: invariants(engine.model, compile_, engine._rows, engine.dialect.finish, CUT, only)


def test_a_comparison_whose_sides_count_other_days_is_caught(con):
    """`m@delta(-1, U)` is `m - m@shift(-1, U)` in every row, also in the month `as_of` cuts (16 Dec 2026: the
    current side of `@delta` was read up to as_of, a plain measure was not). A current side over other days is caught."""
    engine = _engine(con)
    report = engine.invariants(request=CUT, only="a comparison")
    assert report.ok and report.outcomes[0].rows == 4, str(report)           # two measures, January and February
    bad = _renamed(engine, "revenue@delta(-1, month)", "revenue@before(2026-02-06) - revenue@shift(-1, month)")("a comparison").outcomes[0].problems
    assert len(bad) == 1 and bad[0].startswith("revenue@delta(-1, month): row (2026-02-01): ") \
        and "but revenue - revenue@shift(-1, month) is " in bad[0], bad


def test_a_share_that_is_not_the_part_over_the_whole_is_caught(con):
    """`m@share(x)` is `m@x / m` in every row."""
    engine = _engine(con)
    report = engine.invariants(request=CUT, only="a share")
    assert report.ok and report.outcomes[0].rows == 2, str(report)
    bad = _renamed(engine, "aov@share(paid)", "aov@paid / aov@de")("a share").outcomes[0].problems
    assert len(bad) == 2 and all(p.startswith("aov@share(paid): row (2026-0") and "but aov@paid / aov is " in p for p in bad), bad
