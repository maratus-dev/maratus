"""The change of a ratio split into mix and rate inside a request: a nested measure with `agg: mix` or `agg: rate` over `x@delta(n, unit)`
(SEMANTICS section 5, docs/design/change.md, "The split in a request")."""
from __future__ import annotations

import datetime as dt
from fractions import Fraction as F

import duckdb
import pytest
from conftest import MODEL

from maratus import Engine, ModelError, QueryError, build
from maratus.compiler import compile_query

YEAR = {"period": ["2026-01-01", "2026-12-31"], "as_of": "2026-12-31"}
CHANGE = "pay@delta(-1, year)"
STAFF = {
    "name": "staff", "tables": {},
    "facts": {"staff": {"table": "staff", "date": "day"}},
    "dimensions": {"dept": {"table": "staff", "expr": "dept"}, "grade": {"table": "staff", "expr": "grade"}},
    "measures": {"people": {"fact": "staff", "agg": "count"}, "paid": {"fact": "staff", "agg": "sum", "expr": "pay"},
                 "top": {"fact": "staff", "agg": "max", "expr": "pay"}, "usual": {"fact": "staff", "agg": "avg", "expr": "pay"},
                 "grades": {"fact": "staff", "agg": "count_distinct", "expr": "grade"},
                 "pay": {"expr": "paid / nullif(people, 0)"}, "pay_shown": {"expr": "paid / nullif(people, 0)", "guard": "people >= 5"},
                 "pay_of_grades": {"expr": "paid / nullif(grades, 0)"},
                 "mix": {"agg": "mix", "of": CHANGE, "per": "grade"}, "rate": {"agg": "rate", "of": CHANGE, "per": "grade"}},
    "modifiers": {"juniors": {"filters": {"grade": [1, 2]}}, "no_top": {"trim": {"measure": "paid", "drop_largest": 1, "per": "grade"}}},
}
# (dept, grade): people and pay last year, people and pay this year. In A both grades got a rise and the average fell from 20 to 17.5; in B grade 2 left
# and one without a grade came (25 to 35); C is new
CELLS = {("A", 1): (2, 10, 6, 12), ("A", 2): (2, 30, 2, 34), ("B", 1): (3, 20, 3, 20), ("B", 2): (1, 40, 0, 0), ("B", None): (0, 0, 1, 80), ("C", 1): (0, 0, 2, 30)}


def engine() -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE staff (dept VARCHAR, grade BIGINT, day DATE, pay DECIMAL(12, 2))")
    for (dept, grade), (n0, p0, n1, p1) in CELLS.items():
        rows = [(dept, grade, dt.date(2025, 3, 1), p0)] * n0 + [(dept, grade, dt.date(2026, 3, 1), p1)] * n1
        con.executemany("INSERT INTO staff VALUES (?, ?, ?, ?)", rows)
    return Engine(build(STAFF), con=con)


def ask(**request) -> list[tuple]:
    return [tuple(round(float(v), 9) if isinstance(v, (int, float)) and not isinstance(v, bool) and v not in (1, 2) else v for v in r) for r in engine().run({**YEAR, **request}).rows]


def kitagawa(cells: dict) -> dict:
    """Each group's (mix, rate) from Kitagawa's two terms, the mix against the mean of the whole's two ratios; the groups of `cells` are the whole."""
    people = [sum(c[k] for c in cells.values()) for k in (0, 2)]
    mean = [F(sum(c[k] * c[k + 1] for c in cells.values()), n) for k, n in zip((0, 2), people)]
    out = {}
    for g, (n0, p0, n1, p1) in cells.items():
        s0, s1 = F(n0, people[0]), F(n1, people[1])
        p0, p1 = p0 if n0 else p1, p1 if n1 else p0
        out[g] = ((s1 - s0) * (F(p0 + p1, 2) - (mean[0] + mean[1]) / 2), (p1 - p0) * (s0 + s1) / 2)
    return out


def test_a_departments_change_is_its_mix_and_its_rate():
    """A by hand: shares 1/2, 1/2 -> 3/4, 1/4, the mean of 20 and 17.5 is 18.75. Rate 5/8 * 2 + 3/8 * 4 = 2.75; mix 1/4 * (11 - 18.75) - 1/4 * (32 - 18.75) = -5.25;
    together the fall of 2.5. The plausible wrong answer, the formula with @total(grade) read in the row, says rate -2.5 and mix 0: pay fell, where every
    grade had a rise. B: nobody's pay moved; -1/4 * (40 - 30) of the grade that left and 1/4 * (80 - 30) of the one without a grade: 10, not -2.5."""
    rows = ask(measures=[CHANGE, "mix", "rate"], by=["dept"])
    assert rows == [("A", -2.5, -5.25, 2.75), ("B", 10.0, 10.0, 0.0), ("C", None, None, None)]


