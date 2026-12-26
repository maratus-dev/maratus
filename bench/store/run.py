"""Run every request of SPEC.md through the engine on DuckDB, one CSV per request (SPEC.md section 4).

    python bench/store/run.py STORE_DIR [--out DIR] [--only q01 q13 ...] [--threads N] [--memory 20GB]

STORE_DIR holds store.duckdb, built by prepare.py (REES46_DIR/store/full for the seven months, or an extract). The
answers go to DIR: by default REES46_DIR/store/engine for the full data, STORE_DIR/engine for an extract. Next to the
CSV files, summary.json lists for each request its seconds, rows and notes, and the engine's request.

A request of the spec names its measures in the store's words; REQUESTS maps each name to the model's reference
(`conversion_d30` is `conversion@D30`), so the spec says nothing of the model and the model nothing of the spec.
Every request is answered as of 2020-04-30, the last day of the data.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine

MODEL = Path(__file__).with_name("model.yaml")
AS_OF = "2020-04-30"
ALL = ["2019-10-01", "2020-04-30"]

# the spec's keys that are the model's under another name: the parts of a date
KEYS = {"hour": "hour_of_day", "weekday": "day_of_week"}

# id -> (the request without its measures, [(the spec's name, the model's reference)], formulas of the request)
Spec = tuple[dict[str, Any], list[tuple[str, str]], dict[str, str]]
REQUESTS: dict[str, Spec] = {
    # traffic and sessions
    "q01_daily_traffic": ({"by": ["day"], "period": ["2019-11-01", "2019-11-30"]},
                          [("visitors", "visitors"), ("sessions", "sessions"), ("events", "events"), ("views", "views")], {}),
    "q02_monthly_engagement": ({"by": ["month"], "period": ALL},
                               [("visitors", "visitors"), ("sessions", "sessions"), ("sessions_per_visitor", "sessions_per_visitor"),
                                ("events_per_session", "events_per_session")], {}),
    "q03_active_users": ({"by": ["day"], "period": ["2020-01-01", "2020-01-31"]},
                         [("dau", "visitors"), ("wau", "visitors@last(7, day)"), ("mau", "visitors@last(30, day)"), ("stickiness", "stickiness")], {}),
    "q04_session_quality": ({"by": ["week"], "period": ["2019-12-02", "2019-12-29"]},
                            [("sessions", "sessions"), ("bounce_rate", "bounce_rate"), ("median_session_minutes", "median_session_minutes"),
                             ("avg_session_minutes", "avg_session_minutes")], {}),
    "q05_traffic_by_hour": ({"by": ["hour"], "period": ["2020-02-01", "2020-02-29"]},
                            [("views", "views"), ("visitors", "visitors"), ("purchase_events", "purchase_events"),
                             ("view_to_purchase", "view_to_purchase")], {}),
    # conversion and funnels
    "q06_category_conversion": ({"by": ["category"], "period": ["2020-02-01", "2020-02-29"]},
                                [("views", "views"), ("carts", "carts"), ("purchase_events", "purchase_events"), ("cart_rate", "cart_rate"),
                                 ("cart_to_purchase", "cart_to_purchase"), ("view_to_purchase", "view_to_purchase")], {}),
    "q07_visitor_conversion": ({"by": ["week"], "period": ["2019-12-30", "2020-03-29"]},
                               [("visitors", "visitors"), ("buyers", "buyers"), ("visitor_conversion", "visitor_conversion")], {}),
    "q08_session_conversion": ({"by": ["month"], "period": ALL},
                               [("sessions", "sessions"), ("orders", "orders"), ("session_conversion", "session_conversion")], {}),
    "q09_user_funnel": ({"by": ["week"], "period": ["2020-01-06", "2020-02-02"]},
                        [("funnel_viewed", "purchase.viewed"), ("funnel_carted", "purchase.carted"), ("funnel_bought", "purchase.bought"),
                         ("hours_to_buy", "purchase.hours_to_buy")], {}),
    "q10_session_funnel": ({"by": ["day"], "period": ["2020-01-13", "2020-01-19"]},
                           [("session_viewed", "session_purchase.viewed"), ("session_carted", "session_purchase.carted"),
                            ("session_bought", "session_purchase.bought")], {}),
    "q11_product_funnel": ({"by": ["category"], "period": ["2020-03-01", "2020-03-07"]},
                           [("product_viewed", "product_purchase.viewed"), ("product_carted", "product_purchase.carted"),
                            ("product_bought", "product_purchase.bought")], {}),
    "q12_abandoned_carts": ({"by": ["month"], "period": ALL},
                            [("cart_sessions", "sessions@carted"), ("abandoned_sessions", "sessions@abandoned"),
                             ("abandonment_rate", "abandonment_rate"), ("abandoned_cart_value", "cart_value@abandoned")], {}),
    # revenue
    "q13_monthly_kpis": ({"by": ["month"], "period": ALL, "totals": True},
                         [("revenue", "revenue"), ("orders", "orders"), ("items", "items"), ("buyers", "buyers"), ("aov", "aov"),
                          ("items_per_order", "items_per_order"), ("arppu", "arppu"), ("orders_per_buyer", "orders_per_buyer")], {}),
    "q14_category_mix": ({"by": ["category"], "period": ["2019-12-01", "2019-12-31"]},
                         [("revenue", "revenue"), ("revenue_share", "revenue_share"), ("buyers", "buyers"), ("aov", "aov")], {}),
    "q15_top_brands": ({"by": ["brand"], "period": ["2020-01-01", "2020-03-31"], "sort": ["revenue", "desc"], "limit": 10},
                       [("revenue", "revenue"), ("brand_share", "brand_share"), ("buyers", "buyers"), ("items", "items")], {}),
    "q16_brands_in_category": ({"by": ["category", "brand"], "period": ["2020-03-01", "2020-03-31"],
                                "filters": {"category": ["electronics", "appliances"]}, "having": {"brand_rank": {"lt": 6}}},
                               [("revenue", "revenue"), ("brand_share", "brand_share"), ("brand_rank", "brand_rank")],
                               {"brand_rank": "rank(revenue, category)"}),
    "q17_order_value": ({"by": ["month"], "period": ALL},
                        [("orders", "orders"), ("aov", "aov"), ("median_order_value", "median_order_value")], {}),
    "q18_order_size": ({"by": ["order_items"], "period": ["2020-01-01", "2020-03-31"]},
                       [("orders", "orders"), ("revenue", "revenue"), ("order_share", "order_share")], {}),
    "q19_weekday": ({"by": ["weekday"], "period": ["2019-12-30", "2020-03-29"]},
                    [("revenue", "revenue"), ("orders", "orders"), ("buyers", "buyers"), ("visitors", "visitors")], {}),
    # new and returning
    "q20_new_and_returning": ({"by": ["month", "stage_month"], "period": ALL},
                              [("revenue", "revenue"), ("buyers", "buyers"), ("orders", "orders")], {}),
    "q21_buyer_lifecycle": ({"by": ["month", "lifecycle_month"], "period": ["2019-11-01", "2020-04-30"], "anchor": "first_purchase"},
                            [("buyers", "buyers")], {}),
    "q22_new_users": ({"by": ["week"], "period": ["2019-11-04", "2019-12-29"]},
                      [("new_users", "new_users"), ("new_buyers", "new_buyers")], {}),
    # cohorts
    "q23_cohort_kpis": ({"by": ["cohort_month"]},
                        [("new_users", "new_users"), ("conversion_d7", "conversion@D7"), ("conversion_d30", "conversion@D30"),
                         ("arpu_d7", "arpu@D7"), ("arpu_d30", "arpu@D30"), ("arppu_d30", "arppu@D30")], {}),
    "q24_revenue_triangle": ({"by": ["cohort_month", "life_month"]},
                             [("new_users", "new_users"), ("arpu", "arpu"), ("conversion", "conversion"), ("cumulative_arpu", "cumulative_arpu")],
                             {"cumulative_arpu": "running(arpu)"}),
    "q25_weekly_retention": ({"by": ["cohort_week", "life_week"], "cohort": ["2019-11-04", "2019-12-01"]},
                             [("new_users", "new_users"), ("active_users", "visitors"), ("retention", "retention")], {}),
    "q26_first_category": ({"by": ["first_category"], "cohort": ["2019-11-01", "2019-12-31"]},
                           [("new_users", "new_users"), ("conversion_d30", "conversion@D30"), ("arpu_d30", "arpu@D30")], {}),
    "q27_repeat_after_first_purchase": ({"by": ["cohort_month"], "anchor": "first_purchase"},
                                        [("new_buyers_d30", "new_buyers@D30"), ("repeat_buyers_30d", "new_buyers@D30@repeat_30d"),
                                         ("repeat_rate", "new_buyers@D30@share(repeat_30d)")], {}),
    "q28_time_to_first_purchase": ({"by": ["cohort_month"]},
                                   [("new_users", "new_users"), ("eventual_buyers", "eventual_buyers"),
                                    ("avg_days_to_first_purchase", "days_to_first_purchase"),
                                    ("median_days_to_first_purchase", "median_days_to_first_purchase")], {}),
    # without the whales
    "q29_whales": ({"by": ["month"], "period": ALL},
                   [("arppu", "arppu"), ("arppu_no_whales", "arppu@no_whales"), ("whale_revenue_share", "whale_revenue_share")], {}),
    "q30_cohort_arpu_trimmed": ({"by": ["cohort_month"]},
                                [("arpu_d30", "arpu@D30"), ("arpu_d30_no_whales", "arpu@D30@no_whales")], {}),
    # time comparisons
    "q31_month_over_month": ({"by": ["month"], "period": ["2019-11-01", "2020-04-30"]},
                             [("revenue", "revenue"), ("revenue_prev_month", "revenue@shift(-1, month)"),
                              ("revenue_change", "revenue@relative_change(-1, month)"), ("buyers", "buyers"),
                              ("buyers_prev_month", "buyers@shift(-1, month)")], {}),
    "q32_rolling_and_mtd": ({"by": ["day"], "period": ["2020-03-01", "2020-03-31"]},
                            [("revenue", "revenue"), ("revenue_7d", "revenue@last(7, day)"), ("buyers_7d", "buyers@last(7, day)"),
                             ("revenue_mtd", "revenue@to_date(month)"), ("revenue_mtd_prev_month", "revenue@to_date(month)@shift(-1, month)")], {}),
    "q33_period_vs_previous": ({"period": ["2020-03-01", "2020-03-20"]},
                               [("revenue", "revenue"), ("orders", "orders"), ("revenue_prev_period", "revenue@shift(-1, period)"),
                                ("orders_prev_period", "orders@shift(-1, period)"), ("revenue_change", "revenue@relative_change(-1, period)")], {}),
    # prices
    "q34_catalog_prices": ({"by": ["month", "category"], "period": ["2019-11-01", "2020-04-30"]},
                           [("priced_products", "priced_products"), ("avg_list_price", "avg_list_price"), ("price_changes", "price_changes"),
                            ("price_cuts", "price_cuts")], {}),
    # baskets and loyalty
    "q35_cross_category_buyers": ({"period": ["2020-01-01", "2020-03-31"]},
                                  [("buyers", "buyers"), ("electronics_buyers", "buyers@electronics_buyer"), ("cross_buyers", "buyers@cross_buyer"),
                                   ("cross_buyer_share", "buyers@share(cross_buyer)")], {}),
    "q36_repeat_buyers": ({"by": ["month"], "period": ALL},
                          [("buyers", "buyers"), ("repeat_buyers", "repeat_buyers"), ("repeat_buyer_share", "repeat_buyer_share")], {}),
}


def request(spec: Spec) -> dict[str, Any]:
    base, measures, formulas = spec
    r = {**base, "measures": [ref for _, ref in measures], "as_of": AS_OF}
    if "by" in r:
        r["by"] = [KEYS.get(k, k) for k in r["by"]]
    if formulas:
        r["formulas"] = formulas
    if "sort" in r:     # the spec sorts by its own name; the engine by the reference it maps to
        names = dict(measures)
        r["sort"] = [names.get(r["sort"][0], r["sort"][0]), r["sort"][1]]
    return r


def cell(v: Any) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time() else v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float):
        return repr(v)
    return str(v)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("store", type=Path, help="the directory of store.duckdb (prepare.py)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--only", nargs="+", help="request ids or their prefixes (q01 ...)")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--memory", default="20GB")
    a = ap.parse_args()
    out = a.out or (a.store.parent / "engine" if a.store.name == "full" else a.store / "engine")
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(a.store / "store.duckdb"), read_only=True)
    tmp = a.store.parent / "tmp"
    tmp.mkdir(exist_ok=True)
    con.execute(f"SET memory_limit = '{a.memory}'; SET temp_directory = '{tmp.as_posix()}'; SET preserve_insertion_order = false")
    if a.threads:
        con.execute(f"SET threads = {a.threads}")
    engine = Engine.from_file(MODEL, con=con)
    summary_path = out / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    for rid, spec in REQUESTS.items():
        if a.only and not any(rid.startswith(o) for o in a.only):
            continue
        req = request(spec)
        t = time.perf_counter()
        try:
            res = engine.run(req)
        except Exception as e:  # noqa: BLE001 - a request the model cannot answer is a finding, not the end of the run
            summary[rid] = {"error": f"{type(e).__name__}: {e}", "request": req}
            print(f"{rid:36} ERROR {type(e).__name__}: {e}", flush=True)
            continue
        secs = time.perf_counter() - t
        names = {**{ref: name for name, ref in spec[1]}, **{key: name for name, key in KEYS.items()}}
        header = [names.get(c, c) for c in res.columns]
        with (out / f"{rid}.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(header)
            w.writerows([cell(v) for v in row] for row in res.rows)
        summary[rid] = {"seconds": round(secs, 2), "rows": len(res.rows), "notes": [f"{getattr(n, 'code', '')}: {n}" for n in res.notes],
                        "request": req}
        print(f"{rid:36} {secs:8.1f} s {len(res.rows):6} rows  {' '.join(sorted({getattr(n, 'code', '') for n in res.notes}))}", flush=True)
        summary_path.write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    summary_path.write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
