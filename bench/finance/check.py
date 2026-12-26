"""Ask the 20 questions through the engine and compare with the answers by hand: python bench/finance/check.py DATA_DIR [q01 ...].

One request per question; no arithmetic on the answer. A `show` below only renames columns and writes a date key as the label the hand
query writes. A hand column the request cannot give is listed in `missing` and is part of the verdict. `--tamper` adds 1 to one number of
every hand answer, to see that the comparison fails.
"""

import datetime
import math
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from maratus import Engine, ModelError, QueryError

HERE = Path(__file__).resolve().parent
TMP = Path(os.environ.get("BENCH_TMP") or HERE.parent.parent / ".slot" / "tmp")
Row = dict[str, Any]

MONTH_NAMES = ["July", "August", "September", "October", "November", "December", "January", "February", "March", "April", "May", "June"]


def fiscal_month(day: datetime.date) -> int:
    return (day.month + 5) % 12 + 1


def fiscal_year_of(day: datetime.date) -> int:
    return day.year + (day.month >= 7)


@dataclass
class Question:
    verdict: str
    request: dict[str, Any]
    keys: list[str]
    show: Callable[[Row], Row] = lambda r: r
    missing: list[str] = field(default_factory=list)
    hand_rows: Callable[[list[Row]], list[Row]] = lambda rows: rows
    wrong: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    ordered: bool = False
    pivot: Callable[[list[Row]], list[Row]] | None = None


def rename(**names: str) -> Callable[[Row], Row]:
    """hand column -> engine column"""
    return lambda r: {hand: r[engine] for hand, engine in names.items()}


AUG = ["2026-08-01", "2026-08-31"]
BETTER = "revenue_ytd - revenue_ytd_plan"
OVER = "agency_spend_ytd - agency_spend_plan"
YTD = ["revenue_ytd", "revenue_ytd_plan"]


def q01_show(r: Row) -> Row:
    return {"period": r["period_type"], "fisc_yr": fiscal_year_of(r["month"]), "month": MONTH_NAMES[fiscal_month(r["month"]) - 1],
            "actual": r["rev_act"], "plan": r["rev_plan"], "better_worse": r["better_worse"], "variance_pct": r["variance_pct"]}


def q04_show(r: Row) -> Row:
    return {"fisc_yr": fiscal_year_of(r["month"]), "month": MONTH_NAMES[fiscal_month(r["month"]) - 1], "statement_date": r["statement_date"],
            "opening_balance": r["opening_balance"], "closing_balance": r["closing_balance"]}


def q07_show(r: Row) -> Row:
    agency = "TOTAL" if r["is_total"] else "ALL OTHER AGENCIES" if r["is_other"] else r["agency_name"]
    return {"agency": agency, "gross_bn": r["gross_bn"], "intra_city_bn": r["intra_city_bn"], "net_bn": r["net_bn"]}


def q08_show(r: Row) -> Row:
    return {"fiscal_month": fiscal_month(r["month"]), "month": MONTH_NAMES[fiscal_month(r["month"]) - 1], "statement_date": r["statement_date"],
            "month_actual": r["revenue_actual"], "month_plan": r["revenue_plan"], "better_worse": r["better_worse"],
            "ytd_reported": r["revenue_ytd"], "ytd_plan": r["revenue_ytd_plan"], "restatement_of_earlier_months": r["restatement"]}


def q09_show(r: Row) -> Row:
    return {"fiscal_month": fiscal_month(r["month"]), "month": MONTH_NAMES[fiscal_month(r["month"]) - 1], "kind": r["balance_kind"],
            "inflows": r["inflows"], "outflows": r["outflows"], "closing_balance": r["closing_balance"], "mark": r["mark"]}


def q11_show(r: Row) -> Row:
    return {"fisc_yr": fiscal_year_of(r["month"]), "through_month": MONTH_NAMES[fiscal_month(r["month"]) - 1], "statement_date": r["statement"],
            "actual_ytd": r["spend_ytd"], "full_year_plan": r["year_spend@ignore(month_of_year)@total(month)"], "used_pct": r["used_pct"],
            "straight_line_pct": r["straight_line_pct"]}


