"""Spec section 1 (calendar) and section 3 (the rules every request follows): one helper per rule."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import data
import polars as pl

AS_OF = dt.date(2020, 4, 30)          # section 1: the last complete day of the data
END_OF_AS_OF = dt.datetime(2020, 5, 1)  # the first moment after as_of
ONE_DAY = dt.timedelta(days=1)
Unit = Literal["day", "week", "month"]


def d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


# --- section 1: days, weeks, months ----------------------------------------------------------------------------------

def week_of(e: pl.Expr) -> pl.Expr:
    """The Monday of a day's week (Polars: weekday 1 = Monday ... 7 = Sunday)."""
    return e - pl.duration(days=e.dt.weekday() - 1)


def month_of(e: pl.Expr) -> pl.Expr:
    return e.dt.month_start()


def period_of(unit: Unit, e: pl.Expr) -> pl.Expr:
    match unit:
        case "day":
            return e
        case "week":
            return week_of(e)
        case "month":
            return month_of(e)


def py_week(x: dt.date) -> dt.date:
    return x - dt.timedelta(days=x.weekday())


def py_month(x: dt.date) -> dt.date:
    return x.replace(day=1)


def next_month(m: dt.date) -> dt.date:
    return data.month_end(m) + ONE_DAY


def prev_month(m: dt.date) -> dt.date:
    return py_month(m - ONE_DAY)


def days(lo: dt.date, hi: dt.date) -> list[dt.date]:
    return [lo + dt.timedelta(days=i) for i in range((hi - lo).days + 1)]


def periods(unit: Unit, lo: dt.date, hi: dt.date) -> list[dt.date]:
    """Every period of the unit that a day of lo..hi falls in."""
    conv = {"day": lambda x: x, "week": py_week, "month": py_month}[unit]
    return sorted({conv(x) for x in days(lo, hi)})


def period_last_day(unit: Unit, p: dt.date) -> dt.date:
    match unit:
        case "day":
            return p
        case "week":
            return p + dt.timedelta(days=6)
        case "month":
            return data.month_end(p)


# --- 3.1 the rows of an answer ---------------------------------------------------------------------------------------

def calendar_rows(key: str, unit: Unit, lo: dt.date, hi: dt.date) -> pl.DataFrame:
    """Rule 3.1: one row for every period of the unit that a day of lo..hi falls in."""
    return pl.DataFrame({key: periods(unit, lo, hi)}, schema={key: pl.Date})


def fill(rows: pl.DataFrame, values: pl.DataFrame, counts: Sequence[str]) -> pl.DataFrame:
    """Rule 3.1 with rule 3.2: the answer has exactly `rows`; a row without values has 0 for a count or a sum and empty
    for anything else."""
    keys = rows.columns
    out = rows.join(values, on=keys, how="left", nulls_equal=True)
    return out.with_columns(pl.col(c).fill_null(0) for c in counts)


def calendar_cross(key: str, unit: Unit, lo: dt.date, hi: dt.date, other: str, values: pl.DataFrame) -> pl.DataFrame:
    """Rule 3.1, a calendar key with another key: every period with every value of the other key found anywhere."""
    return calendar_rows(key, unit, lo, hi).join(values.select(other).unique(), how="cross")


# --- 3.2 empty and 0 -------------------------------------------------------------------------------------------------

def ratio(a: pl.Expr | str, b: pl.Expr | str) -> pl.Expr:
    """Rule 3.2: empty when the denominator is 0 or empty, or the numerator is empty."""
    a = pl.col(a) if isinstance(a, str) else a
    b = pl.col(b) if isinstance(b, str) else b
    return pl.when(b != 0).then(a.cast(pl.Float64) / b.cast(pl.Float64)).otherwise(None)


