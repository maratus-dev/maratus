"""The twenty questions as requests of the engine, and how their columns meet the columns of the hand SQL."""

import datetime
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Question:
    request: dict | None
    verdict: str
    keys: tuple = ()
    values: tuple = ()
    hand_keys: tuple = ()
    hand_values: tuple = ()
    tols: float | tuple = 0.0051
    total: str | None = None
    ordered: bool = False
    reshape: Callable | None = None
    keep: Callable = lambda row: True
    key: Callable = lambda value: str(value)
    why: str = ""


def month_key(value: object) -> str:
    return value.strftime("%Y%m") if isinstance(value, datetime.date) else str(value)


def wide_boroughs(rows: list) -> list:
    """q06 is written with one column per borough; the engine answers a row per month and borough."""
    names = {"M": "manhattan", "X": "bronx", "K": "brooklyn", "Q": "queens", "R": "staten_island", "CITY": "city"}
    return [{"month": row["month"], "borough": b, "rate": row[c]} for row in rows for b, c in names.items()]


THERE, NOT_THERE = {"gt": 0}, 0
# what became of a school between the two years of q19: a condition on the entity each
FATES: dict[str, dict] = {"gone": {"was_there": THERE, "is_there": NOT_THERE}, "new": {"was_there": NOT_THERE, "is_there": THERE},
                          "renamed": {"was_there": THERE, "is_there": THERE, "renamed": [True]}, "same": {"was_there": THERE, "is_there": THERE, "renamed": [False]}}


def by_year(rows: list) -> list:
    """q19 is written with a row per fate and a column of pupils per year; the engine answers a row per year with a column per fate."""
    named = {"gone": "gone", "new": "new", "kept, renamed": "renamed", "kept, same name": "same"}
    out: dict[tuple, dict] = {}
    for row in rows:
        for year, column in (("2013-14", "students_2013_14"), ("2021-22", "students_2021_22")):
            cell = out.setdefault((row["sector"], year), {"sector": row["sector"], "day": year})
            there = row[column] is not None
            cell |= {f"schools_{named[row['status']]}": row["schools"] if there else 0, f"students_{named[row['status']]}": row[column] if there else 0}
    return list(out.values())


def school_year(value: object) -> str:
    return f"{value.year}-{(value.year + 1) % 100:02d}" if isinstance(value, datetime.date) else str(value)


SCHOOL = {"level": ["School"]}
YEAR = ["2018-09-01", "2019-06-30"]
YEAR_2019 = ["2019-01-01", "2019-12-31"]
# the 40 schools of the same kind nearest in need, of those with 50 or more tested and published
PEERS = {"alike_in": "eni", "nearest": 40, "same": ["school_kind"], "among": {"took": {"gt": 49}}}
ON_2021 = ["2021-10-31", "2021-10-31"]