def q13_show(r: Row) -> Row:
    return {"publication_date": r["publication"], "version": r["version"], "fy2026_bn": r["fy2026_bn"], "change_from_adopted_bn": r["change_bn"]}


def q14_show(r: Row) -> Row:
    return {"funding_source": r["funding_source"], "fy2026_adopted_bn": r["prior_bn"], "fy2027_adopted_bn": r["next_bn"],
            "fy2027_share_of_net_pct": r["share"]}


def q15_pivot(rows: list[Row]) -> list[Row]:
    """The engine gives a row per category and fiscal year, the hand query a column per year: the same numbers laid out."""
    out: dict[str, Row] = {}
    for r in rows:
        category = "zz TOTAL" if r["is_total_actual_category"] else r["actual_category"]
        year = fiscal_year_of(r["fiscal_year"])
        row = out.setdefault(category, {"category": category})
        row[f"fy{year}"] = r["actual_revenue"]
        if year == 2025:
            row["yearly_growth_pct"] = r["growth"]
    return list(out.values())


def q16_show(r: Row) -> Row:
    return {"category": "9 TOTAL" if r["is_total_category"] else r["category"], "fiscal_year": fiscal_year_of(r["fiscal_year"]),
            "adopted_m": r["adopted_m"], "actual_m": r["actual_revenue"], "better_worse_m": r["better_worse_m"], "outturn_pct": r["outturn_pct"]}


def q16_rows(rows: list[Row]) -> list[Row]:
    """A category that only publications not read hold comes out as a row with every measure empty: the hand query has no such row."""
    return [q16_show(r) for r in rows if any(r[c] is not None for c in ("actual_revenue", "rb_adopted@net@version(first)"))]


def q18_show(r: Row) -> Row:
    month = r["forecast_statement_month"]
    return {"fiscal_month": month, "statement_month": MONTH_NAMES[month - 1], "publication_date": r["statement"],
            "revenue_year_end": r["year_revenue"], "spending_year_end": r["year_spend"], "revenue_above_adopted": r["revenue_above"],
            "spending_above_adopted": r["spending_above"], "gap": r["gap"], "revenue_post_june": r["revenue_post_june"]}


