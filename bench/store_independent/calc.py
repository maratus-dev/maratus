"""The 36 requests of the store spec, computed independently in Polars from the raw REES46 events.

    python calc.py DATA_DIR prepare [--sample K]     # raw events -> compact copy + products/users/purchases tables
    python calc.py DATA_DIR run [--sample K] [--only q01_daily_traffic,...]

DATA_DIR is the folder holding parquet/events/2019-10.parquet ... 2020-04.parquet. The work files go to
DATA_DIR/store/polars_work (polars_dev_work with --sample), the answers to DATA_DIR/store/polars (polars_dev).

One function per request, named by its id; the rules of spec section 3 are in rules.py, sections 1-2 in data.py.
Sums of prices are kept in whole cents (Int64, exact) and divided by 100 only for the answer.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import sys
import time
from collections.abc import Callable
from functools import cached_property
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import data
import polars as pl
import prices
from rules import (
    AS_OF,
    calendar_cross,
    calendar_rows,
    change,
    d,
    days,
    fill,
    funnel,
    funnel_counts,
    in_window,
    last_n_days,
    last_old_enough,
    money,
    month_of,
    periods,
    prev_month,
    ratio,
    same_days_prev_month,
    session_totals,
    share,
    step_of,
    triangle_rows,
    week_of,
    whales,
)

ALL_MONTHS = (d("2019-10-01"), AS_OF)
COHORT_MONTHS = periods("month", *ALL_MONTHS)


class Ctx:
    """The prepared data of one run; the small tables are read once."""

    def __init__(self, work: Path) -> None:
        self.work = work

    def ev(self, lo: dt.date, hi: dt.date) -> pl.LazyFrame:
        return data.events(self.work, lo, hi)

    @cached_property
    def products(self) -> pl.DataFrame:
        return data.products(self.work).select("pid", "category", "brand")

    @cached_property
    def users(self) -> pl.DataFrame:
        return data.users(self.work).with_columns(cohort_month=month_of(pl.col("first_day")))

    @cached_property
    def buys(self) -> pl.DataFrame:
        """Every purchase event with its day, its product's category and brand, and its user's first days."""
        return (data.purchases(self.work).join(self.products, on="pid", how="left")
                .join(self.users.select("uid", "first_day", "first_purchase_day", "cohort_month"), on="uid", how="left"))

    def buys_in(self, lo: dt.date, hi: dt.date) -> pl.DataFrame:
        return self.buys.filter(pl.col("day").is_between(lo, hi))


def sales() -> list[pl.Expr]:
    """Section 2: revenue (cents), orders (distinct non-empty sessions), items, buyers of the purchases of a row."""
    return [pl.col("cents").sum().alias("revenue_c"), pl.col("sess").drop_nulls().n_unique().alias("orders"),
            pl.len().alias("items"), pl.col("uid").n_unique().alias("buyers")]


def by_month(c: Ctx, lo: dt.date, hi: dt.date, fn: Callable[[pl.LazyFrame], pl.DataFrame]) -> pl.DataFrame:
    """Applies fn to the events of each month of lo..hi separately (memory), adding the `month` key."""
    parts = [fn(c.ev(max(lo, m), min(hi, data.month_end(m)))).with_columns(month=pl.lit(m)) for m in periods("month", lo, hi)]
    return pl.concat(parts)


# --- Traffic and sessions --------------------------------------------------------------------------------------------

def q01_daily_traffic(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-01"), d("2019-11-30")
    v = c.ev(lo, hi).group_by("day").agg(
        visitors=pl.col("uid").n_unique(), sessions=pl.col("sess").drop_nulls().n_unique(), events=pl.len(),
        views=(pl.col("et") == "view").sum()).collect(engine="streaming")
    return fill(calendar_rows("day", "day", lo, hi), v, ["visitors", "sessions", "events", "views"])


def q02_monthly_engagement(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    v = by_month(c, lo, hi, lambda ev: ev.select(
        visitors=pl.col("uid").n_unique(), sessions=pl.col("sess").drop_nulls().n_unique(),
        session_events=pl.col("sess").is_not_null().sum()).collect(engine="streaming"))
    out = fill(calendar_rows("month", "month", lo, hi), v, ["visitors", "sessions", "session_events"])
    return out.select("month", "visitors", "sessions", sessions_per_visitor=ratio("sessions", "visitors"),
                      events_per_session=ratio("session_events", "sessions"))


def q03_active_users(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2020-01-01"), d("2020-01-31")
    user_days = c.ev(last_n_days(lo, 30)[0], hi).select("uid", "day").unique().collect(engine="streaming")

    def active(day: dt.date, n: int) -> int:
        a, b = last_n_days(day, n)
        return user_days.filter(pl.col("day").is_between(a, b))["uid"].n_unique()

    rows = [(x, active(x, 1), active(x, 7), active(x, 30)) for x in days(lo, hi)]
    out = pl.DataFrame(rows, schema={"day": pl.Date, "dau": pl.Int64, "wau": pl.Int64, "mau": pl.Int64}, orient="row")
    return out.with_columns(stickiness=ratio("dau", "mau"))


def q04_session_quality(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-12-02"), d("2019-12-29")
    per = (c.ev(lo, hi).filter(pl.col("sess").is_not_null()).group_by(week=week_of(pl.col("day")), sess=pl.col("sess"))
           .agg(tmin=pl.col("t").min(), tmax=pl.col("t").max()).collect(engine="streaming"))
    totals = session_totals(c.work, per.select("sess").unique())  # rule 3.10: a bounce is judged on the whole data
    per = per.join(totals.select("sess", "events"), on="sess", how="left").with_columns(
        minutes=(pl.col("tmax") - pl.col("tmin")).dt.total_microseconds() / 60_000_000)
    v = per.group_by("week").agg(sessions=pl.len(), bounces=(pl.col("events") == 1).sum(),
                                 median_session_minutes=pl.col("minutes").median(), avg_session_minutes=pl.col("minutes").mean())
    out = fill(calendar_rows("week", "week", lo, hi), v, ["sessions", "bounces"])
    return out.select("week", "sessions", bounce_rate=ratio("bounces", "sessions"), median_session_minutes="median_session_minutes",
                      avg_session_minutes="avg_session_minutes")


def q05_traffic_by_hour(c: Ctx) -> pl.DataFrame:
    v = c.ev(d("2020-02-01"), d("2020-02-29")).group_by(hour=pl.col("t").dt.hour().cast(pl.Int64)).agg(
        views=(pl.col("et") == "view").sum(), visitors=pl.col("uid").n_unique(),
        purchase_events=(pl.col("et") == "purchase").sum()).collect(engine="streaming")
    return v.with_columns(view_to_purchase=ratio("purchase_events", "views")).sort("hour")


# --- Conversion and funnels ------------------------------------------------------------------------------------------

def q06_category_conversion(c: Ctx) -> pl.DataFrame:
    ev = c.ev(d("2020-02-01"), d("2020-02-29")).join(c.products.lazy(), on="pid", how="left")
    v = ev.group_by("category").agg(views=(pl.col("et") == "view").sum(), carts=(pl.col("et") == "cart").sum(),
                                    purchase_events=(pl.col("et") == "purchase").sum()).collect(engine="streaming")
    return v.with_columns(cart_rate=ratio("carts", "views"), cart_to_purchase=ratio("purchase_events", "carts"),
                          view_to_purchase=ratio("purchase_events", "views")).sort("category")


def q07_visitor_conversion(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-12-30"), d("2020-03-29")
    users = (c.ev(lo, hi).group_by(week=week_of(pl.col("day")), uid=pl.col("uid"))
             .agg(bought=(pl.col("et") == "purchase").any()).collect(engine="streaming"))
    v = users.group_by("week").agg(visitors=pl.len(), buyers=pl.col("bought").sum())
    out = fill(calendar_rows("week", "week", lo, hi), v, ["visitors", "buyers"])
    return out.with_columns(visitor_conversion=ratio("buyers", "visitors"))


def q08_session_conversion(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    v = by_month(c, lo, hi, lambda ev: ev.select(
        sessions=pl.col("sess").drop_nulls().n_unique(),
        orders=pl.col("sess").filter(pl.col("et") == "purchase").drop_nulls().n_unique()).collect(engine="streaming"))
    out = fill(calendar_rows("month", "month", lo, hi), v, ["sessions", "orders"])
    return out.with_columns(session_conversion=ratio("orders", "sessions"))


FUNNEL_PARTS = 8  # the keys are processed in eight groups (key % 8): each key's best start needs only its own events


def _best_starts(c: Ctx, lo: dt.date, hi: dt.date, key: str, hold: tuple[str, ...] = (), tie: pl.DataFrame | None = None) -> pl.DataFrame:
    """Rule 3.11 per key: starts are the views of the period; the carts and purchases read are those up to a day after the
    period (a later one reaches no step). `tie`: pid -> category, the third order of the best start (q11)."""
    out = []
    for part in range(FUNNEL_PARTS):
        ev = c.ev(lo, hi + dt.timedelta(days=1)).filter(pl.col(key).is_not_null(), pl.col(key) % FUNNEL_PARTS == part)
        starts = ev.filter(pl.col("et") == "view", pl.col("day") <= hi).select(key, *hold, t1="t").unique().collect(engine="streaming")
        steps = ev.filter(pl.col("et") != "view").select(key, *hold, "et", "t").collect(engine="streaming")
        if tie is not None:
            starts = starts.join(tie, on="pid", how="left")
        out.append(funnel(starts, steps.filter(pl.col("et") == "cart"), steps.filter(pl.col("et") == "purchase"), key=[key], hold=list(hold),
                          tie=None if tie is None else "category"))
    return pl.concat(out)


def q09_user_funnel(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2020-01-06"), d("2020-02-02")
    best = _best_starts(c, lo, hi, "uid").with_columns(week=week_of(pl.col("t1").dt.date()))
    v = funnel_counts(best, ["week"], ("funnel_viewed", "funnel_carted", "funnel_bought")).join(
        best.filter(pl.col("step") == 2).group_by("week").agg(
            hours_to_buy=((pl.col("t3") - pl.col("t1")).dt.total_microseconds() / 3_600_000_000).median()), on="week", how="left")
    return fill(calendar_rows("week", "week", lo, hi), v, ["funnel_viewed", "funnel_carted", "funnel_bought"])


def q10_session_funnel(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2020-01-13"), d("2020-01-19")
    best = _best_starts(c, lo, hi, "sess").with_columns(day=pl.col("t1").dt.date())
    v = funnel_counts(best, ["day"], ("session_viewed", "session_carted", "session_bought"))
    return fill(calendar_rows("day", "day", lo, hi), v, ["session_viewed", "session_carted", "session_bought"])


def q11_product_funnel(c: Ctx) -> pl.DataFrame:
    best = _best_starts(c, d("2020-03-01"), d("2020-03-07"), "uid", hold=("pid",), tie=c.products.select("pid", "category"))
    return funnel_counts(best, ["category"], ("product_viewed", "product_carted", "product_bought")).sort("category")


def q12_abandoned_carts(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    whole = data.scan_all(c.work).filter(pl.col("sess").is_not_null())
    cart_sessions = whole.filter(pl.col("et") == "cart").select("sess").unique().collect(engine="streaming")  # rule 3.10
    bought = c.buys.select("sess").drop_nulls().unique()
    abandoned = cart_sessions.join(bought, on="sess", how="anti")

    def month(ev: pl.LazyFrame) -> pl.DataFrame:
        ev = ev.filter(pl.col("sess").is_not_null())
        sess = ev.select("sess").unique()
        return pl.concat([
            sess.join(cart_sessions.lazy(), on="sess", how="semi").select(cart_sessions=pl.len()).collect(engine="streaming"),
            sess.join(abandoned.lazy(), on="sess", how="semi").select(abandoned_sessions=pl.len()).collect(engine="streaming"),
            ev.filter(pl.col("et") == "cart").join(abandoned.lazy(), on="sess", how="semi")
              .select(value_c=pl.col("cents").sum()).collect(engine="streaming"),
        ], how="horizontal")

    out = fill(calendar_rows("month", "month", lo, hi), by_month(c, lo, hi, month), ["cart_sessions", "abandoned_sessions", "value_c"])
    return out.select("month", "cart_sessions", "abandoned_sessions", abandonment_rate=ratio("abandoned_sessions", "cart_sessions"),
                      abandoned_cart_value=money("value_c"))


# --- Revenue ---------------------------------------------------------------------------------------------------------

def _kpis(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_columns(revenue=money("revenue_c")).with_columns(
        aov=ratio("revenue", "orders"), items_per_order=ratio("items", "orders"), arppu=ratio("revenue", "buyers"),
        orders_per_buyer=ratio("orders", "buyers"))


def q13_monthly_kpis(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    b = c.buys_in(lo, hi)
    rows = fill(calendar_rows("month", "month", lo, hi), b.group_by(month=month_of(pl.col("day"))).agg(sales()),
                ["revenue_c", "orders", "items", "buyers"]).with_columns(is_total=pl.lit(False))
    total = b.select(sales()).with_columns(month=pl.lit(None, dtype=pl.Date), is_total=pl.lit(True))
    out = _kpis(pl.concat([rows, total.select(rows.columns)]))
    return out.select("month", "revenue", "orders", "items", "buyers", "aov", "items_per_order", "arppu", "orders_per_buyer", "is_total")


def q14_category_mix(c: Ctx) -> pl.DataFrame:
    # SPEC-AMBIGUITY: aov per category = the category's revenue / its orders, an order being a distinct session among the
    # category's purchases (rule 3.3): a session that bought in two categories is an order in both rows. Same for q19, q20.
    v = _kpis(c.buys_in(d("2019-12-01"), d("2019-12-31")).group_by("category").agg(sales()))
    return v.select("category", "revenue", revenue_share=share("revenue_c"), buyers="buyers", aov="aov").sort("category")


def q15_top_brands(c: Ctx) -> pl.DataFrame:
    v = _kpis(c.buys_in(d("2020-01-01"), d("2020-03-31")).group_by("brand").agg(sales()))
    v = v.with_columns(brand_share=share("revenue_c")).sort("revenue_c", descending=True)
    # SPEC-AMBIGUITY: a revenue tie at the 10th place would make "the 10 rows" ambiguous: checked absent (stop if present).
    if v.height > 10 and v["revenue_c"][9] == v["revenue_c"][10]:
        raise SystemExit("q15: a revenue tie at the 10th place")
    return v.head(10).select("brand", "revenue", "brand_share", "buyers", "items")


def q16_brands_in_category(c: Ctx) -> pl.DataFrame:
    b = c.buys_in(d("2020-03-01"), d("2020-03-31")).filter(pl.col("category").is_in(["electronics", "appliances"]))
    v = b.group_by("category", "brand").agg(revenue_c=pl.col("cents").sum())
    v = v.with_columns(revenue=money("revenue_c"), brand_share=share("revenue_c", ["category"]),
                       brand_rank=pl.col("revenue_c").rank("min", descending=True).over("category").cast(pl.Int64))
    return v.filter(pl.col("brand_rank") <= 5).select("category", "brand", "revenue", "brand_share", "brand_rank").sort("category", "brand_rank")


def q17_order_value(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    b = c.buys_in(lo, hi).with_columns(month=month_of(pl.col("day")))
    orders = b.filter(pl.col("sess").is_not_null()).group_by("month", "sess").agg(value_c=pl.col("cents").sum())
    v = b.group_by("month").agg(sales()).join(
        orders.group_by("month").agg(median_c=pl.col("value_c").median()), on="month", how="left")
    out = _kpis(fill(calendar_rows("month", "month", lo, hi), v, ["revenue_c", "orders", "items", "buyers"]))
    return out.select("month", "orders", "aov", median_order_value=money("median_c"))


def _items_bin(n: pl.Expr) -> pl.Expr:
    return pl.when(n >= 10).then(10).when(n >= 5).then(5).when(n >= 3).then(3).otherwise(n)


def q18_order_size(c: Ctx) -> pl.DataFrame:
    items = c.buys.filter(pl.col("sess").is_not_null()).group_by("sess").agg(n=pl.len())  # rule 3.10: over the whole data
    b = c.buys_in(d("2020-01-01"), d("2020-03-31")).join(items, on="sess", how="left")
    v = b.group_by(order_items=_items_bin(pl.col("n")).cast(pl.Int64)).agg(
        orders=pl.col("sess").drop_nulls().n_unique(), revenue_c=pl.col("cents").sum())
    return v.select("order_items", "orders", revenue=money("revenue_c"), order_share=share("orders")).sort("order_items")


def q19_weekday(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-12-30"), d("2020-03-29")
    wd = pl.col("day").dt.weekday().cast(pl.Int64)
    v = c.buys_in(lo, hi).group_by(weekday=wd).agg(sales())
    visitors = c.ev(lo, hi).group_by(weekday=wd).agg(visitors=pl.col("uid").n_unique()).collect(engine="streaming")
    out = visitors.join(v, on="weekday", how="full", coalesce=True).with_columns(
        pl.col("revenue_c", "orders", "buyers", "visitors").fill_null(0))
    return out.select("weekday", revenue=money("revenue_c"), orders="orders", buyers="buyers", visitors="visitors").sort("weekday")


# --- New and returning -----------------------------------------------------------------------------------------------

def q20_new_and_returning(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    b = c.buys_in(lo, hi).with_columns(month=month_of(pl.col("day")))
    b = b.with_columns(stage_month=pl.when(pl.col("month") == pl.col("cohort_month")).then(pl.lit("new")).otherwise(pl.lit("returning")))
    v = b.group_by("month", "stage_month").agg(sales())
    out = fill(calendar_cross("month", "month", lo, hi, "stage_month", v), v, ["revenue_c", "buyers", "orders"])
    return out.select("month", "stage_month", revenue=money("revenue_c"), buyers="buyers", orders="orders").sort("month", "stage_month")


def q21_buyer_lifecycle(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-01"), AS_OF
    months = c.buys.select("uid", "first_purchase_day", month=month_of(pl.col("day"))).unique()
    before = months.select("uid", month=pl.col("month").dt.offset_by("1mo"), had_prev=pl.lit(True))
    m = months.filter(pl.col("month").is_between(lo, hi)).join(before, on=["uid", "month"], how="left")
    # SPEC-AMBIGUITY: "every combination" read with rule 3.1: each month x each label found anywhere (all three are found).
    m = m.with_columns(lifecycle_month=pl.when(pl.col("month") == month_of(pl.col("first_purchase_day"))).then(pl.lit("new"))
                       .when(pl.col("had_prev").fill_null(False)).then(pl.lit("returning")).otherwise(pl.lit("resurrecting")))
    v = m.group_by("month", "lifecycle_month").agg(buyers=pl.len())
    return fill(calendar_cross("month", "month", lo, hi, "lifecycle_month", v), v, ["buyers"]).sort("month", "lifecycle_month")


def q22_new_users(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-04"), d("2019-12-29")
    u = c.users
    new = u.group_by(week=week_of(pl.col("first_day"))).agg(new_users=pl.len())
    buyers = u.drop_nulls("first_purchase_day").group_by(week=week_of(pl.col("first_purchase_day"))).agg(new_buyers=pl.len())
    return fill(calendar_rows("week", "week", lo, hi), new.join(buyers, on="week", how="full", coalesce=True), ["new_users", "new_buyers"])


# --- Cohorts ---------------------------------------------------------------------------------------------------------

def _window(users: pl.DataFrame, buys: pl.DataFrame, n: int, keys: list[str]) -> pl.DataFrame:
    """Rule 3.4 per row: the users old enough for N days, those of them with a purchase on days 0..N-1, and that revenue."""
    old = users.filter(pl.col("first_day") <= last_old_enough(n))
    b = buys.filter(pl.col("first_day") <= last_old_enough(n), in_window("day", "first_day", n))
    per_user = b.group_by("uid").agg(rev_c=pl.col("cents").sum())
    u = old.join(per_user, on="uid", how="left")
    return u.group_by(keys).agg(old=pl.len(), buyers=pl.col("rev_c").is_not_null().sum(), rev_c=pl.col("rev_c").sum())


def _cohort_rows(c: Ctx) -> pl.DataFrame:
    """Rule 3.1, a cohort key with no period and no cohort: the cohort months that some user has."""
    return c.users.select("cohort_month").unique()


def q23_cohort_kpis(c: Ctx) -> pl.DataFrame:
    rows = _cohort_rows(c)
    size = c.users.group_by("cohort_month").agg(new_users=pl.len())
    w7, w30 = (fill(rows, _window(c.users, c.buys, n, ["cohort_month"]), ["old", "buyers", "rev_c"]) for n in (7, 30))
    out = rows.join(size, on="cohort_month").join(
        w7.select("cohort_month", conversion_d7=ratio("buyers", "old"), arpu_d7=ratio(money("rev_c"), "old")), on="cohort_month").join(
        w30.select("cohort_month", conversion_d30=ratio("buyers", "old"), arpu_d30=ratio(money("rev_c"), "old"),
                   arppu_d30=ratio(money("rev_c"), "buyers")), on="cohort_month")
    return out.select("cohort_month", "new_users", "conversion_d7", "conversion_d30", "arpu_d7", "arpu_d30", "arppu_d30").sort("cohort_month")


def q24_revenue_triangle(c: Ctx) -> pl.DataFrame:
    cohorts = sorted(_cohort_rows(c)["cohort_month"].to_list())
    rows = triangle_rows("cohort_month", "month", cohorts, "life_month", 30)
    size = c.users.group_by("cohort_month").agg(new_users=pl.len())
    v = c.buys.group_by("cohort_month", life_month=step_of("day", "first_day", 30)).agg(
        rev_c=pl.col("cents").sum(), buyers=pl.col("uid").n_unique())
    out = fill(rows, v, ["rev_c", "buyers"]).join(size, on="cohort_month").sort("cohort_month", "life_month")
    # SPEC-AMBIGUITY: cumulative_arpu as the cumulative revenue / new_users, equal to the sum of the steps' arpu (one denominator).
    out = out.with_columns(cum_c=pl.col("rev_c").cum_sum().over("cohort_month", order_by="life_month"))
    return out.select("cohort_month", "life_month", "new_users", arpu=ratio(money("rev_c"), "new_users"),
                      conversion=ratio("buyers", "new_users"), cumulative_arpu=ratio(money("cum_c"), "new_users"))


def q25_weekly_retention(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-04"), d("2019-12-01")
    cohort = c.users.filter(pl.col("first_day").is_between(lo, hi)).select("uid", "first_day", cohort_week=week_of(pl.col("first_day")))
    parts = [pl.scan_parquet(c.work / "events" / f"{m}.parquet").join(cohort.lazy(), on="uid")
             .with_columns(day=pl.col("t").dt.date()).select("uid", "cohort_week", life_week=step_of("day", "first_day", 7).cast(pl.Int64))
             .unique().collect(engine="streaming")
             for m in data.MONTHS]
    active = pl.concat(parts).unique().group_by("cohort_week", "life_week").agg(active_users=pl.len())
    size = cohort.group_by("cohort_week").agg(new_users=pl.len())
    rows = triangle_rows("cohort_week", "week", periods("week", lo, hi), "life_week", 7, cohort_hi=hi)
    out = fill(rows, active, ["active_users"]).join(size, on="cohort_week", how="left").with_columns(pl.col("new_users").fill_null(0))
    return out.select("cohort_week", "life_week", "new_users", "active_users", retention=ratio("active_users", "new_users")).sort(
        "cohort_week", "life_week")


def q26_first_category(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-01"), d("2019-12-31")
    in_cohort = pl.col("first_day").is_between(lo, hi)
    size = c.users.filter(in_cohort).group_by("first_category").agg(new_users=pl.len())
    w = _window(c.users.filter(in_cohort), c.buys.filter(in_cohort), 30, ["first_category"])
    out = size.join(w, on="first_category", how="left", nulls_equal=True)
    return out.select("first_category", "new_users", conversion_d30=ratio("buyers", "old"), arpu_d30=ratio(money("rev_c"), "old")).sort(
        "first_category")


def q27_repeat_after_first_purchase(c: Ctx) -> pl.DataFrame:
    b = c.buys.filter(pl.col("first_purchase_day") <= last_old_enough(30), in_window("day", "first_purchase_day", 30))
    per_user = b.group_by("uid", "first_purchase_day").agg(orders=pl.col("sess").drop_nulls().n_unique())
    v = per_user.group_by(cohort_month=month_of(pl.col("first_purchase_day"))).agg(
        new_buyers_d30=pl.len(), repeat_buyers_30d=(pl.col("orders") >= 2).sum())
    rows = c.users.drop_nulls("first_purchase_day").select(cohort_month=month_of(pl.col("first_purchase_day"))).unique()
    out = fill(rows, v, [])  # every cohort month (October to April) has an old enough day: none is left empty
    return out.with_columns(repeat_rate=ratio("repeat_buyers_30d", "new_buyers_d30")).sort("cohort_month")


def q28_time_to_first_purchase(c: Ctx) -> pl.DataFrame:
    u = c.users.with_columns(wait=(pl.col("first_purchase_day") - pl.col("first_day")).dt.total_days())
    return u.group_by("cohort_month").agg(
        new_users=pl.len(), eventual_buyers=pl.col("first_purchase_day").is_not_null().sum(),
        avg_days_to_first_purchase=pl.col("wait").mean(), median_days_to_first_purchase=pl.col("wait").median()).sort("cohort_month")


# --- Without the whales ----------------------------------------------------------------------------------------------

def _trimmed(per_user: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    """Rule 3.8 per row: per_user has keys + uid + score (cents, null for a user without a purchase in the row).
    Returns keys + users, rev_c, and the same without the whales (users_nw, rev_nw_c)."""
    w = whales(per_user.drop_nulls("score"), keys).with_columns(whale=pl.lit(True))
    x = per_user.join(w, on=[*keys, "uid"], how="left").with_columns(pl.col("whale").fill_null(False))
    return x.group_by(keys).agg(users=pl.len(), rev_c=pl.col("score").sum(), buyers=pl.col("score").is_not_null().sum(),
                                users_nw=(~pl.col("whale")).sum(), rev_nw_c=pl.col("score").filter(~pl.col("whale")).sum(),
                                buyers_nw=(pl.col("score").is_not_null() & ~pl.col("whale")).sum())


def q29_whales(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    per_user = c.buys_in(lo, hi).group_by(month=month_of(pl.col("day")), uid=pl.col("uid")).agg(score=pl.col("cents").sum())
    v = _trimmed(per_user, ["month"])
    out = fill(calendar_rows("month", "month", lo, hi), v, ["rev_c", "buyers", "rev_nw_c", "buyers_nw"])
    return out.select("month", arppu=ratio(money("rev_c"), "buyers"), arppu_no_whales=ratio(money("rev_nw_c"), "buyers_nw"),
                      whale_revenue_share=1 - ratio("rev_nw_c", "rev_c"))


def q30_cohort_arpu_trimmed(c: Ctx) -> pl.DataFrame:
    old = c.users.filter(pl.col("first_day") <= last_old_enough(30)).select("uid", "cohort_month")
    b = c.buys.filter(pl.col("first_day") <= last_old_enough(30), in_window("day", "first_day", 30))
    per_user = old.join(b.group_by("uid").agg(score=pl.col("cents").sum()), on="uid", how="left")
    v = _trimmed(per_user, ["cohort_month"])
    out = fill(_cohort_rows(c), v, ["users", "rev_c", "users_nw", "rev_nw_c"])
    return out.select("cohort_month", arpu_d30=ratio(money("rev_c"), "users"), arpu_d30_no_whales=ratio(money("rev_nw_c"), "users_nw")).sort(
        "cohort_month")


# --- Time comparisons ------------------------------------------------------------------------------------------------

def q31_month_over_month(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-01"), AS_OF
    m = fill(calendar_rows("month", "month", prev_month(lo), hi),
             c.buys_in(prev_month(lo), hi).group_by(month=month_of(pl.col("day"))).agg(sales()), ["revenue_c", "buyers"])
    prev = m.select(month=pl.col("month").dt.offset_by("1mo"), revenue_prev_month=money("revenue_c"), buyers_prev_month="buyers")
    out = calendar_rows("month", "month", lo, hi).join(m, on="month").join(prev, on="month", how="left")
    return out.with_columns(revenue=money("revenue_c")).select(
        "month", "revenue", "revenue_prev_month", revenue_change=change("revenue", "revenue_prev_month"), buyers="buyers",
        buyers_prev_month="buyers_prev_month").sort("month")


def q32_rolling_and_mtd(c: Ctx) -> pl.DataFrame:
    b = c.buys_in(d("2020-02-01"), d("2020-03-31"))

    def rev(a: dt.date, z: dt.date) -> int:
        return int(b.filter(pl.col("day").is_between(a, z))["cents"].sum())

    rows = []
    for x in days(d("2020-03-01"), d("2020-03-31")):
        w = last_n_days(x, 7)
        rows.append((x, rev(x, x), rev(*w), b.filter(pl.col("day").is_between(*w))["uid"].n_unique(),
                     rev(x.replace(day=1), x), rev(*same_days_prev_month(x))))
    out = pl.DataFrame(rows, schema={"day": pl.Date, "r": pl.Int64, "r7": pl.Int64, "buyers_7d": pl.Int64, "rm": pl.Int64, "rp": pl.Int64},
                       orient="row")
    return out.select("day", revenue=money("r"), revenue_7d=money("r7"), buyers_7d="buyers_7d", revenue_mtd=money("rm"),
                      revenue_mtd_prev_month=money("rp"))


def q33_period_vs_previous(c: Ctx) -> pl.DataFrame:
    now = c.buys_in(d("2020-03-01"), d("2020-03-20")).select(sales())
    prev = c.buys_in(d("2020-02-10"), d("2020-02-29")).select(sales())
    out = pl.concat([now.select(revenue=money("revenue_c"), orders="orders"),
                     prev.select(revenue_prev_period=money("revenue_c"), orders_prev_period="orders")], how="horizontal")
    return out.with_columns(revenue_change=change("revenue", "revenue_prev_period"))


# --- Prices ----------------------------------------------------------------------------------------------------------

def q34_catalog_prices(c: Ctx) -> pl.DataFrame:
    lo, hi = d("2019-11-01"), AS_OF
    # SPEC-AMBIGUITY: "every category found in any month" = the categories (empty included) with a product in force or a change
    # in some month of the period; a change counts in the month of its moment, under its product's one category (section 2);
    # avg_list_price is the plain mean over the products in force.
    v = prices.catalog(c.work, c.products, periods("month", lo, hi))
    out = fill(calendar_cross("month", "month", lo, hi, "category", v), v, ["priced_products", "price_changes", "price_cuts"])
    return out.select("month", "category", "priced_products", "avg_list_price", "price_changes", "price_cuts").sort("month", "category")


# --- Baskets and loyalty ---------------------------------------------------------------------------------------------

def q35_cross_category_buyers(c: Ctx) -> pl.DataFrame:
    per_user = c.buys_in(d("2020-01-01"), d("2020-03-31")).group_by("uid").agg(
        e=(pl.col("category") == "electronics").any(), a=(pl.col("category") == "appliances").any())
    out = per_user.select(buyers=pl.len(), electronics_buyers=pl.col("e").sum(), cross_buyers=(pl.col("e") & pl.col("a")).sum())
    return out.with_columns(cross_buyer_share=ratio("cross_buyers", "buyers"))


def q36_repeat_buyers(c: Ctx) -> pl.DataFrame:
    lo, hi = ALL_MONTHS
    per_user = c.buys_in(lo, hi).group_by(month=month_of(pl.col("day")), uid=pl.col("uid")).agg(orders=pl.col("sess").drop_nulls().n_unique())
    v = per_user.group_by("month").agg(buyers=pl.len(), repeat_buyers=(pl.col("orders") >= 2).sum())
    out = fill(calendar_rows("month", "month", lo, hi), v, ["buyers", "repeat_buyers"])
    return out.with_columns(repeat_buyer_share=ratio("repeat_buyers", "buyers"))


REQUESTS: list[Callable[[Ctx], pl.DataFrame]] = [
    q01_daily_traffic, q02_monthly_engagement, q03_active_users, q04_session_quality, q05_traffic_by_hour,
    q06_category_conversion, q07_visitor_conversion, q08_session_conversion, q09_user_funnel, q10_session_funnel,
    q11_product_funnel, q12_abandoned_carts, q13_monthly_kpis, q14_category_mix, q15_top_brands, q16_brands_in_category,
    q17_order_value, q18_order_size, q19_weekday, q20_new_and_returning, q21_buyer_lifecycle, q22_new_users,
    q23_cohort_kpis, q24_revenue_triangle, q25_weekly_retention, q26_first_category, q27_repeat_after_first_purchase,
    q28_time_to_first_purchase, q29_whales, q30_cohort_arpu_trimmed, q31_month_over_month, q32_rolling_and_mtd,
    q33_period_vs_previous, q34_catalog_prices, q35_cross_category_buyers, q36_repeat_buyers,
]


def write(df: pl.DataFrame, path: Path) -> None:
    """Section 4: dates as YYYY-MM-DD, empty as an empty field, numbers unrounded (shortest exact representation)."""
    df.write_csv(path, date_format="%Y-%m-%d", null_value="")


def run_all(work: Path, out: Path, only: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    c = Ctx(work)
    for fn in REQUESTS:
        if only and fn.__name__ not in only:
            continue
        t0 = time.time()
        df = fn(c)
        write(df, out / f"{fn.__name__}.csv")
        print(f"   {fn.__name__}: {df.height} rows, {time.time() - t0:.1f} s, peak {_peak_memory_gb():.2f} GB", flush=True)


def _peak_memory_gb() -> float:
    """The peak working set of this process (Windows), for the report."""
    if sys.platform != "win32":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2

    class _Counters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_size_t if n != "cb" and n != "PageFaultCount" else ctypes.c_uint32) for n in (
            "cb", "PageFaultCount", "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    c = _Counters()
    c.cb = ctypes.sizeof(c)
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi = ctypes.windll.psapi
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return float(c.PeakWorkingSetSize) / 1024**3


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data", type=Path)
    ap.add_argument("action", choices=["prepare", "run"])
    ap.add_argument("--sample", type=int, default=0, help="keep the users with user_id %% K == 0 (development)")
    ap.add_argument("--only", default="", help="comma separated request ids")
    a = ap.parse_args()
    store = a.data / "store"
    work = store / ("polars_dev_work" if a.sample else "polars_work")
    out = store / ("polars_dev" if a.sample else "polars")
    t0 = time.time()
    if a.action == "prepare":
        data.prepare(a.data / "parquet" / "events", work, a.sample)
    else:
        run_all(work, out, [x for x in a.only.split(",") if x])
    print(f"done in {time.time() - t0:.0f} s, peak memory {_peak_memory_gb():.2f} GB", flush=True)


if __name__ == "__main__":
    main()
