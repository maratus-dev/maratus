"""The contracts of a fact's loads: its freshness (dbt's `freshness`: the latest row against `warn_after` and
`error_after`) and its volume against thresholds learnt from the reports the caller keeps (Monte Carlo's volume
monitors, Elementary's `volume_anomalies`): the rows of each new day against the same weekday of the weeks before."""
from __future__ import annotations

import datetime as dt
import statistics
import time
import zoneinfo
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from ..allowed import _lit
from ..model import Fact
from .report import Contract, Planned, Status
from .source import ROWS, Run, loaded, utc

WEEKS = 8                   # the history a day is judged against: the weeks before it
LEAST_WEEKS = 4             # ... at least so many values of its weekday, else it is not judged
THRESHOLD = 3.5             # the modified z-score (Iglewicz and Hoaglin) past which a day's rows are unusual
SIGMA = 1.4826              # a median absolute deviation times this estimates a normal spread


def freshness_checks(run: Run) -> list[Planned]:
    return [Planned((f"rows of {f.name} are fresh",), "freshness", partial(_freshness, run, f))
            for f in run.src.model.facts.values() if f.freshness is not None and not f.of]


def _freshness(run: Run, f: Fact) -> list[Contract]:
    src, start = run.src, time.perf_counter()
    assert f.freshness is not None
    name = f"rows of {f.name} are fresh"
    if f.loaded_at:
        latest = utc(src.sql(f"SELECT max({loaded(f)}) FROM {src.rel(f.table)} AS {ROWS}")[0][0])
        what = f"the latest {f.loaded_at}"
    else:                   # the end of the last day with rows (up to today): a day is loaded by its end, in the model's zone
        day = src.sql(f"SELECT max(x.d) FROM (SELECT CAST({f.start(ROWS)} AS DATE) AS d FROM {src.rel(f.table)} AS {ROWS}) AS x "
                      f"WHERE x.d <= {_lit(run.today)}")[0][0]
        zone = zoneinfo.ZoneInfo(src.model.timezone or "UTC")
        latest = None if day is None else dt.datetime.combine(_day(day) + dt.timedelta(days=1), dt.time(), zone).astimezone(dt.UTC)
        what = f"the end of the last day with rows ({_day(day)})" if day is not None else "the last day with rows"
    limits = {k: v for k, v in (("warn after", f.freshness.warn_after), ("error after", f.freshness.error_after)) if v is not None}
    numbers: dict[str, Any] = {"latest": latest.isoformat() if latest else None, **{k: _hours(v) for k, v in limits.items()}}
    if latest is None:
        said = f"no row of {f.name} has a time it was loaded ({f.loaded_at})" if f.loaded_at else f"{f.name} has no rows up to today"
        return [Contract(name, "freshness", "fail", time.perf_counter() - start, numbers, diagnosis=(said,))]
    age = run.now - latest
    numbers["age hours"] = _hours(age)
    status: Status = ("fail" if f.freshness.error_after is not None and age > f.freshness.error_after
                      else "warn" if f.freshness.warn_after is not None and age > f.freshness.warn_after else "pass")
    if status == "pass":
        return [Contract(name, "freshness", "pass", time.perf_counter() - start, numbers)]
    limit = f.freshness.error_after if status == "fail" else f.freshness.warn_after
    assert limit is not None
    said = (f"{f.name}: {what} was {_ago(age)} ago ({latest:%Y-%m-%d %H:%M} UTC), past {'error_after' if status == 'fail' else 'warn_after'} "
            f"({_ago(limit)}): the load is late or stopped")
    return [Contract(name, "freshness", status, time.perf_counter() - start, numbers, diagnosis=(said,))]


@dataclass(frozen=True, slots=True)
class Band:
    """What a day's rows are judged against: the level (the median of its weekday in the weeks before), the spread
    (from every day of those weeks), the score of the day's rows and the band level +- THRESHOLD spreads."""
    level: float
    spread: float
    score: float
    low: float
    high: float
    weeks: int

    @property
    def unusual(self) -> bool:
        return abs(self.score) > THRESHOLD


def band(history: Mapping[dt.date, int], day: dt.date, rows: int) -> Band | str:
    """The band of `day` learnt from the rows per day before it (8 weeks; a day not in `history` is unknown), or why
    there is none. The level is a seasonal naive forecast (the median of the same weekday); the spread, 1.4826 times
    the median absolute deviation of every history day's distance from the median of its weekday's other days."""
    days = [day - dt.timedelta(days=k) for k in range(1, 7 * WEEKS + 1)]
    known = {d: history[d] for d in days if d in history}
    same = [known[d] for d in days if d in known and (day - d).days % 7 == 0]
    if len(same) < LEAST_WEEKS:
        return f"{len(same)} {'week' if len(same) == 1 else 'weeks'} of history before {day} (at least {LEAST_WEEKS})"
    residuals = []
    for d, v in known.items():
        others = [known[e] for e in known if e != d and (d - e).days % 7 == 0]
        if len(others) >= 2:
            residuals.append(v - statistics.median(others))
    if len(residuals) < 2 * LEAST_WEEKS:
        return f"too few days of history before {day}"
    centre = statistics.median(residuals)
    spread = SIGMA * statistics.median(abs(r - centre) for r in residuals)
    if spread == 0:
        return f"the history before {day} does not vary"
    level = statistics.median(same)
    return Band(level, spread, (rows - level) / spread, level - THRESHOLD * spread, level + THRESHOLD * spread, len(same))