QUESTIONS: dict[str, Question] = {
    "q01": Question("SAID", {"measures": ["rev_act", "rev_plan"], "by": ["period_type", "month"], "period": AUG,
                             "formulas": {"better_worse": "rev_act - rev_plan", "variance_pct": "round(100.0 * (rev_act - rev_plan) / rev_plan, 2)"}},
                    ["period"], q01_show,
                    wrong=[("actual without period type (month and year to date added)", {"measures": ["rev_act", "rev_plan"], "period": AUG}),
                           ("all FY2027 rows added", {"measures": ["rev_act"], "by": ["fiscal_year"]})]),
    "q02": Question("SAID", {"measures": YTD, "by": ["revenue_line"], "period": AUG,
                             "formulas": {"better_worse": BETTER, "variance_pct": f"round(100.0 * ({BETTER}) / revenue_ytd_plan, 1)",
                                          "size": f"abs({BETTER})"}, "sort": ["size", "desc"], "limit": 10},
                    ["revenue_line"], rename(revenue_line="revenue_line", actual_ytd="revenue_ytd", plan_ytd="revenue_ytd_plan",
                                             better_worse="better_worse", variance_pct="variance_pct"), ordered=True,
                    wrong=[("ranked on the month, not year to date", {"measures": ["revenue_actual", "revenue_plan"], "by": ["revenue_line"], "period": AUG,
                                                                       "formulas": {"bw": "revenue_actual - revenue_plan", "size": "abs(revenue_actual - revenue_plan)"},
                                                                       "sort": ["size", "desc"], "limit": 3})]),
    "q03": Question("SAID", {"measures": ["agency_spend_ytd", "agency_spend_plan"], "by": ["agency"], "period": AUG,
                             "formulas": {"over_plan": OVER, "over_pct": f"round(100.0 * ({OVER}) / agency_spend_plan, 1)"},
                             "having": {"over_plan": {"gt": 0}}, "sort": ["over_plan", "desc"]},
                    ["agency"], rename(agency="agency", actual_ytd="agency_spend_ytd", plan_ytd="agency_spend_plan", over_plan="over_plan",
                                       over_pct="over_pct"),
                    wrong=[("the month only", {"measures": ["agency_spend_month", "agency_spend_month_plan"], "by": ["agency"], "period": AUG,
                                "filters": {"agency": ["City University"]}})]),
    "q04": Question("SAID", {"measures": ["statement_date", "opening_balance", "closing_balance"], "by": ["month"],
                             "period": ["2025-08-01", "2026-08-31"], "filters": {"month_of_year": [8]}, "sort": ["month", "desc"]},
                    ["fisc_yr"], q04_show,
                    wrong=[("no publication chosen", {"measures": ["closing_balance"], "by": ["month"], "period": AUG}),
                           ("the last month in the table", {"measures": ["closing_balance"], "by": ["month"], "sort": ["month", "desc"], "limit": 1})]),
    "q05": Question("SAID", {"measures": ["adopted@overtime_codes", "modified@overtime_codes", "planned@overtime_codes"],
                             "by": ["agency_number", "agency_name"], "filters": {"budget_fy": [2027]},
                             "formulas": {"a": "round(adopted@overtime_codes / 1000000.0, 1)", "m": "round(modified@overtime_codes / 1000000.0, 1)",
                                          "p": "round(planned@overtime_codes / 1000000.0, 1)",
                                          "d": "round((planned@overtime_codes - modified@overtime_codes) / 1000000.0, 1)"},
                             "sort": ["planned@overtime_codes", "desc"], "limit": 10},
                    ["agency_number"], rename(agency_number="agency_number", agency="agency_name", prior_year_adopted_m="a", prior_year_modified_m="m",
                                              new_year_adopted_m="p", new_minus_prior_modified_m="d"), ordered=True,
                    wrong=[("fiscal_year 2027 read as the year of the modified column", {"measures": ["modified@overtime_codes"], "by": ["agency_name"],
                             "filters": {"budget_fy": [2027], "agency_number": ["056"]}})]),
    "q06": Question("SAID", {"measures": ["revenue_ytd@shift(-1, year)", "revenue_ytd"], "by": ["revenue_source"], "period": AUG, "totals": True,
                             "formulas": {"change": "revenue_ytd - revenue_ytd@shift(-1, year)",
                                          "change_pct": "round(100.0 * (revenue_ytd - revenue_ytd@shift(-1, year)) / revenue_ytd@shift(-1, year), 1)"}},
                    ["source"], lambda r: {"source": "99 Total" if r["is_total"] else r["revenue_source"], "prior_ytd": r["revenue_ytd@shift(-1, year)"],
                                           "current_ytd": r["revenue_ytd"], "change": r["change"], "change_pct": r["change_pct"]},
                    wrong=[("this year's two months against last year's latest year to date (May, three months back)",
                            {"measures": ["revenue_ytd", "revenue_ytd@shift(-3, month)"], "period": AUG,
                             "formulas": {"pct": "round(100.0 * (revenue_ytd - revenue_ytd@shift(-3, month)) / revenue_ytd@shift(-3, month), 1)"}})]),
    "q07": Question("SAID", {"measures": ["planned"], "by": ["agency_number", "agency_name"], "filters": {"budget_fy": [2027]}, "totals": True,
                             "others": True, "formulas": {"gross_bn": "round(planned / 1000000000.0, 3)",
                                                          "intra_city_bn": "round(coalesce(planned@intra, 0) / 1000000000.0, 3)",
                                                          "net_bn": "round((planned - coalesce(planned@intra, 0)) / 1000000000.0, 3)",
                                                          "net_dollars": "planned - coalesce(planned@intra, 0)"},
                             "sort": ["net_dollars", "desc"], "limit": 10},
                    ["agency"], q07_show, missing=["place"], ordered=True,
                    wrong=[("gross, intra-city left in", {"measures": ["planned"], "filters": {"budget_fy": [2027]}}),
                           ("the column named adopted", {"measures": ["adopted"], "filters": {"budget_fy": [2027]}}),
                           ("all publications of 2027", {"measures": ["planned"], "filters": {"budget_fy": [2027]}})]),
    "q08": Question("SAID", {"measures": ["statement_date", "revenue_actual", "revenue_plan", "revenue_ytd", "revenue_ytd_plan"], "by": ["month"],
                             "period": ["2025-07-01", "2026-06-30"], "fill": False,
                             "formulas": {"better_worse": "revenue_actual - revenue_plan",
                                          "restatement": "revenue_ytd - coalesce(previous(revenue_ytd), 0) - revenue_actual"}},
                    ["fiscal_month"], q08_show,
                    wrong=[("year-to-date rows added as months", {"measures": ["rev_act"], "filters": {"period_type": ["Year-to-Date"]},
                                                                   "period": ["2025-07-01", "2026-06-30"]}),
                           ("by day", {"measures": ["revenue_ytd"], "by": ["day"], "period": ["2025-07-01", "2025-07-05"]})]),
    "q09": Question("SAID", {"measures": ["inflows", "outflows", "closing_balance", "balance_kind"], "by": ["month"],
                             "period": ["2026-07-01", "2027-06-30"],
                             "formulas": {"mark": "CASE WHEN rank(0 - closing_balance, all) = 1 THEN 'lowest' ELSE '' END"}},
                    ["fiscal_month"], q09_show,
                    wrong=[("rank() without all", {"measures": ["closing_balance"], "by": ["month"], "period": ["2026-07-01", "2027-06-30"],
                                                   "formulas": {"lowest": "rank(0 - closing_balance) = 1"}})]),
    "q10": Question("SAID", {"measures": ["spend_ytd", "ps_ytd", "spend_ytd_plan", "ps_ytd_plan"], "by": ["agency"], "period": AUG,
                             "formulas": {"otps": "spend_ytd - ps_ytd", "share": "round(100.0 * ps_ytd / spend_ytd, 1)",
                                          "ps_under": "ps_ytd_plan - ps_ytd", "otps_under": "(spend_ytd_plan - ps_ytd_plan) - (spend_ytd - ps_ytd)"},
                             "having": {"ps_ytd": {"not": [0]}}, "sort": ["spend_ytd", "desc"]},
                    ["agency"], rename(agency="agency", total_actual="spend_ytd", ps_actual="ps_ytd", otps_actual="otps", ps_share_pct="share",
                                       ps_under_plan="ps_under", otps_under_plan="otps_under"),
                    wrong=[("the city share over all lines", {"measures": ["ps_ytd", "spend_ytd"], "period": AUG,
                                                              "formulas": {"share": "round(100.0 * ps_ytd / spend_ytd, 1)"}})]),
    "q11": Question("SAID", {"measures": ["spend_ytd", "year_spend@ignore(month_of_year)@total(month)", "ytd_through"], "by": ["month", "statement"],
                             "period": ["2025-07-01", "2027-06-30"], "filters": {"month_of_year": [8]},
                             "formulas": {"used_pct": "round(100.0 * spend_ytd / year_spend@ignore(month_of_year)@total(month), 2)",
                                          "straight_line_pct": "round(100.0 * ytd_through / 12, 2)"},
                             "having": {"ytd_through": {"empty": False}}},
                    ["fisc_yr"], q11_show,
                    wrong=[("2 months of 12 as the pace", {"measures": ["spend_ytd"], "period": AUG, "formulas": {"straight": "round(100.0 * 2 / 12, 2)"}}),
                           ("a forecast year by fiscal_year alone", {"measures": ["year_spend", "year_revenue"], "by": ["fiscal_year"]})]),
    "q12": Question("SAID", {"measures": ["adopted_positions", "modified_positions", "planned_positions"], "by": ["agency_number", "agency_name"],
                             "filters": {"budget_fy": [2027]}, "totals": True, "formulas": {"change": "planned_positions - adopted_positions"},
                             "sort": ["planned_positions", "desc"], "limit": 10},
                    ["agency"], lambda r: {"agency": "TOTAL, ALL AGENCIES" if r["is_total"] else r["agency_name"], "prior_adopted": r["adopted_positions"],
                                           "prior_modified": r["modified_positions"], "new_adopted": r["planned_positions"], "change_vs_adopted": r["change"]},
                    wrong=[("positions over all publications of 2027", {"measures": ["planned_positions"], "filters": {"budget_fy": [2027]}})]),
    "q13": Question("SAID", {"measures": ["year_budget"], "by": ["publication", "version"], "filters": {"fy": [2026]},
                             "formulas": {"fy2026_bn": "round(year_budget / 1000000000.0, 3)",
                                          "change_bn": "round((budget_modified - budget_adopted) / 1000000000.0, 3)"}},
                    ["publication_date"], q13_show,
                    wrong=[("fiscal_year 2026, the modified column (it is FY2025's)", {"measures": ["modified"], "filters": {"budget_fy": [2026]}})]),
    "q14": Question("SAID", {"measures": ["rb_adopted", "rb_year2"], "by": ["funding_source"], "filters": {"budget_fy": [2026]},
                             "formulas": {"prior_bn": "round(rb_adopted / 1000000000.0, 3)", "next_bn": "round(rb_year2 / 1000000000.0, 3)",
                                          "share": "round(100.0 * nullif(rb_year2@net, 0) / rb_year2@net@total(funding_source), 2)"}},
                    ["funding_source"], q14_show,
                    wrong=[("adopted column (FY2026) read as the new year", {"measures": ["rb_adopted"], "filters": {"budget_fy": [2026]}}),
                           ("share with intra-city in the base", {"measures": ["rb_year2"], "by": ["funding_source"], "filters": {"budget_fy": [2026]},
                                                                   "formulas": {"share": "round(100.0 * rb_year2 / rb_year2@total(funding_source), 2)"}})]),
    "q15": Question("SAID", {"measures": ["actual_revenue"], "by": ["fiscal_year", "actual_category"], "subtotals": ["fiscal_year"],
                             "period": ["2018-07-01", "2025-06-30"],
                             "formulas": {"growth": "round(100 * (power(actual_revenue / actual_revenue@shift(-6, fiscal_year), 1.0 / 6) - 1), 2)"}},
                    ["category"], pivot=q15_pivot,
                    wrong=[("a measure without a where: 184,872 with the total rows, until stored_totals", {"measures": ["naive_actual"], "by": ["fiscal_year"],
                                                                                                        "period": ["2018-07-01", "2019-06-30"]})]),
    "q16": Question("SAID", {"measures": ["actual_revenue", "rb_adopted@net@version(first)"], "by": ["fiscal_year", "category"],
                             "period": ["2018-07-01", "2025-06-30"], "subtotals": ["fiscal_year"],
                             "formulas": {"adopted_m": "round(rb_adopted@net@version(first) / 1000000)",
                                          "better_worse_m": "round(actual_revenue - rb_adopted@net@version(first) / 1000000)",
                                          "outturn_pct": "CASE WHEN rb_adopted@net@version(first) > 0 THEN "
                                                         "round(100.0 * actual_revenue / (rb_adopted@net@version(first) / 1000000), 1) END"}},
                    ["category", "fiscal_year"], pivot=q16_rows,
                    wrong=[("against the final modified budget", {"measures": ["actual_revenue", "rb_modified@net"], "by": ["fiscal_year"],
                             "period": ["2020-07-01", "2021-06-30"]})]),
    "q17": Question("SAID", {"measures": ["years", "years_over", "budget_adopted", "budget_modified", "overrun", "smallest_overrun_pct", "largest_overrun_pct"],
                             "by": ["agency_number", "agency_title"], "filters": {"fy": [2021, 2022, 2023, 2024, 2025]},
                             "having": {"years": 5, "years_over": 5},
                             "formulas": {"a": "round(budget_adopted / 1000000.0)", "f": "round(budget_modified / 1000000.0)",
                                          "added": "round(overrun / 1000000.0)", "pct": "round(100.0 * overrun / budget_adopted, 1)",
                                          "lo": "round(smallest_overrun_pct, 1)", "hi": "round(largest_overrun_pct, 1)"},
                             "sort": ["overrun", "desc"]},
                    ["agency_number"], rename(agency_number="agency_number", agency="agency_title", adopted_5y_m="a", final_5y_m="f", added_m="added",
                                              added_pct="pct", smallest_year_pct="lo", largest_year_pct="hi"), ordered=True,
                    wrong=[("the label taken as the year", {"measures": ["years", "years_over"], "by": ["agency_number"],
                             "filters": {"fy": [2020, 2021, 2022, 2023, 2024]}, "having": {"years": 5, "years_over": 5}})]),
    "q18": Question("SAID", {"measures": ["year_revenue", "year_spend", "revenue_post_june", "forecast_statement_month"], "by": ["statement", "vintage"],
                             "filters": {"fy": [2026]}, "sort": [["forecast_statement_month", "asc"]],
                             "formulas": {"revenue_above": "round(year_revenue - budget_adopted@net@total(statement, vintage) / 1000000)",
                                          "spending_above": "round(year_spend - budget_adopted@net@total(statement, vintage) / 1000000)",
                                          "gap": "year_revenue - year_spend"}},
                    ["publication_date", "revenue_post_june"], q18_show, ordered=True,
                    wrong=[("Post June left out", {"measures": ["year_revenue"], "by": ["statement", "vintage"], "filters": {"fy": [2026]},
                                                    "period": ["2025-07-01", "2026-05-31"]})]),
    "q19": Question("SAID", {"measures": ["budget_codes"], "by": ["step"], "filters": {"budget_fy": [2027]}, "totals": True,
                             "formulas": {"old_m": "round(adopted / 1000000.0, 1)", "new_m": "round(planned / 1000000.0, 1)",
                                          "change_m": "round((planned - adopted) / 1000000.0, 1)"}, "sort": ["step", "asc"]},
                    ["step"], lambda r: {"step": "9 TOTAL" if r["is_total"] else r["step"], "budget_codes": r["budget_codes"],
                                         "fy2026_adopted_m": r["old_m"], "fy2027_adopted_m": r["new_m"], "change_m": r["change_m"]}),
    "q20": Question("SAID", {"measures": ["forecasts"], "by": ["months_ahead"], "filters": {"fy": [2022, 2023, 2024, 2025, 2026], "months_ahead": {"gt": 0}},
                             "having": {"forecasts": {"gt": 0}}, "sort": ["months_ahead", "asc"],
                             "formulas": {"mae": "round(mean_abs_error)", "bias": "round(mean_error)", "median": "round(median_error)",
                                          "low_n": "coalesce(too_low, 0)", "high_n": "coalesce(too_high, 0)"}},
                    ["months_ahead"], rename(months_ahead="months_ahead", forecasts="forecasts", mean_abs_error="mae", mean_error="bias",
                                             median_error="median", too_low="low_n", too_high="high_n")),
}