QUESTIONS = {
    "q01": Question(
        {"measures": ["schools_reporting", "register", "attendance_rate", "week_before", "change"], "by": ["borough"], "period": ["2019-01-31", "2019-01-31"],
         "formulas": {"week_before": "attendance_rate@shift(-7, day)", "change": "attendance_rate@delta(-7, day)"}, "totals": True},
        "SAID", ("borough",), ("schools_reporting", "register", "attendance_rate", "week_before", "change"),
        ("borough",), ("schools_reporting", "register", "rate_day", "rate_week_before", "change_points"), (0, 0, 0.0051, 0.0051, 0.0051), total="CITY"),
    "q02": Question(
        {"measures": ["register", "present", "absent", "attendance_rate"], "by": ["dbn", "school_name"], "period": ["2019-03-14", "2019-03-14"],
         "filters": {"district": ["09"]}, "having": {"attendance_rate": {"lt": 80}}, "sort": [["attendance_rate", "asc"], ["dbn", "asc"]]},
        "SAID", ("dbn",), ("school_name", "register", "present", "absent", "attendance_rate"), ("dbn",), ("school_name", "enrolled", "present", "absent", "rate"),
        (0, 0, 0, 0, 0.051)),
    "q03": Question(
        {"measures": ["attendance_rate", "prior", "change"], "by": ["district"], "period": ["2018-09-01", "2019-01-31"],
         "filters": {"district": {"between": ["01", "32"]}}, "formulas": {"prior": "attendance_rate@shift(-1, year)", "change": "attendance_rate@delta(-1, year)"}},
        "SAID", ("district",), ("attendance_rate", "prior", "change"), ("district",), ("ytd_2018_19", "ytd_2017_18", "change_points")),
    "q04": Question(
        {"measures": ["expected", "missing", "missing_register"], "by": ["district"], "period": ["2019-06-03", "2019-06-03"], "totals": True,
         "formulas": {"expected": "schools_reporting@shift(-3, day)", "missing": "schools_reporting@shift(-3, day) - schools_reporting@shift(-3, day)@same_entities(-3, day)",
                      "missing_register": "register@shift(-3, day) - coalesce(register@shift(-3, day)@same_entities(-3, day), 0)"}},
        "SAID", ("district",), ("expected", "missing", "missing_register"), ("district",), ("expected_schools", "missing_schools", "missing_register"), 0, total="CITY"),
    "q05": Question(
        {"measures": ["schools", "october", "march", "change", "snapshot"], "by": ["district"], "period": ["2019-03-01", "2019-03-01"], "totals": True,
         "define": {"in_october": {"measure": "school_days", "period": ["2018-10-31", "2018-10-31"]}, "in_march": {"measure": "school_days", "period": ["2019-03-01", "2019-03-01"]}},
         "filters": {"in_october": {"gt": 0}, "in_march": {"gt": 0}},
         "formulas": {"schools": "schools_reporting", "october": "register@shift(-121, day)", "march": "register", "change": "march - october",
                      "snapshot": "students@shift(-121, day)"}},
        "SAID", ("district",), ("schools", "october", "march", "change", "snapshot"), ("district",),
        ("schools", "register_oct31", "register_mar01", "change", "snapshot_2018_19"), 0, total="CITY"),
    "q06": Question(
        {"measures": ["attendance_rate"], "by": ["month", "borough"], "period": YEAR, "subtotals": True},
        "SAID", ("month", "borough"), ("attendance_rate",), ("month", "borough"), ("rate",), total="CITY", reshape=wide_boroughs, key=month_key),
    "q07": Question(
        {"measures": ["days_reported", "attendance_rate", "worst", "best"], "by": ["day_of_week"], "period": YEAR, "filters": {"schools_that_day": {"gt": 1399}},
         "define": {"worst": {"agg": "min", "of": "attendance_rate", "per": "day"}, "best": {"agg": "max", "of": "attendance_rate", "per": "day"}}},
        "SAID", ("day_of_week",), ("days_reported", "attendance_rate", "worst", "best"), ("weekday_no",), ("days", "rate", "worst_day", "best_day"),
        keep=lambda row: row["attendance_rate"] is not None),
    "q08": Question(
        {"measures": ["days_reported", "avg_register", "attendance_rate"], "by": ["dbn", "school_name"], "period": YEAR,
         "filters": {"district": {"between": ["01", "32"]}}, "formulas": {"avg_register": "membership_days / school_days"},
         "having": {"days_reported": {"between": [150, None]}, "avg_register": {"between": [100, None]}},
         "sort": [["attendance_rate", "asc"], ["dbn", "asc"]], "limit": 20},
        "SAID", ("dbn",), ("school_name", "days_reported", "avg_register", "attendance_rate"), ("dbn",), ("school_name", "days", "avg_register", "rate"),
        (0, 0, 0.5, 0.0051), ordered=True),
    "q09": Question(
        {"measures": ["schools_reporting", "adm", "ada", "ratio"], "by": ["district"], "period": YEAR, "filters": {"days_of_school": {"gt": 89}},
         "formulas": {"ratio": "100.0 * ada / adm"}, "totals": True},
        "SAID", ("district",), ("schools_reporting", "adm", "ada", "ratio"), ("district",), ("schools", "adm", "ada", "ada_to_adm"), (0, 0.5, 0.5, 0.0051), total="CITY"),
    "q10": Question(
        {"measures": ["y17", "y19", "students", "change", "pct"], "by": ["district"], "period": ON_2021, "totals": True,
         "formulas": {"y17": "students@shift(-4, year)", "y19": "students@shift(-2, year)", "change": "students@delta(-4, year)",
                      "pct": "100 * students@relative_change(-4, year)"}},
        "SAID", ("district",), ("y17", "y19", "students", "change", "pct"), ("district",), ("y2017_18", "y2019_20", "y2021_22", "change", "change_pct"),
        (0, 0, 0, 0, 0.051), total="CITY"),
    "q11": Question(
        {"measures": ["students", "poverty_above_95_schools", "low", "high", "ell", "swd"], "by": ["district"], "period": ON_2021, "totals": True,
         "formulas": {"low": "100.0 * poor_low / students", "high": "100.0 * poor_high / students", "ell": "100.0 * ell_students / students",
                      "swd": "100.0 * swd_students / students"}},
        "SAID", ("district",), ("students", "poverty_above_95_schools", "low", "high", "ell", "swd"), ("district",),
        ("students", "schools_poverty_above_95", "poverty_low_pct", "poverty_high_pct", "ell_pct", "swd_pct"), (0, 0, 0.0051, 0.0051, 0.0051, 0.0051), total="CITY"),
    "q12": Question(
        {"measures": ["math_tested", "math_pct", "math_2019", "ela_tested", "ela_pct", "ela_2019"], "by": ["district"], "period": ["2023-04-01", "2023-04-01"],
         "filters": {"level": ["District"]}, "totals": True,
         "formulas": {"math_2019": "math_pct@shift(-4, year)", "ela_2019": "ela_pct@shift(-4, year)"}},
        "SAID", ("district",), ("math_tested", "math_pct", "math_2019", "ela_tested", "ela_pct", "ela_2019"), ("district",),
        ("math_tested_2023", "math_2023", "math_2019", "ela_tested_2023", "ela_2023", "ela_2019"), (0, 0.051, 0.051, 0, 0.051, 0.051), total="CITY"),
    "q13": Question(
        {"measures": ["a", "w", "b", "h", "wb", "wh"], "by": ["test_year"], "filters": {"level": ["Citywide"]},
         "formulas": {"a": "math_pct@asian", "w": "math_pct@white", "b": "math_pct@black", "h": "math_pct@hispanic", "wb": "w - b", "wh": "w - h"}},
        "SAID", ("test_year",), ("a", "w", "b", "h", "wb", "wh"), ("year",), ("asian", "white", "black", "hispanic", "white_black_gap", "white_hispanic_gap"), 0.051),
    "q14": Question(
        {"measures": ["snapshot_schools", "students", "a", "b", "h", "w", "other"], "by": ["day"],
         "formulas": {"a": "100.0 * asian_students / students", "b": "100.0 * black_students / students", "h": "100.0 * hispanic_students / students",
                      "w": "100.0 * white_students / students",
                      "other": "100.0 * (students - asian_students - black_students - hispanic_students - white_students) / students"}, "fill": False},
        "SAID", ("day",), ("snapshot_schools", "students", "a", "b", "h", "w", "other"), ("year",),
        ("schools", "students", "asian_pct", "black_pct", "hispanic_pct", "white_pct", "other_or_missing_pct"), (0, 0, 0.0051, 0.0051, 0.0051, 0.0051, 0.0051),
        key=school_year),
    "q15": Question(
        {"measures": ["math_tested", "math_proficient", "math_pct"], "by": ["dbn", "test_school_name"], "filters": {**SCHOOL, "test_year": [2023]},
         "having": {"math_tested": {"between": [30, None]}, "math_proficient": {"empty": False}},
         "sort": [["math_pct", "desc"], ["math_tested", "desc"], ["dbn", "asc"]], "limit": 15},
        "SAID", ("dbn",), ("test_school_name", "math_tested", "math_proficient", "math_pct"), ("dbn",), ("school_name", "tested", "proficient", "pct"),
        (0, 0, 0, 0.051), ordered=True),
    "q16": Question(
        {"measures": ["schools", "n3", "n4", "g3", "g4", "cohort", "same_grade"], "by": ["district"], "totals": True, "period": ["2019-01-01", "2019-12-31"],
         "define": {"third": {"measure": "math_published_tested@schools_only@grade3", "period": ["2018-01-01", "2018-12-31"]},
                    "fourth": {"measure": "math_published_tested@schools_only@grade4", "period": ["2019-01-01", "2019-12-31"]}},
         "filters": {**SCHOOL, "third": {"gt": 0}, "fourth": {"gt": 0}},
         "formulas": {"schools": "math_schools@grade4", "n3": "math_published_tested@grade3@shift(-1, year)", "n4": "math_published_tested@grade4",
                      "g3": "math_pct@grade3@shift(-1, year)", "g4": "math_pct@grade4", "cohort": "g4 - g3", "same_grade": "math_pct@grade4@delta(-1, year)"}},
        "SAID", ("district",), ("schools", "n3", "n4", "g3", "g4", "cohort", "same_grade"), ("district",),
        ("schools", "tested_g3_2018", "tested_g4_2019", "g3_2018_pct", "g4_2019_pct", "cohort_change", "same_grade_change"), (0, 0, 0, 0.0051, 0.0051, 0.0051, 0.0051),
        total="CITY"),
    "q17": Question(
        {"measures": ["need", "tested", "pct", "peers_pct", "above_peers"], "by": ["dbn", "school_kind"], "period": YEAR_2019, "sort": ["above_peers", "desc"], "limit": 15,
         "define": {"took": {"measure": "math_published_tested@schools_only", "period": YEAR_2019},
                    "peers_tested": {"measure": "math_published_tested@schools_only", "period": YEAR_2019, "agg": "sum", "peers": PEERS},
                    "peers_passed": {"measure": "math_proficient@schools_only", "period": YEAR_2019, "agg": "sum", "peers": PEERS},
                    "of_peers_tested": {"of": "peers_tested", "fact": "math", "agg": "max"}, "of_peers_passed": {"of": "peers_passed", "fact": "math", "agg": "max"},
                    "need": {"of": "eni", "fact": "math", "agg": "max"}},
         "filters": {**SCHOOL, "took": {"gt": 49}},
         "formulas": {"tested": "math_published_tested", "pct": "math_pct", "peers_pct": "100.0 * of_peers_passed / of_peers_tested", "above_peers": "pct - peers_pct"}},
        "SAID", ("dbn",), ("school_kind", "need", "tested", "pct", "peers_pct", "above_peers"), ("dbn",), ("kind", "eni", "tested", "pct", "peers_pct", "above_peers"),
        (0, 0, 0, 0.051, 0.051, 0.051), ordered=True),
    "q18": Question(
        {"measures": ["schools", "hidden_schools", "tested", "hidden", "published", "low", "high", "row_tested", "row_pct"], "by": ["district"],
         "filters": {"test_year": [2023], "district": {"between": ["01", "32"]}},
         "formulas": {"schools": "math_schools@swd_in_schools", "hidden_schools": "math_suppressed_schools@swd_in_schools", "tested": "math_tested@swd_in_schools",
                      "hidden": "coalesce(math_hidden_tested@swd_in_schools, 0)", "published": "math_pct@swd_in_schools", "low": "math_bound_low@swd_in_schools",
                      "high": "math_bound_high@swd_in_schools", "row_tested": "math_tested@swd_district_row", "row_pct": "math_pct@swd_district_row"}},
        "SAID", ("district",), ("schools", "hidden_schools", "tested", "hidden", "published", "low", "high", "row_tested", "row_pct"), ("district",),
        ("schools", "suppressed_schools", "tested_in_schools", "hidden_tested", "published_schools_pct", "bound_low_pct", "bound_high_pct", "district_row_tested",
         "district_row_pct"), (0, 0, 0, 0, 0.0051, 0.0051, 0.0051, 0, 0.0051)),
    "q19": Question(
        {"measures": [f"{what}_{fate}" for what in ("schools", "students") for fate in FATES], "by": ["sector", "day"], "fill": False,
         "period": ["2013-10-31", "2021-10-31"], "filters": {"school_year": ["2013-14", "2021-22"]},
         "define": {"was_there": {"measure": "snapshot_schools", "period": ["2013-10-31", "2013-10-31"]}, "is_there": {"measure": "snapshot_schools", "period": ["2021-10-31", "2021-10-31"]},
                    **{f"{what}_{fate}": {"of": of, "filters": conditions} for what, of in (("schools", "snapshot_schools"), ("students", "students"))
                       for fate, conditions in FATES.items()}}},
        "SAID", ("sector", "day"), tuple(f"{what}_{fate}" for what in ("schools", "students") for fate in FATES), ("sector", "day"),
        tuple(f"{what}_{fate}" for what in ("schools", "students") for fate in FATES), 0, reshape=by_year, key=school_year),
    "q20": Question(
        {"measures": ["schools", "n19", "n22", "p19", "p22", "change", "need_from", "need_to"], "by": ["need_quarter"], "totals": True,
         "define": {"in_2019": {"measure": "math_published_tested@schools_only", "period": ["2019-01-01", "2019-12-31"]},
                    "in_2022": {"measure": "math_published_tested@schools_only", "period": ["2022-01-01", "2022-12-31"]},
                    "need": {"of": "eni", "fact": "math", "agg": "max", "filters": SCHOOL},
                    "need_quarter": {"measure": "need", "bins": {"quantiles": 4, "among": {"in_2019": THERE, "in_2022": THERE}}},
                    "need_from": {"agg": "min", "of": "need", "per": "entity"}, "need_to": {"agg": "max", "of": "need", "per": "entity"}},
         "filters": {**SCHOOL, "need_quarter": {"empty": False}},
         "formulas": {"schools": "math_schools@y2019", "n19": "math_published_tested@y2019", "n22": "math_published_tested@y2022", "p19": "math_pct@y2019",
                      "p22": "math_pct@y2022", "change": "p22 - p19"}},
        "SAID", ("need_quarter",), ("schools", "n19", "n22", "p19", "p22", "change", "need_from", "need_to"), ("eni_quartile",),
        ("schools", "tested_2019", "tested_2022", "pct_2019", "pct_2022", "change_points", "eni_from", "eni_to"), (0, 0, 0, 0.0051, 0.0051, 0.0051, 0, 0), total="all"),
}
