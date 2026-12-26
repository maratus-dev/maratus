"""Ask the staff questions through the engine and compare every value with the hand-written SQL.

Usage: python check.py DATA_DIR [qNN ...] [--naive] [--break qNN]
--naive asks the hurried first request of a question instead and prints what comes back, notes included.
--break changes one number of the hand answer of qNN, to see that the comparison fails.

One request per question. What is done to an answer here is naming only: the total row gets the labels of the hand
answer, a period's first day is written as its YYYYMM. No arithmetic is done on the engine's numbers. Tolerance: half a
unit of the last decimal the hand SQL rounds to (0 for counts and texts).
"""

import datetime
import sys
import time
from pathlib import Path

import duckdb

from maratus import Engine

HERE = Path(__file__).resolve().parent

Q = ["2026-07-01", "2026-09-30"]
FY26 = ["2025-10-01", "2026-09-30"]
TWO_FY = ["2024-10-01", "2026-09-30"]
TOTAL = {"dept": "TOTAL", "department": "ALL DEPARTMENTS"}


def end_month(day):
    """The YYYYMM of the last month of the quarter that starts on `day`."""
    return f"{day.year}{day.month + 2:02d}"


def month(day):
    return f"{day.year}{day.month:02d}"


def fiscal(day):
    return day.year + 1


DEPT = [("department_code", "dept"), ("department", "department")]


def plain(*names):
    return [(n, n) for n in names]


def pct(x, y):
    return f"100.0 * ({x}) / nullif({y}, 0)"


BIG = {"headcount": {"gt": 4999}}
STATUS = "CASE WHEN headcount = 0 THEN 'gone' WHEN headcount@shift(-2, year) = 0 THEN 'new' WHEN unit_name <> unit_name@shift(-2, year) THEN 'renamed' ELSE 'same' END"
FIVE = "avg_headcount@last(5, quarter)"         # the mean of five quarter ends: a year's opening one and its own four
PAY_CHANGE = "pay_per_head@delta(-1, year)"
GS_PAY = {"pay_plan": ["GS"], "work_schedule": ["F"], "grade": {"empty": False}}