def same(a: Any, b: Any) -> bool:
    if isinstance(a, datetime.datetime):
        a = a.date()
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):  # NaN, as the hand query prints it
        return True
    if a is None and isinstance(b, float) and math.isnan(b):  # a growth from a negative amount: the engine leaves it empty
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) or isinstance(a, Decimal) or isinstance(b, Decimal):
        if a is None or b is None:
            return a is b
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))  # exact up to the last bit of a double
    return a == b


def connect(data: Path) -> duckdb.DuckDBPyConnection:
    tmp = TMP
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='2GB'; SET temp_directory='{tmp.as_posix()}'")
    con.execute((HERE / "views.sql").read_text(encoding="utf-8").replace("{data}", data.as_posix()))
    return con


def hand(data: Path, name: str) -> tuple[list[Row], float]:
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='2GB'; SET temp_directory='{TMP.as_posix()}'")
    start = time.perf_counter()
    cur = con.execute((HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data.as_posix()))
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    seconds = time.perf_counter() - start
    con.close()
    return rows, seconds


def as_rows(result: Any) -> list[Row]:
    return [dict(r) if isinstance(r, dict) else dict(zip(result.columns, r, strict=True)) for r in result.rows]


def compare(q: Question, engine_rows: list[Row], hand_rows: list[Row]) -> tuple[int, int, list[str]]:
    shown = q.pivot(engine_rows) if q.pivot else [q.show(r) for r in engine_rows]
    problems: list[str] = []
    if len(shown) != len(hand_rows):
        problems.append(f"rows: engine {len(shown)}, hand {len(hand_rows)}")
    if q.ordered:
        pairs = list(zip(shown, hand_rows, strict=False))
    else:
        def key(r: Row) -> str:
            return "|".join(str(r[k].date() if isinstance(r[k], datetime.datetime) else r[k]) for k in q.keys)

        by_key = {key(r): r for r in shown}
        pairs = []
        for h in hand_rows:
            if key(h) in by_key:
                pairs.append((by_key[key(h)], h))
            else:
                problems.append(f"no engine row for {key(h)}")
    values = 0
    for e, h in pairs:
        for column, value in h.items():
            if column in q.missing:
                continue
            values += 1
            if not same(e[column], value):
                problems.append(f"{column}: engine {e[column]!r}, hand {value!r} ({[h[k] for k in q.keys]})")
    return len(pairs), values, problems