def test_the_rows_by_the_groups_add_up_to_the_total():
    rows = ask(measures=[CHANGE, "mix", "rate"], by=["grade"], totals=True)
    grades = {g: tuple(sum(CELLS[k][j] for k in CELLS if k[1] == g) for j in (0, 2)) for g in (1, 2, None)}
    paid = {g: tuple(sum(CELLS[k][j] * CELLS[k][j + 1] for k in CELLS if k[1] == g) for j in (0, 2)) for g in grades}
    want = kitagawa({g: (n[0], F(paid[g][0], n[0] or 1), n[1], F(paid[g][1], n[1] or 1)) for g, n in grades.items()})
    for g, _, mix, rate, _ in rows[:-1]:
        assert (mix, rate) == pytest.approx(tuple(float(x) for x in want[g]))
    total = rows[-1]
    assert total[4] is True and total[2] + total[3] == pytest.approx(total[1])
    assert (total[2], total[3]) == pytest.approx((sum(r[2] for r in rows[:-1]), sum(r[3] for r in rows[:-1])))


def test_departments_and_grades_add_up_to_the_whole():
    """`per` both: a department's row is its people's part of the whole's change, and the rows add up to the total, C's too."""
    define = {k: {"agg": k, "of": CHANGE, "per": ["dept", "grade"]} for k in ("mix", "rate")}
    body = {**STAFF, "measures": {k: v for k, v in STAFF["measures"].items() if k not in define}}
    e = Engine(build(body), con=engine().con)
    want = kitagawa(CELLS)
    rows = e.run({**YEAR, "measures": [CHANGE, "mix", "rate"], "define": define, "by": ["dept"], "totals": True}).rows
    for dept, _, mix, rate, _ in rows[:-1]:
        assert (mix, rate) == pytest.approx(tuple(float(sum(want[k][j] for k in want if k[0] == dept)) for j in (0, 1)))
    assert rows[-1][2] + rows[-1][3] == pytest.approx(rows[-1][1]) and sum(r[2] + r[3] for r in rows[:-1]) == pytest.approx(rows[-1][1])


def test_it_is_mix_rate_of_the_engine():
    e = engine()
    for by, filters in (("grade", {}), ("grade", {"dept": ["B"]}), ("dept", {})):
        call = e.mix_rate({**YEAR, "measures": ["pay"], "filters": filters}, by, [-1, "year"])
        define = {f"{k}_of": {"agg": k, "of": CHANGE, "per": by} for k in ("mix", "rate")}
        rows = e.run({**YEAR, "measures": list(define), "define": define, "filters": filters, "by": [by], "totals": True}).rows
        at = [call.columns.index(c) for c in (by, "mix", "rate")]
        assert [r[:3] for r in rows] == [pytest.approx(tuple(r[j] for j in at)) for r in call.rows]


def test_its_interval_is_mix_rates(con):
    """The delta method of a nested measure over a formula, and that of the call, written apart: one number."""
    e, march = Engine.from_file(MODEL, con=con), {"period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01", "intervals": True}
    define = {k: {"agg": k, "of": "aov@delta(-1, month)", "per": "country"} for k in ("mix", "rate")}
    row = e.run({**march, "measures": ["mix", "rate"], "define": define}).rows[0]
    call = e.mix_rate({**march, "measures": ["aov"]}, "country")
    whole = dict(zip(call.columns, call.rows[-1], strict=True))
    assert row == pytest.approx([whole[c] for c in ("mix", "rate", "mix__low", "mix__high", "rate__low", "rate__high")])


def test_modifiers_filters_and_the_rest_apply():
    """A modifier and a filter are in both periods, groups and whole: juniors of B, 25 -> 20, are grade 1 alone now. `having`, `limit` with the rest."""
    [(change, mix, rate)] = ask(measures=[CHANGE + "@juniors", "mix@juniors", "rate@juniors"], filters={"dept": "B"})
    assert (change, mix + rate, rate) == pytest.approx((-5.0, -5.0, 0.0))
    notes = engine().run({**YEAR, "measures": ["mix"], "filters": {"grade": [1, 2]}}).notes          # its whole is under the filter as the change is
    assert "SHARE_OF_FILTERED" not in [n.code for n in notes]
    assert [r[0] for r in ask(measures=["mix"], by=["dept"], having={"mix": {"lt": 0}})] == ["A"]
    rows = ask(measures=["mix", "rate"], by=["grade"], limit=1, others=True, totals=True)
    assert sum(r[1] for r in rows[:-1]) == pytest.approx(rows[-1][1]) and rows[1][3] is True


