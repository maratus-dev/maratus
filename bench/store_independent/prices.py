"""Spec section 2, "a product's price over time", and request q34.

The price of a product at a moment is the highest price above 0 among its events at that exact moment. Only the moments
at which that price differs from the product's previous moment with a price matter (the price in force between them is
the same), so each month is reduced to those moments ("runs") and the months are joined in order, which gives exactly
the runs of the whole data.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

import data
import polars as pl

BUCKETS = 4  # products are read in four groups (product_id % 4) to keep the group-by of (product, moment) small


def _compress(x: pl.DataFrame) -> pl.DataFrame:
    """Rows sorted by pid, t -> the rows whose price differs from the product's previous row, plus each product's first."""
    prev_pid, prev = pl.col("pid").shift(1), pl.col("cents").shift(1)
    return x.filter(prev_pid.is_null() | (pl.col("pid") != prev_pid) | (pl.col("cents") != prev))


def _month_runs(work: Path, month: str) -> pl.DataFrame:
    parts = []
    for b in range(BUCKETS):
        lf = pl.scan_parquet(work / "events" / f"{month}.parquet").filter(pl.col("cents") > 0, pl.col("pid") % BUCKETS == b)
        moments = lf.group_by("pid", "t").agg(pl.col("cents").max()).collect(engine="streaming").sort("pid", "t")
        parts.append(_compress(moments))
    return pl.concat(parts)


def runs(work: Path) -> pl.DataFrame:
    """Every price change of every product, and its first price: pid, t, cents, change (bool), cut (bool)."""
    allm = pl.concat([_month_runs(work, m) for m in data.MONTHS]).sort("pid", "t", maintain_order=True)
    r = _compress(allm)
    same = pl.col("pid") == pl.col("pid").shift(1)
    return r.with_columns(change=same.fill_null(False),
                          cut=(same & (pl.col("cents") < pl.col("cents").shift(1))).fill_null(False))


def catalog(work: Path, products: pl.DataFrame, months: Sequence[dt.date]) -> pl.DataFrame:
    """q34 per (month, category): priced_products and avg_list_price at the end of the month's last day, price_changes
    and price_cuts at a moment in the month."""
    r = runs(work).join(products.select("pid", "category"), on="pid", how="left")
    out = []
    for m in months:
        start = dt.datetime.combine(m, dt.time())
        end = dt.datetime.combine(data.month_end(m) + dt.timedelta(days=1), dt.time())  # just before midnight after the last day
        in_force = r.filter(pl.col("t") < end).group_by("pid", "category").agg(pl.col("cents").sort_by("t").last())
        a = in_force.group_by("category").agg(priced_products=pl.len(), avg_list_price=pl.col("cents").mean() / 100)
        b = r.filter(pl.col("change"), pl.col("t") >= start, pl.col("t") < end).group_by("category").agg(
            price_changes=pl.len(), price_cuts=pl.col("cut").sum())
        out.append(a.join(b, on="category", how="full", coalesce=True, nulls_equal=True).with_columns(month=pl.lit(m)))
    return pl.concat(out).with_columns(pl.col("priced_products", "price_changes", "price_cuts").cast(pl.Int64))