def money(cents: pl.Expr | str) -> pl.Expr:
    """A sum of prices kept exact in whole cents -> the price units of the data, the double nearest to the exact decimal.
    (Polars divides by a scalar as a multiplication by its reciprocal, one bit off at times: numpy divides.)"""
    c = pl.col(cents) if isinstance(cents, str) else cents
    return c.map_batches(lambda s: pl.Series(s.name, s.cast(pl.Float64).to_numpy() / 100.0, nan_to_null=True), return_dtype=pl.Float64)


# --- 3.4 life windows ------------------------------------------------------------------------------------------------

def last_old_enough(n: int) -> dt.date:
    """Rule 3.4: the last first day whose users have lived all N days by as_of."""
    return AS_OF - dt.timedelta(days=n - 1)


def day_of_life(day: str, first_day: str) -> pl.Expr:
    """Section 2: the event's day - the first day (the first day is day 0)."""
    return (pl.col(day) - pl.col(first_day)).dt.total_days()


def in_window(day: str, first_day: str, n: int) -> pl.Expr:
    """Rule 3.4: an event on days of life 0..N-1 (an event before the first day, possible only when counted from the first
    purchase day, has no day of life)."""
    dol = day_of_life(day, first_day)
    return (dol >= 0) & (dol < n)


# --- 3.5 steps of life -----------------------------------------------------------------------------------------------

def step_of(day: str, first_day: str, size: int) -> pl.Expr:
    """Rule 3.5: step k holds the days of life size*k .. size*k + size - 1."""
    return day_of_life(day, first_day) // size