# name: request, columns (hand column -> engine column), keys (hand columns), tolerances (hand column -> absolute),
# skip (cells not compared). q06 skips the name of LP: the code has two names, the departments table takes the later in
# alphabetical order over every quarter up to as_of, the hand answer over the five quarters of its year.
QUESTIONS = {
    "q01": {
        "request": {"measures": ["headcount"], "by": ["dept", "department"], "period": Q, "sort": ["headcount", "desc"], "totals": True},
        "cols": DEPT + plain("headcount"), "keys": ["department_code"]},
    "q02": {
        "request": {"measures": ["before", "headcount", "change", "change_pct"],
                 "formulas": {"before": "headcount@shift(-1, year)", "change": "headcount@delta(-1, year)", "change_pct": "100 * headcount@relative_change(-1, year)"},
                 "by": ["dept", "department"], "period": Q, "sort": ["change", "asc"], "totals": True},
        "cols": DEPT + [("headcount_2025_09", "before"), ("headcount_2026_09", "headcount")] + plain("change", "change_pct"),
        "keys": ["department_code"], "tol": {"change_pct": 0.05}},
    "q03": {
        "request": {"measures": ["new_hires", "leavers", "net", "transfers_in", "transfers_out"], "formulas": {"net": "new_hires - leavers"},
                 "by": ["month"], "period": FY26},
        "cols": [("month", "month"), ("new_hires", "new_hires"), ("left_government", "leavers"), ("net_from_outside", "net"),
              ("transfers_in", "transfers_in"), ("transfers_out", "transfers_out")],
        "keys": ["month"], "convert": {"month": month}},
    "q04": {
        "request": {"measures": ["fy2025", "fy2025_pct", "separations", "fy2026_pct", "drp_separations"],
                 "formulas": {"fy2025": "coalesce(separations@shift(-1, year), 0)",
                              "fy2025_pct": "100.0 * separations@shift(-1, year) / separations@shift(-1, year)@total(separation_code, separation_category)",
                              "fy2026_pct": "100.0 * separations / separations@total(separation_code, separation_category)"},
                 "by": ["separation_code", "separation_category"], "period": FY26},
        "cols": [("code", "separation_code"), ("category", "separation_category"), ("fy2025", "fy2025"), ("fy2025_pct", "fy2025_pct"),
              ("fy2026", "separations"), ("fy2026_pct", "fy2026_pct"), ("fy2026_drp", "drp_separations")],
        "keys": ["code"], "tol": {"fy2025_pct": 0.05, "fy2026_pct": 0.05}},
    "q05": {
        "request": {"measures": ["headcount", "pct_of_all", "pct_of_located"],
                 "formulas": {"pct_of_all": "100.0 * headcount / headcount@total(state)",
                              "pct_of_located": "100.0 * nullif(headcount@located, 0) / headcount@located@total(state)"},
                 "by": ["state"], "period": Q, "sort": ["headcount", "desc"], "limit": 15},
        "cols": plain("state", "headcount", "pct_of_all", "pct_of_located"), "keys": ["state"], "tol": {"pct_of_all": 0.005, "pct_of_located": 0.005}},
    "q06": {
        "request": {"measures": [FIVE, "separations", "transfers_out", "attrition", "without"],
                 "formulas": {"attrition": pct("separations", FIVE), "without": pct("separations - transfers_out", FIVE)},
                 "by": ["dept", "department"], "period": ["2024-10-01", "2025-09-30"], "having": {FIVE: {"gt": 999.999}}, "sort": ["attrition", "desc"]},
        "cols": DEPT + [("avg_headcount", FIVE), ("separations", "separations"), ("of_which_transfers_out", "transfers_out"),
                     ("attrition_pct", "attrition"), ("attrition_without_transfers_pct", "without")],
        "keys": ["department_code"], "skip": {("LP",): ["department"]}, "tol": {"avg_headcount": 0.05, "attrition_pct": 0.05, "attrition_without_transfers_pct": 0.05}},
    "q07": {
        "request": {"measures": [FIVE, "quits", "drp_quits", "rate", "rate_wo"],
                 "formulas": {"rate": pct("quits", FIVE), "rate_wo": pct("quits - drp_quits", FIVE)}, "by": ["fiscal_year"], "period": TWO_FY},
        "cols": [("fy", "fiscal_year"), ("avg_headcount", FIVE), ("quits", "quits"), ("drp_quits", "drp_quits"),
              ("quit_rate_pct", "rate"), ("quit_rate_without_drp_pct", "rate_wo")],
        "keys": ["fy"], "convert": {"fy": fiscal}, "tol": {"avg_headcount": 0.05, "quit_rate_pct": 0.005, "quit_rate_without_drp_pct": 0.005}},
    "q08": {
        "request": {"measures": ["start", "accessions", "separations", "headcount", "actual", "flows", "unexplained"],
                 "formulas": {"start": "headcount@shift(-1, quarter)", "actual": "headcount - headcount@shift(-1, quarter)",
                              "flows": "accessions - separations", "unexplained": "headcount - headcount@shift(-1, quarter) - (accessions - separations)"},
                 "by": ["quarter"], "period": ["2024-01-01", "2026-09-30"]},
        "cols": [("quarter_end", "quarter"), ("headcount_start", "start"), ("accessions", "accessions"), ("separations", "separations"),
              ("headcount_end", "headcount"), ("actual_change", "actual"), ("change_from_flows", "flows"), ("unexplained", "unexplained")],
        "keys": ["quarter_end"], "convert": {"quarter_end": end_month}},
    "q09": {
        "request": {"measures": ["headcount", "before", "avg_service", "median_service"], "formulas": {"before": "avg_service@shift(-1, year)"},
                 "by": ["dept", "department"], "period": Q, "having": BIG, "sort": ["headcount", "desc"], "totals": True},
        "cols": DEPT + [("headcount_2026_09", "headcount"), ("avg_los_2025_09", "before"), ("avg_los_2026_09", "avg_service"),
                     ("median_los_2026_09", "median_service")],
        "keys": ["department_code"], "tol": {"avg_los_2025_09": 0.005, "avg_los_2026_09": 0.005, "median_los_2026_09": 0.05}},
    "q10": {
        "request": {"measures": ["headcount", "stem", "health", "unspecified_occupation", "stem_pct", "health_pct"],
                 "formulas": {"stem_pct": pct("stem", "headcount"), "health_pct": pct("health", "headcount")},
                 "by": ["quarter"], "filters": {"quarter": ["2025-Q3", "2026-Q3"]}},
        "cols": [("quarter_end", "quarter"), ("headcount", "headcount"), ("stem", "stem"), ("health", "health"),
              ("unspecified", "unspecified_occupation"), ("stem_pct", "stem_pct"), ("health_pct", "health_pct")],
        "keys": ["quarter_end"], "convert": {"quarter_end": end_month}, "tol": {"stem_pct": 0.005, "health_pct": 0.005}},
    "q11": {
        "request": {"measures": ["headcount", "with_grade", "avg_grade", "median_grade", "share"], "formulas": {"share": pct("grades_13_15", "with_grade")},
                 "by": ["quarter"], "filters": {"quarter": ["2024-Q3", "2025-Q3", "2026-Q3"], "pay_plan": ["GS"]}},
        "cols": [("quarter_end", "quarter"), ("gs_headcount", "headcount"), ("with_grade", "with_grade"), ("avg_grade", "avg_grade"),
              ("median_grade", "median_grade"), ("grades_13_15_pct", "share")],
        "keys": ["quarter_end"], "convert": {"quarter_end": end_month}, "tol": {"avg_grade": 0.0005, "grades_13_15_pct": 0.005}},
    "q12": {
        "request": {"measures": ["headcount", "with_pay", "published", "shown_average", "shown_median"],
                 "formulas": {"published": pct("with_pay", "headcount"),
                              "shown_average": "round(CASE WHEN 2 * with_pay >= headcount THEN avg_pay END)",
                              "shown_median": "round(CASE WHEN 2 * with_pay >= headcount THEN median_pay END)"},
                 "by": ["dept", "department"], "period": Q, "filters": {"work_schedule": ["F"]}, "having": BIG, "sort": ["headcount", "desc"],
                 "totals": True},
        "cols": DEPT + [("full_time", "headcount"), ("with_pay", "with_pay"), ("pay_published_pct", "published"), ("average_pay", "shown_average"),
                     ("median_pay", "shown_median")],
        "keys": ["department_code"], "tol": {"pay_published_pct": 0.05, "average_pay": 0.5, "median_pay": 0.5}},
    "q13": {
        "request": {"measures": ["s25", "p25", "s26", "p26"],
                 "formulas": {"s25": "supervisors@shift(-1, year)", "p25": "per_supervisor@shift(-1, year)", "s26": "supervisors",
                              "p26": "per_supervisor", "coded": "supervisors + supervised"},
                 "by": ["dept", "department"], "period": Q, "having": {"coded": {"gt": 4999}}, "sort": ["s26", "desc"], "totals": True},
        "cols": DEPT + [("sup_2025", "s25"), ("per_supervisor_2025", "p25"), ("sup_2026", "s26"), ("per_supervisor_2026", "p26")],
        "keys": ["department_code"], "tol": {"per_supervisor_2025": 0.005, "per_supervisor_2026": 0.005}},
    "q14": {
        "request": {"measures": ["headcount", "with_age", "u30", "a55", "a65"],
                 "formulas": {"u30": pct("under_30", "with_age"), "a55": pct("age_55_plus", "with_age"), "a65": pct("age_65_plus", "with_age")},
                 "by": ["dept", "department"], "period": Q, "having": BIG, "sort": ["a55", "desc"], "totals": True},
        "cols": DEPT + [("headcount", "headcount"), ("with_age", "with_age"), ("under_30_pct", "u30"), ("age_55_plus_pct", "a55"),
                     ("age_65_plus_pct", "a65")],
        "keys": ["department_code"], "tol": {"under_30_pct": 0.05, "age_55_plus_pct": 0.05, "age_65_plus_pct": 0.05}},
    "q15": {
        "request": {"measures": ["fy2025", "new_hires", "change", "change_pct"],
                 "formulas": {"fy2025": "new_hires@shift(-1, year)", "change": "new_hires@delta(-1, year)", "change_pct": "100 * new_hires@relative_change(-1, year)",
                              "two": "new_hires + new_hires@shift(-1, year)"},
                 "by": ["dept", "department"], "period": FY26, "having": {"two": {"gt": 999}}, "totals": True},
        "cols": DEPT + [("fy2025", "fy2025"), ("fy2026", "new_hires"), ("change", "change"), ("change_pct", "change_pct")],
        "keys": ["department_code"], "tol": {"change_pct": 0.05}},
    "q16": {
        "request": {"measures": ["status", "unit_name@shift(-2, year)", "unit_name", "headcount@shift(-2, year)", "headcount"], "formulas": {"status": STATUS},
                 "having": {"status": ["gone", "new", "renamed"]}, "by": ["subelement", "dept"], "period": Q},
        "cols": [("status", "status"), ("code", "subelement"), ("department_code", "dept"), ("name_2024_09", "unit_name@shift(-2, year)"), ("name_2026_09", "unit_name"),
              ("headcount_2024_09", "headcount@shift(-2, year)"), ("headcount_2026_09", "headcount")],
        "keys": ["code"]},
    "q17": {
        "request": {"measures": ["onboard_opening", "new_hires", "transfers_in", "quits", "retirements", "other_separations", "transfers_out", "onboard",
                              "unexplained"],
                 "formulas": {"unexplained": "onboard - (onboard_opening + new_hires + transfers_in - quits - retirements - other_separations - transfers_out)"},
                 "by": ["dept", "department"], "period": ["2024-10-01", "2025-09-30"], "having": {"onboard_opening": {"gt": 4999}},
                 "sort": ["onboard_opening", "desc"], "totals": True},
        "cols": DEPT + [("start_hc", "onboard_opening")] + plain("new_hires", "transfers_in", "quits", "retirements", "other_separations", "transfers_out")
        + [("end_hc", "onboard"), ("unexplained", "unexplained")],
        "keys": ["department_code"]},
    "q18": {
        "request": {"measures": ["leavers", "leavers@last(4, quarter)", FIVE, "rate", "quarterly"],
                 "formulas": {"rate": pct("leavers@last(4, quarter)", FIVE), "quarterly": "400.0 * leavers / avg_headcount@last(2, quarter)"},
                 "by": ["quarter"], "period": ["2024-10-01", "2026-09-30"]},
        "cols": [("quarter_end", "quarter"), ("leavers", "leavers"), ("leavers_12m", "leavers@last(4, quarter)"), ("avg_headcount", FIVE), ("rate_12m_pct", "rate"),
              ("quarter_annualised_pct", "quarterly")],
        "keys": ["quarter_end"], "convert": {"quarter_end": end_month}, "tol": {"avg_headcount": 0.05, "rate_12m_pct": 0.005, "quarter_annualised_pct": 0.005}},
    "q19": {
        "request": {"measures": [FIVE, "leavers", "rate"], "formulas": {"rate": pct("leavers", FIVE)},
                 "by": ["fiscal_year", "new_staff"], "period": TWO_FY, "filters": {"new_staff": ["under 1 year", "1 year or more"]}},
        "cols": [("fy", "fiscal_year"), ("service", "new_staff"), ("avg_headcount", FIVE), ("leavers", "leavers"), ("leaving_rate_pct", "rate")],
        "keys": ["fy", "service"], "convert": {"fy": fiscal}, "tol": {"avg_headcount": 0.05, "leaving_rate_pct": 0.05}},
    "q20": {
        "request": {"measures": ["with_pay@shift(-1, year)", "with_pay", "pay_per_head@shift(-1, year)", "pay_per_head", PAY_CHANGE, "rate", "mix"],
                 "define": {k: {"agg": k, "of": PAY_CHANGE, "per": "grade"} for k in ("rate", "mix")},
                 "by": ["grade"], "period": Q, "filters": GS_PAY, "totals": True},
        "cols": [("grade", "grade"), ("n_2025_09", "with_pay@shift(-1, year)"), ("n_2026_09", "with_pay"), ("avg_pay_2025_09", "pay_per_head@shift(-1, year)"),
              ("avg_pay_2026_09", "pay_per_head"), ("change", PAY_CHANGE), ("rate_effect", "rate"), ("mix_effect", "mix")],
        "keys": ["grade"], "convert": {"grade": lambda g: f"{g:02d}"},
        "tol": {"avg_pay_2025_09": 0.005, "avg_pay_2026_09": 0.005, "change": 0.005, "rate_effect": 0.005, "mix_effect": 0.005}},
    # the same per department: its own change in its two parts, and its part of the change of them all, which the rows add up to
    "q20_dept": {
        "request": {"measures": ["with_pay", PAY_CHANGE, "rate", "mix", "rate_of_all", "mix_of_all"],
                 "define": {**{k: {"agg": k, "of": PAY_CHANGE, "per": "grade"} for k in ("rate", "mix")},
                            **{f"{k}_of_all": {"agg": k, "of": PAY_CHANGE, "per": ["dept", "grade"]} for k in ("rate", "mix")}},
                 "by": ["dept"], "period": Q, "filters": GS_PAY, "totals": True,
                 "formulas": {"either_year": "with_pay + with_pay@shift(-1, year)"}, "having": {"either_year": {"gt": 0}}},
        "cols": [("department_code", "dept"), ("n_2026_09", "with_pay"), ("change", PAY_CHANGE), ("rate_effect", "rate"), ("mix_effect", "mix"),
              ("rate_of_all", "rate_of_all"), ("mix_of_all", "mix_of_all")],
        "keys": ["department_code"], "tol": {k: 0.005 for k in ("change", "rate_effect", "mix_effect", "rate_of_all", "mix_of_all")}},
}