def history(reports: Sequence[Mapping[str, Any]], fact: str) -> dict[dt.date, int]:
    """The rows per day of the fact the reports hold, the older first (a later report's number of a day wins); a day of a
    report's days checked with no entry had no rows."""
    out: dict[dt.date, int] = {}
    for r in reports:
        rep = (r.get("reported") or {}).get(fact)
        if not isinstance(rep, Mapping) or not isinstance(rep.get("days"), Mapping):
            continue
        days = {dt.date.fromisoformat(d): int((v or {}).get("rows") or 0) for d, v in rep["days"].items()}
        if not days:
            continue
        first = dt.date.fromisoformat(rep["first"]) if rep.get("first") else min(days)
        last = dt.date.fromisoformat(str(rep.get("last") or max(days)))
        d = first
        while d <= last:
            out[d] = days.get(d, 0)
            d += dt.timedelta(days=1)
    return out


def volume_checks(run: Run, reports: Sequence[Mapping[str, Any]], saved: dict[str, Any]) -> list[Planned]:
    return [Planned((f"volume of {f.name} as learnt",), "volume", partial(_volume, run, f, reports, saved))
            for f in run.src.model.facts.values() if not f.of and not f.interval and f.date]     # a fact without a date: no day


def _volume(run: Run, f: Fact, reports: Sequence[Mapping[str, Any]], saved: dict[str, Any]) -> list[Contract]:
    src, start = run.src, time.perf_counter()
    name = f"volume of {f.name} as learnt"
    if f.name in saved:     # the reported days of this run counted them
        now = {dt.date.fromisoformat(d): int(v["rows"]) for d, v in saved[f.name]["days"].items()}
    else:
        rows = src.sql(f"SELECT x.d, count(*) FROM (SELECT CAST({f.start(ROWS)} AS DATE) AS d FROM {src.rel(f.table)} AS {ROWS} "
                       f"WHERE {run.bound.where(f)}) AS x GROUP BY x.d")
        now = {_day(d): int(n) for d, n in rows if d is not None}
        saved[f.name] = {"first": run.bound.first.isoformat() if run.bound.first else None, "last": run.bound.last.isoformat(),
                         "as_of": run.bound.as_of.isoformat(), "fingerprints": {}, "days": {d.isoformat(): {"rows": n} for d, n in sorted(now.items())}}
    if not reports:
        return [Contract(name, "volume", "skipped", time.perf_counter() - start, notes=("no previous report: no history to learn from",))]
    past = history(reports, f.name)
    newest = max((dt.date.fromisoformat(str(r["as_of"])) for r in reports if r.get("as_of")), default=None)
    if newest is None:
        return [Contract(name, "volume", "skipped", time.perf_counter() - start, notes=("the previous reports have no as_of",))]
    first = max(newest + dt.timedelta(days=1), run.bound.first) if run.bound.first else newest + dt.timedelta(days=1)
    judged: list[tuple[dt.date, int, Band]] = []
    unjudged: list[str] = []
    day = first
    while day <= run.bound.last:
        got = band(past, day, now.get(day, 0))
        if isinstance(got, Band):
            judged.append((day, now.get(day, 0), got))
        else:
            unjudged.append(got)
        day += dt.timedelta(days=1)
    unusual = [(d, n, b) for d, n, b in judged if b.unusual]
    numbers: dict[str, Any] = {"history days": len(past), "days judged": len(judged), "unusual": len(unusual)}
    notes = tuple(dict.fromkeys(f"not judged: {u}" for u in unjudged))
    if not judged:
        return [Contract(name, "volume", "skipped", time.perf_counter() - start, numbers, notes=notes or ("no new day since the last report",))]
    shown = tuple({"day": d, "rows": n, "expected": round(b.level, 1), "low": round(b.low, 1), "high": round(b.high, 1), "score": round(b.score, 2)}
                  for d, n, b in unusual[:run.shown])
    if not unusual:
        return [Contract(name, "volume", "pass", time.perf_counter() - start, numbers, notes=notes)]
    said = tuple(f"{d}: {n:,} {'row' if n == 1 else 'rows'} of {f.name}, where the {b.weeks} {d:%A}s before had about {b.level:,.0f} "
                 f"(usual: {max(b.low, 0):,.0f} to {b.high:,.0f}): " + ("no rows at all: a load that did not run?" if n == 0 else
                                                                        "fewer rows than usual" if n < b.level else "more rows than usual")
                 for d, n, b in unusual)
    return [Contract(name, "volume", "warn", time.perf_counter() - start, numbers, (), shown, said, notes=notes)]


def _day(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    assert isinstance(v, dt.date)
    return v


def _hours(v: dt.timedelta) -> float:
    return round(v.total_seconds() / 3600, 2)


def _ago(v: dt.timedelta) -> str:
    hours = v.total_seconds() / 3600
    return f"{hours / 24:.1f} days" if hours >= 48 else f"{hours:.1f} hours" if hours >= 2 else f"{v.total_seconds() / 60:.0f} minutes"
