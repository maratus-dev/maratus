"""Spec sections 1 and 2: the events, and the per-product and per-user facts derived from them.

The seven raw monthly files are read once (`prepare`) into a compact copy with the same rows:

    t      event_time                          Datetime[us]
    et     event_type                          Enum(view, cart, purchase)
    pid    product_id                          Int64
    cents  price * 100                         Int64 (prices have at most two decimals: checked, so sums are exact)
    uid    user_id                             Int64
    sess   user_session, the UUID as a number  UInt128, null when empty (checked: every non-empty value is a
                                               lowercase canonical UUID, so the mapping is one to one)

plus the tables of section 2 (`products.parquet`, `users.parquet`) and the purchase events (`purchases.parquet`).
Every row of the raw files is kept: duplicates are events too (section 1).
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import polars as pl

MONTHS = ("2019-10", "2019-11", "2019-12", "2020-01", "2020-02", "2020-03", "2020-04")
EVENT_TYPES = pl.Enum(["view", "cart", "purchase"])
UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
ONE_DAY = dt.timedelta(days=1)


def _empty(col: str) -> pl.Expr:
    """An empty text: null or '' (the published CSV has both spellings in other copies of the data)."""
    return pl.col(col).is_null() | (pl.col(col) == "")


def _session_number(col: str) -> pl.Expr:
    """A session value -> the 128-bit number its UUID spells; null for an empty session (section 2, "Session")."""
    return pl.when(_empty(col)).then(None).otherwise(pl.col(col).str.replace_all("-", "").str.to_integer(base=16, dtype=pl.UInt128))


def _checks(raw: pl.LazyFrame) -> dict[str, int]:
    """Facts the compact copy relies on, and facts worth reporting; raises when an assumption does not hold."""
    r = raw.select(
        rows=pl.len(),
        null_time=pl.col("event_time").null_count(),
        null_product=pl.col("product_id").null_count(),
        null_user=pl.col("user_id").null_count(),
        null_price=pl.col("price").null_count(),
        bad_type=(~pl.col("event_type").is_in(["view", "cart", "purchase"])).sum(),
        negative_price=(pl.col("price") < 0).sum(),
        not_cents=(((pl.col("price") * 100).round() - pl.col("price") * 100).abs() > 1e-6).sum(),
        bad_session=(~_empty("user_session") & ~pl.col("user_session").str.contains(UUID)).sum(),
        empty_session=_empty("user_session").sum(),
        zero_price=(pl.col("price") == 0).sum(),
        zero_price_purchase=((pl.col("price") == 0) & (pl.col("event_type") == "purchase")).sum(),
        empty_category_code=_empty("category_code").sum(),
        empty_brand=_empty("brand").sum(),
    ).collect(engine="streaming").row(0, named=True)
    for k in ("null_time", "null_product", "null_user", "null_price", "bad_type", "negative_price", "not_cents", "bad_session"):
        if r[k]:
            raise SystemExit(f"data assumption broken: {k} = {r[k]}")
    return {k: int(v) for k, v in r.items()}


def _compact(raw: pl.LazyFrame) -> pl.LazyFrame:
    return raw.select(
        t=pl.col("event_time"),
        et=pl.col("event_type").cast(EVENT_TYPES),
        pid=pl.col("product_id"),
        cents=(pl.col("price") * 100).round().cast(pl.Int64),
        uid=pl.col("user_id"),
        sess=_session_number("user_session"),
    )


def latest_nonempty(lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
    """Section 2, a product's attributes: the value of the product's latest event whose value is not empty; of several at
    that latest moment, the greatest text. Input columns pid, t, <col>; output pid, t, <col>. Applying it to the union of
    its outputs over the months gives the same answer as over all the events (a max of maxima)."""
    x = lf.select("pid", "t", col).filter(~_empty(col))
    last = x.group_by("pid").agg(pl.col("t").max())
    return x.join(last, on=["pid", "t"]).group_by("pid").agg(pl.col("t").first(), pl.col(col).max())


def _user_firsts(ev: pl.LazyFrame) -> pl.LazyFrame:
    """Section 2: per user the earliest event time t0, the smallest product at t0, the earliest purchase time tp.
    Input pid, uid, t, et; applying it to the union of its outputs (pid0 as pid, t0 as t) merges the months exactly."""
    first = ev.group_by("uid").agg(t0=pl.col("t").min())
    pid0 = ev.join(first, on="uid").filter(pl.col("t") == pl.col("t0")).group_by("uid").agg(pl.col("t0").first(), pid0=pl.col("pid").min())
    tp = ev.filter(pl.col("et") == "purchase").group_by("uid").agg(tp=pl.col("t").min())
    return pid0.join(tp, on="uid", how="left")


def prepare(raw_dir: Path, work: Path, sample: int = 0) -> None:
    """Build the compact events and the tables of section 2. With sample = k, keep only the users with user_id % k == 0
    (whole users, so cohorts and funnels stay meaningful) for quick development runs."""
    (work / "events").mkdir(parents=True, exist_ok=True)
    facts, cc_parts, brand_parts = [], [], []
    for m in MONTHS:
        raw = pl.scan_parquet(raw_dir / f"{m}.parquet")
        if sample:
            raw = raw.filter(pl.col("user_id") % sample == 0)
        dst = work / "events" / f"{m}.parquet"
        facts.append({"month": m, **_checks(raw)})
        _compact(raw).sink_parquet(dst)
        attrs = raw.select(pid=pl.col("product_id"), t=pl.col("event_time"), category_code=pl.col("category_code"), brand=pl.col("brand"))
        cc_parts.append(latest_nonempty(attrs, "category_code").collect(engine="streaming"))
        brand_parts.append(latest_nonempty(attrs, "brand").collect(engine="streaming"))
        print(f"   prepared {m}: {facts[-1]}", flush=True)
    pl.DataFrame(facts).write_csv(work / "facts.csv")
    _products(work, pl.concat(cc_parts), pl.concat(brand_parts))
    _users(work)
    scan_all(work).filter(pl.col("et") == "purchase").select("t", "pid", "cents", "uid", "sess").sink_parquet(work / "purchases.parquet")


def _products(work: Path, cc: pl.DataFrame, brand: pl.DataFrame) -> None:
    pids = scan_all(work).select("pid").unique()
    cc_final = latest_nonempty(cc.lazy(), "category_code").select("pid", "category_code")
    brand_final = latest_nonempty(brand.lazy(), "brand").select("pid", "brand")
    out = (pids.join(cc_final, on="pid", how="left").join(brand_final, on="pid", how="left")
           .with_columns(category=pl.col("category_code").str.split(".").list.first()))
    out.collect(engine="streaming").sort("pid").write_parquet(work / "products.parquet")


def _users(work: Path) -> None:
    parts = [_user_firsts(pl.scan_parquet(work / "events" / f"{m}.parquet")).collect(engine="streaming") for m in MONTHS]
    merged = pl.concat(parts).lazy()
    tp = merged.group_by("uid").agg(pl.col("tp").min())
    firsts = _user_firsts(merged.select("uid", t="t0", pid="pid0", et=pl.lit("view", dtype=EVENT_TYPES))).drop("tp")
    products = pl.scan_parquet(work / "products.parquet").select(pid0="pid", first_category="category")
    users = (firsts.join(tp, on="uid").join(products, on="pid0", how="left")
             .select("uid", first_day=pl.col("t0").dt.date(), first_pid="pid0", first_category="first_category",
                     first_purchase_day=pl.col("tp").dt.date()))
    users.collect().sort("uid").write_parquet(work / "users.parquet")


# --- reading the prepared data ---------------------------------------------------------------------------------------

def scan_all(work: Path) -> pl.LazyFrame:
    return pl.scan_parquet([work / "events" / f"{m}.parquet" for m in MONTHS])


def events(work: Path, lo: dt.date, hi: dt.date) -> pl.LazyFrame:
    """The events whose day is in lo..hi (both included), with their `day` (section 1: the date part of event_time)."""
    start, end = dt.datetime.combine(lo, dt.time()), dt.datetime.combine(hi + ONE_DAY, dt.time())
    return scan_all(work).filter((pl.col("t") >= start) & (pl.col("t") < end)).with_columns(day=pl.col("t").dt.date())


def month_events(work: Path, month_start: dt.date) -> pl.LazyFrame:
    """The events of one calendar month (one file: the raw files are split by month)."""
    return events(work, month_start, month_end(month_start))


def purchases(work: Path) -> pl.DataFrame:
    return pl.read_parquet(work / "purchases.parquet").with_columns(day=pl.col("t").dt.date())


def products(work: Path) -> pl.DataFrame:
    return pl.read_parquet(work / "products.parquet")


def users(work: Path) -> pl.DataFrame:
    return pl.read_parquet(work / "users.parquet")


def month_end(month_start: dt.date) -> dt.date:
    nxt = dt.date(month_start.year + month_start.month // 12, month_start.month % 12 + 1, 1)
    return nxt - ONE_DAY