# the hurried first request of each question (questions.md, "Wrong:")
NAIVE = {
    "q01": [{"measures": ["headcount"]}, {"measures": ["onboard"]}],
    "q02": [{"measures": ["headcount", "headcount@delta(-1, quarter)"], "by": ["quarter"], "period": Q}],
    "q03": [{"measures": ["accessions", "separations"], "by": ["fiscal_year"], "period": FY26}],
    "q04": [{"measures": ["separations", "quits"], "by": ["year"], "period": ["2025-01-01", "2025-12-31"]}],
    "q05": [{"measures": ["headcount", "headcount@share(state)"], "by": ["state"], "period": Q, "limit": 8, "sort": "headcount"},
            {"measures": ["share"], "formulas": {"share": "headcount / headcount@total(state)"}, "by": ["state"], "period": Q, "limit": 8, "sort": "share"}],
    "q06": [{"measures": ["attr"], "formulas": {"attr": pct("separations", "onboard")}, "by": ["dept"], "period": ["2024-10-01", "2025-09-30"],
             "filters": {"dept": ["AM", "ED", "TR"]}},
            {"measures": ["attrition_rate"], "by": ["fiscal_year"], "period": ["2024-10-01", "2025-09-30"]}],
    "q07": [{"measures": ["quit_rate"], "by": ["fiscal_year"], "period": TWO_FY}],
    "q08": [{"measures": ["rolled"], "formulas": {"rolled": "accessions - separations"}, "by": ["quarter"], "period": ["2025-07-01", "2025-09-30"]}],
    "q09": [{"measures": ["published_service"], "define": {"published_service": {"of": "published_los", "agg": "avg", "fact": "snapshots"}},
             "by": ["quarter"], "filters": {"snapshot": ["202509", "202609"]}}],
    "q10": [{"measures": ["share"], "define": {"share": {"of": "stem", "agg": "avg", "per": "dept"}}, "period": Q}],
    "q11": [{"measures": ["share"], "formulas": {"share": pct("grades_13_15", "with_grade")}, "by": ["quarter"], "filters": {"snapshot": ["202609"]}}],
    "q12": [{"measures": ["avg_pay", "with_pay", "headcount"], "by": ["dept"], "period": Q, "filters": {"work_schedule": ["F"]}, "totals": True,
             "sort": "headcount", "limit": 5}],
    "q13": [{"measures": ["r"], "formulas": {"r": "1.0 * (headcount - supervisors) / supervisors"}, "by": ["dept"], "period": Q, "totals": True,
             "filters": {"dept": ["VA"]}}],
    "q14": [{"measures": ["a55"], "formulas": {"a55": pct("age_55_plus", "headcount")}, "period": Q}],
    "q15": [{"measures": ["new_hires", "new_hires@shift(-1, year)"], "by": ["year"], "period": ["2025-01-01", "2025-12-31"]}],
    "q16": [{"measures": ["headcount", "headcount@shift(-2, year)"], "by": ["subelement_name"], "period": Q, "sort": ["headcount", "asc"], "limit": 5}],
    "q17": [{"measures": ["rolled"], "formulas": {"rolled": "onboard_opening + accessions - separations"}, "by": ["fiscal_year"],
             "period": ["2024-10-01", "2025-09-30"]}],
    "q18": [{"measures": ["rate"], "formulas": {"rate": "400.0 * leavers / headcount"}, "by": ["quarter"], "period": ["2025-07-01", "2026-03-31"]}],
    "q19": [{"measures": ["rate"], "formulas": {"rate": pct("leavers", "headcount")}, "by": ["new_staff"], "period": ["2024-10-01", "2025-09-30"]},
            {"measures": ["rate"], "formulas": {"rate": pct("leavers", "avg_headcount")}, "by": ["fiscal_year", "new_staff"],
             "period": ["2024-10-01", "2025-09-30"]}],
    "q20": [{"measures": ["avg_pay", "avg_pay@shift(-1, year)"], "period": Q}],
}