def request_of(request: dict[str, Any]) -> dict[str, Any]:
    """A formula is answered only when `measures` names it, so each one is named there."""
    named = [name for name in request.get("formulas", {}) if name not in request["measures"]]
    return {**request, "measures": request["measures"] + named}


def naive_model(data: Path) -> Path:
    text = (HERE / "model.yaml").read_text(encoding="utf-8")
    path = TMP / "naive.yaml"
    path.write_text(text.replace("measures:\n", "measures:\n  naive_actual: {fact: actuals, agg: sum, expr: revenue_amount}\n", 1), encoding="utf-8")
    return path


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--tamper"]
    tamper = "--tamper" in sys.argv
    data = Path(args[0]).resolve()
    if (data / "parquet").is_dir():
        data = data / "parquet"
    con = connect(data)
    engine = Engine.from_file(str(naive_model(data)), con=con)
    for name in args[1:] or sorted(QUESTIONS):
        q = QUESTIONS[name]
        print(f"== {name} {q.verdict}")
        hand_rows, hand_seconds = hand(data, name)
        hand_rows = q.hand_rows(hand_rows)
        if tamper:
            column = next(c for c, v in hand_rows[-1].items()
                          if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) and c not in q.keys and c not in q.missing)
            hand_rows[-1][column] += 1
        start = time.perf_counter()
        try:
            result = engine.run(request_of(q.request))
        except (QueryError, ModelError) as e:  # a refusal is a finding, not a crash of the check
            print(f"  REFUSED {type(e).__name__}: {e}")
            continue
        seconds = time.perf_counter() - start
        pairs, values, problems = compare(q, as_rows(result), hand_rows)
        status = "MATCH" if not problems else "DIFFER"
        print(f"  {status}: {pairs} rows, {values} values compared; engine {seconds:.2f} s, hand {hand_seconds:.2f} s; hand columns not asked: {q.missing}")
        for p in problems[:8]:
            print("   ", p)
        for note in result.notes:
            print("    note:", str(note)[:250])
        for label, request in q.wrong:
            try:
                r = engine.run(request_of(request))
                rows = as_rows(r)
                print(f"  wrong ask [{label}]: {rows[:4]}{' ...' if len(rows) > 4 else ''}")
                for note in r.notes:
                    print("      note:", str(note)[:200])
            except (QueryError, ModelError) as e:
                print(f"  wrong ask [{label}]: REFUSED {str(e)[:200]}")


if __name__ == "__main__":
    main()