def test_the_ratios_guard_hides_its_parts_where_it_hides_the_change():
    """People 5 or more in both periods: 4 people of A last year hide its change, so its parts."""
    define = {"part": {"agg": "mix", "of": "pay_shown@delta(-1, year)", "per": "grade"}}
    assert ask(measures=["pay_shown@delta(-1, year)", "part"], define=define, by=["dept"]) == [("A", None, None), ("B", None, None), ("C", None, None)]
    [(change, part)] = ask(measures=["pay_shown@delta(-1, year)", "part"], define=define)
    assert change is not None and part is not None


@pytest.mark.parametrize("entry, why", [
    ({"agg": "mix", "of": "pay", "per": "grade"}, "splits a change"),
    ({"agg": "mix", "of": "pay@relative_change(-1, year)", "per": "grade"}, "splits a change"),
    ({"agg": "rate", "of": "paid@delta(-1, year)", "per": "grade"}, "not a ratio"),
    ({"agg": "rate", "of": "usual@delta(-1, year)", "per": "grade"}, "write an average as a ratio of a sum and a count"),
    ({"agg": "mix", "of": "pay_of_grades@delta(-1, year)", "per": "dept"}, "distinct count, and one value of it may be in two groups of dept"),
    ({"agg": "mix", "of": "pay@no_top@delta(-1, year)", "per": "grade"}, "trimmed"),
    ({"agg": "mix", "of": CHANGE, "per": "month"}, "those of dimensions"),
])
def test_what_does_not_add_up_is_refused(entry, why):
    with pytest.raises(ModelError, match=why):
        build({**STAFF, "measures": {**STAFF["measures"], "part": entry}})
    with pytest.raises(QueryError, match=why):
        engine().compile({**YEAR, "measures": ["part"], "define": {"part": entry}})


def test_it_compiles_on_every_database():
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        sql = compile_query(build(STAFF), {**YEAR, "measures": [CHANGE, "mix", "rate"], "by": ["dept"], "totals": True}, dialect=dialect).sql
        assert "NULLIF" in sql.upper() or "= 0 THEN NULL" in sql, dialect


def cancelling(backend, con, more: float) -> list[tuple]:
    """(rate, its share, mix, its share) of two departments. In A three grades of ten people in both years: the mean pay rises by 0.3 and 0.6 and falls by 0.9
    (less `more`), each at a share of a third: rates of +0.1, +0.2 and -0.3 + more / 3; no share moves, so the mix is 0. B is alike, other pays, and `more` is 0."""
    con.execute("CREATE OR REPLACE TABLE cz_staff (dept VARCHAR, grade BIGINT, day DATE, pay DOUBLE)")
    for dept, usual, last in (("A", 1000.1, more), ("B", 700.7, 0)):
        for grade, rise in ((1, 0.3), (2, 0.6), (3, -0.9 + last)):
            for year, pay in ((2025, usual * grade), (2026, usual * grade + rise)):
                con.execute(f"INSERT INTO cz_staff SELECT '{dept}', {grade}, DATE '{year}-03-01', {pay!r}::DOUBLE FROM range(10)")
    tables = backend.load(["staff"], prefix="cz_") or {"staff": "cz_staff"}
    c = Engine(build(STAFF), tables, dialect=backend.name).compile({"measures": ["rate", "rate@share(grade)", "mix", "mix@share(grade)"], "by": ["dept"], **YEAR})
    return sorted(tuple(r) for r in backend.query(c.sql))


def test_parts_that_cancel_add_up_to_0_and_have_no_share(con, backend):
    assert cancelling(backend, con, 0.0) == [("A", 0, None, 0, None), ("B", 0, None, 0, None)]


def test_a_small_part_beside_large_ones_stays(con, backend):
    [(_, rate, share, mix, mix_share), b] = cancelling(backend, con, 3e-6)          # 1e-6 left of parts that hold 0.6, of pays of 2,000
    assert (rate, share) == (pytest.approx(1e-6, rel=1e-5), pytest.approx(1)) and (mix, mix_share) == (0, None)
    assert b == ("B", 0, None, 0, None)