def connect():
    scratch = HERE.parents[1] / ".slot" / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='4GB'; SET temp_directory='{scratch.as_posix()}'")
    return con


def views(con, data):
    for table in ("employment", "accessions", "separations"):
        con.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{data}/{table}.parquet')")


def engine_rows(result, spec):
    columns = list(result.columns)
    rows = []
    for values in result.rows:
        row = dict(zip(columns, values, strict=True))
        if row.get("is_total"):
            row.update(TOTAL if "dept" in row else {k: "ALL" for k in row if k == "grade"})
        out = {}
        for hand, engine in spec["cols"]:
            value = row[engine]
            convert = spec.get("convert", {}).get(hand)
            if convert and isinstance(value, datetime.date | int):
                value = convert(value)
            out[hand] = value
        rows.append(out)
    return rows


def same(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b)
    return abs(float(a) - float(b)) <= tol + 1e-7


def compare(spec, hand, mine):
    def key(row):
        return tuple(str(row[k]) for k in spec["keys"])

    by_hand = {key(r): r for r in hand}
    by_mine = {key(r): r for r in mine}
    problems = [f"only hand: {k}" for k in by_hand if k not in by_mine] + [f"only engine: {k}" for k in by_mine if k not in by_hand]
    if len(by_mine) != len(mine):
        problems.append("engine rows repeat a key")
    for k in by_hand.keys() & by_mine.keys():
        for column, _ in spec["cols"]:
            if column in spec.get("skip", {}).get(k, []):
                continue
            a, b = by_hand[k][column], by_mine[k][column]
            if not same(a, b, spec.get("tol", {}).get(column, 0)):
                problems.append(f"{k} {column}: hand {a!r}, engine {b!r}")
    return problems


