"""The days a rollup was built as of, as the engine reads them: a partitioned rollup has one per month
(docs/design/rollups.md, "Partitions")."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from typing import Any

from . import sqltree as t
from .builder.rollups import partition_key
from .dialect import DuckDB
from .model import Rollup


def month_bounds(month: str) -> tuple[dt.date, dt.date]:
    """The first and the last day of a month written `2026-03`."""
    try:
        first = dt.datetime.strptime(month, "%Y-%m").date()
    except ValueError as e:
        raise ValueError(f"month: expected a month (2026-03), got {month!r}") from e
    return first, (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


def partition_days(d: DuckDB, r: Rollup, table: str, rows: Callable[[str], Sequence[Sequence[Any]]]) -> dict[str, dt.date | None]:
    """The days of a partitioned rollup's table, keyed as the engine takes them (`name`: the oldest day, what the months
    without a partition are held as of; `name@YYYY-MM`: a month built later), from its column `__as_of`: one query, the
    newest and the oldest day per month."""
    month = d.trunc_t("month", t.col(r.grain, "r"))
    sql = t.select([t.alias(month, "m", quoted=False), t.alias(t.func("max", t.col("__as_of", "r")), "hi", quoted=False),
                    t.alias(t.func("min", t.col("__as_of", "r")), "lo", quoted=False)], t.relation(f"{table} AS r"),
                   group_by=[month.copy()])
    found = [(day_of(m), day_of(hi), day_of(lo)) for m, hi, lo in rows(d.finish(sql))]
    oldest = min((lo for _, _, lo in found if lo is not None), default=None)
    out: dict[str, dt.date | None] = {r.name: oldest}
    if oldest is not None:
        out.update({partition_key(r.name, m): hi for m, hi, _ in found if m is not None and hi is not None and hi > oldest})
    return out


def day_of(x: Any) -> dt.date | None:
    """A date as a driver gives it: a date, a moment (Oracle), text (SQL Server through some drivers)."""
    if x is None:
        return None
    if isinstance(x, dt.datetime):
        return x.date()
    return x if isinstance(x, dt.date) else dt.date.fromisoformat(str(x)[:10])