def lived_steps(cohort_last_day: dt.date, size: int) -> int:
    """Rule 3.5: how many steps are lived: those with last day + size*k + size - 1 <= as_of."""
    return max(0, ((AS_OF - cohort_last_day).days + 1) // size)


def triangle_rows(cohort_key: str, unit: Unit, cohorts: Sequence[dt.date], step_key: str, size: int,
                  cohort_hi: dt.date | None = None) -> pl.DataFrame:
    """Rule 3.5: per cohort period every step from 0 to its last lived step; none for a cohort with no lived step."""
    rows: list[tuple[dt.date, int]] = []
    for c in cohorts:
        last = period_last_day(unit, c)
        if cohort_hi is not None:
            last = min(last, cohort_hi)
        rows += [(c, k) for k in range(lived_steps(last, size))]
    return pl.DataFrame(rows, schema={cohort_key: pl.Date, step_key: pl.Int64}, orient="row")


# --- 3.6 and 3.7 windows and previous periods ------------------------------------------------------------------------

def last_n_days(day: dt.date, n: int) -> tuple[dt.date, dt.date]:
    """Rule 3.6: the days d-(n-1) .. d."""
    return day - dt.timedelta(days=n - 1), day


def same_days_prev_month(day: dt.date) -> tuple[dt.date, dt.date]:
    """Rule 3.7: from the first day of the month before to d's day number there, or that month's last day."""
    pm = prev_month(py_month(day))
    return pm, pm.replace(day=min(day.day, data.month_end(pm).day))


def change(this: str, prev: str) -> pl.Expr:
    """Rule 3.7: (this - previous) / previous, empty when previous is 0 or empty."""
    return ratio(pl.col(this) - pl.col(prev), prev)


# --- 3.8 whales ------------------------------------------------------------------------------------------------------

def whales(scores: pl.DataFrame, keys: Sequence[str]) -> pl.DataFrame:
    """Rule 3.8. `scores`: keys + uid + score, one row per user with a purchase counted in the row, the score in whole
    cents (exact, so "rounded to 6 decimals" changes nothing). Returns keys + uid of the whales of each row.

    The threshold is s[k] + (s[k+1] - s[k]) * r / 100 with 99 * (n - 1) = 100 * k + r (the 0.99 quantile at position
    0.99 * (n - 1), linear between neighbours); a whale has score > threshold, compared in integers so that no rounding
    of the position or of the threshold decides a tie."""
    out = []
    for _, g in scores.group_by(list(keys)):
        s = g["score"].sort().to_list()
        k, r = divmod(99 * (len(s) - 1), 100)
        lo = s[k]
        hi = s[k + 1] if r else lo
        out.append(g.filter(pl.col("score") * 100 > 100 * lo + (hi - lo) * r).select(*keys, "uid"))
    return pl.concat(out) if out else scores.select(*keys, "uid").clear()


# --- 3.9 shares ------------------------------------------------------------------------------------------------------

def share(col: str, keep: Sequence[str] = ()) -> pl.Expr:
    """Rule 3.9: the row's value over the same measure added up over the named key (the keys in `keep` kept)."""
    total = pl.col(col).sum().over(list(keep)) if keep else pl.col(col).sum()
    return ratio(col, total)


# --- 3.10 a session's own totals over the whole data -----------------------------------------------------------------

def session_totals(work: Path, sessions: pl.DataFrame) -> pl.DataFrame:
    """Rule 3.10: for the given sessions (column sess), their events, carts and purchases over the whole data."""
    parts = []
    for m in data.MONTHS:
        ev = pl.scan_parquet(work / "events" / f"{m}.parquet").join(sessions.lazy(), on="sess", how="semi")
        parts.append(ev.group_by("sess").agg(
            events=pl.len(), carts=(pl.col("et") == "cart").sum(), purchases=(pl.col("et") == "purchase").sum(),
        ).collect(engine="streaming"))
    return pl.concat(parts).group_by("sess").agg(pl.col("events", "carts", "purchases").sum())


# --- 3.11 a funnel ---------------------------------------------------------------------------------------------------

def funnel(starts: pl.DataFrame, carts: pl.DataFrame, buys: pl.DataFrame, key: Sequence[str], hold: Sequence[str] = (),
           tie: str | None = None) -> pl.DataFrame:
    """Rule 3.11. starts: key + hold + t1 (+ tie); carts and buys: key + hold + t. Returns the best start of every key
    with t1, t2, t3, `step` (0 view, 1 cart, 2 purchase) and the tie column.

    The carts and purchases given need cover only t1 .. t1 + 24 h of every start: an event later than that reaches no
    step, so reading the whole data would give the same steps."""
    by = [*key, *hold]
    s = starts.filter(pl.col("t1") + pl.duration(hours=24) < END_OF_AS_OF).sort("t1")
    c = carts.select(*by, t2="t").sort("t2")
    b = buys.select(*by, t3="t").sort("t3")
    x = s.join_asof(c, left_on="t1", right_on="t2", by=by, strategy="forward", check_sortedness=False)
    with_cart = x.filter(pl.col("t2").is_not_null()).sort("t2").join_asof(
        b, left_on="t2", right_on="t3", by=by, strategy="forward", check_sortedness=False)
    x = pl.concat([with_cart, x.filter(pl.col("t2").is_null()).with_columns(t3=pl.lit(None, dtype=pl.Datetime("us")))])
    limit = pl.col("t1") + pl.duration(hours=24)
    x = x.with_columns(step=pl.when(pl.col("t3").is_not_null() & (pl.col("t3") <= limit)).then(2)
                       .when(pl.col("t2").is_not_null() & (pl.col("t2") <= limit)).then(1).otherwise(0))
    order = [*key, "step", "t1", *([tie] if tie else [])]
    desc = [False] * len(key) + [True, False] + ([False] if tie else [])
    best = x.sort(order, descending=desc, nulls_last=True).unique(subset=list(key), keep="first", maintain_order=True)
    return best.with_columns(t2=pl.when(pl.col("step") >= 1).then("t2"), t3=pl.when(pl.col("step") == 2).then("t3"))


def funnel_counts(best: pl.DataFrame, row_keys: Sequence[str], names: tuple[str, str, str]) -> pl.DataFrame:
    """Rule 3.11, item 4: viewed / carted / bought per row of the best starts."""
    return best.group_by(list(row_keys)).agg(
        pl.len().alias(names[0]), (pl.col("step") >= 1).sum().alias(names[1]), (pl.col("step") == 2).sum().alias(names[2]))