def ask(engine, request):
    started = time.perf_counter()
    result = engine.run(request)
    return result, time.perf_counter() - started


def main():
    args = sys.argv[1:]
    naive = "--naive" in args
    broken = args[args.index("--break") + 1] if "--break" in args else None
    args = [a for a in args if not a.startswith("--") and a != broken]
    if not args:
        sys.exit(__doc__)
    data = Path(args[0]).resolve().as_posix()
    names = args[1:] or ([broken] if broken else list(QUESTIONS))
    con = connect()
    views(con, data)
    engine = Engine.from_file(HERE / "model.yaml", con=con)
    for name in names:
        if naive:
            for request in NAIVE[name]:
                print(f"== {name} naive: {request}")
                try:
                    result, seconds = ask(engine, request)
                except Exception as error:  # noqa: BLE001 - the refusal is the finding
                    print(f"refused: {type(error).__name__}: {error}")
                    continue
                print(result.columns)
                for row in result.rows[:8]:
                    print(row)
                print(f"{len(result.rows)} rows, {seconds:.1f} s")
                for note in result.notes:
                    print(f"  note {note.code}: {note[:200]}")
            continue
        spec = QUESTIONS[name]
        try:
            result, seconds = ask(engine, spec["request"])
        except Exception as error:  # noqa: BLE001 - the refusal is the finding
            print(f"== {name}: refused: {type(error).__name__}: {error}")
            continue
        started = time.perf_counter()
        cursor = con.execute((HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data))
        header = [d[0] for d in cursor.description]
        hand = [dict(zip(header, row, strict=True)) for row in cursor.fetchall()]
        hand_seconds = time.perf_counter() - started
        if name == broken:
            column = next(c for c, _ in spec["cols"] if c not in spec["keys"] and isinstance(hand[-1][c], int | float))
            hand[-1][column] += 1
        problems = compare(spec, hand, engine_rows(result, spec))
        print(f"== {name}: {'SAME' if not problems else 'DIFFER'}; rows hand {len(hand)}, engine {len(result.rows)}; "
              f"engine {seconds:.1f} s, hand {hand_seconds:.1f} s")
        for problem in problems[:8]:
            print(f"  {problem}")
        if len(problems) > 8:
            print(f"  ... {len(problems)} differences")
        for note in result.notes:
            print(f"  note {note.code}: {note[:160]}")


if __name__ == "__main__":
    main()
