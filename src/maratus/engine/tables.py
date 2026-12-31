"""Tables made from requests: point-in-time features, series for forecasting, the model's saved requests written out."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, Unpack, cast

from ..compiler import QueryError
from ..features import (
    Features,
    Series,
    Spine,
    SpineTable,
    compile_features,
    compile_series,
    feature_dates,
    lake_snapshots,
    series_rows,
    spine_notes,
    spine_pairs,
    spine_size,
)
from ..features import _day as _spine_day
from ..features import spine_given as _spine_given
from ..features_saved import saved_dates
from ..idle_shifts import idle_notes
from ..kept import CONVERTED, read_once
from ..model import Saved
from ..notes import as_dict
from ..orphans import counted_joins, uncounted
from ..reconcile import chosen
from ..recorded import recording
from ..repeated import assumed
from ..result import Result
from .answers import Answers
from .asked import Asked, RequestKeys, short
from .dated import as_loaded, as_of_data


class Tables(Answers):
    """Feature tables, series and saved requests."""

    @as_loaded
    def compile_features(self, request: dict[str, Any], dates: Sequence[Any] | None = None, snapshots: dict[Any, int] | None = None,
                         spine: Spine | None = None, con: Any = None) -> Features:
        """The one statement of a feature table (features.py): the request as of each date, every fact read up to it; with
        a spine, each entity as of the day before its own date (a SpineTable's dates given in `dates`). The rollups built
        are read as by `compile`, their days cut by each date (`rollups` of the result says which)."""
        return compile_features(self.model, request, dates, self.tables, self.dialect, snapshots, spine, self.built(con))

    @as_loaded
    def features(self, request: dict[str, Any], dates: Sequence[Any] | None = None, snapshots: dict[Any, int] | None = None, con: Any = None,
                 spine: Spine | None = None, lake: str | None = None) -> Result:
        """Point-in-time features for machine learning: the request answered as of each date of `dates`, every fact read
        up to that date (no row after it reaches any measure), one row per key of `by` (the entity's key when the
        request gives none) and date, the date in the first column `as_of`; one statement, the answers of the dates
        stacked. `snapshots`: date -> the DuckLake snapshot its answer reads (lake_snapshots()), so that the tables are
        read as they were too. `result.to_parquet(path)` writes the table for a boosting model, the notes inside.

        `spine` instead of `dates` (Feast's entity dataframe): (key, date) pairs, or a SpineTable of the database (its
        dates read first, one statement more); a row per pair, `spine_date`, then `as_of` the day before it (nothing of
        the label's day is read), the key, the measures; `snapshots` then keyed by those as_of days.

        `lake` instead of `snapshots`: the DuckLake catalog attached on the connection; each answer reads the last snapshot
        made before the midnight after its as_of day (lake_snapshots() of the dates, or of a spine's as_of days, those of a
        SpineTable read from it first)."""
        if lake is not None and snapshots is not None:
            raise QueryError("lake: the snapshots are found in the catalog; give `lake` or `snapshots`, not both")
        size = 0
        if isinstance(spine, SpineTable):
            days: dict[dt.date, int] = {}
            for day, n in self._rows(spine.dates_sql(self.dialect), con):
                days[_spine_day(day)] = days.get(_spine_day(day), 0) + int(n)
            if not days:
                raise QueryError(f"spine: the table {spine.table} has no row with a key and a date")
            dates, size = dates if dates is not None else sorted(days), sum(days.values())
        elif spine is not None:
            size = spine_size(spine)
        if lake is not None:          # the snapshot of each day read: a date, or the day before a spine's date
            read = (feature_dates(dates) if spine is None else [d - dt.timedelta(days=1) for d in (feature_dates(dates) if dates is not None else spine_pairs(spine))])
            snapshots = dict(self.lake_snapshots(lake, read, con))
        with recording() as tables_read, counted_joins() as joins:
            f = self.compile_features(request, dates, snapshots, spine, con)
        rows = tuple(tuple(r) for r in self._rows(f.sql, con))
        if spine is not None:
            f = replace(f, notes=spine_notes(f, spine, size, len(rows)))
        given = {**request, **({"spine": _spine_given(spine)} if spine is not None else {"dates": [d.isoformat() for d in f.dates]}),
                 **({"snapshots": {str(k): v for k, v in snapshots.items()}} if snapshots else {}), **({"lake": lake} if lake else {})}
        return Result(f.columns, rows, (*f.notes, *self._read(tables_read, joins)), f.sql, f.keys, given)

    def lake_snapshots(self, catalog: str, dates: Sequence[Any], con: Any = None) -> dict[dt.date, int]:
        """date -> the last snapshot of the attached DuckLake catalog made before the midnight after it (the session's time
        zone): `snapshots` for features() that read every table as it was known at the end of each date."""
        return lake_snapshots(lambda sql: self._rows(sql, con), catalog, dates)

    @short
    @as_of_data
    def compile_series(self, request: Asked, **keys: Unpack[RequestKeys]) -> Series:
        """The statement of series() and how its rows become series."""
        return compile_series(self.model, cast("dict[str, Any]", request), self.tables, self.dialect)

    @short
    @as_of_data
    def series(self, request: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> Result:
        """Each series' history for a forecasting model (Chronos, AutoGluon): the request, broken down by one calendar key,
        read up to its as_of as a feature is, in the long format: item_id (the other keys of `by`, joined by "/"; "all"
        without any), timestamp (the calendar key), the measures. Each item from its first period with a value other
        than 0 or empty, up to the last complete period on or before as_of (a note says what is left out)."""
        with recording() as read, counted_joins() as joins:
            s = self.compile_series(request)
        columns, rows, notes = series_rows(s, self._rows(s.sql, con))
        return Result(columns, rows, (*notes, *self._read(read, joins)), s.sql, columns[:2], dict(cast("dict[str, Any]", request)), {"as_of": s.as_of, "period": s.period, "cohort": s.cohort})

    @as_loaded
    def materialize(self, con: Any = None, out: str | Path = ".", only: str | Sequence[str] | None = None) -> list[str]:
        """Write out the model's saved requests, as of today (minus the model's as_of_lag) unless a request gives as_of:
        views and tables in this database (re-created; their comment holds the notes, the request and as_of), .xlsx
        and Parquet files in `out` (their notes inside). Run it after every load: a view keeps the as_of it was made
        with. `only`: the saved requests whose name contains this text (or one of these texts). Returns one line per request written."""
        con = con if con is not None else self.con
        lines = []
        for s in self.model.saved.values():
            if not chosen(s.name, only):
                continue
            if s.dates is not None:
                lines.extend(self._materialize_features(s, con, out))
                continue
            if s.kind in ("xlsx", "parquet"):
                result = self.run(s.request, con)
                path = Path(out) / f"{s.name}.{s.kind}"
                (result.to_xlsx if s.kind == "xlsx" else result.to_parquet)(path)
                lines.append(f"{s.kind} {path}: {len(result)} rows")
                notes = result.notes
            else:
                on = self._keeping() if s.kind == "view" else self       # a view answers after the next load too, whatever was counted today; a table is written now
                with counted_joins() as joins:
                    c = on.compile(s.request, con)
                # a view or a table holds the answer only: no statement counts its orphans, the profile's say them
                said, more = on._static(replace(c, uncounted=uncounted(self.model, joins, ())), s.request, c.notes)
                notes = (*said, *more, *idle_notes(on._picked(c), self.profile, c, c.columns, None))
                keys = on._keys_told(c.joins, c.assumes)
                self._ddl(s.name, s.kind, c.sql, notes, {"as_of": str(c.as_of), **keys}, s.request, con)
                lines += [f"{s.kind} {s.name}: as of {c.as_of}", *self._relies(keys)]
            lines.extend(f"  note: {n}" for n in notes)
        return lines

    def _materialize_features(self, s: Saved, con: Any, out: str | Path) -> list[str]:
        """A saved feature request written out: its dates (the last period ends as of today minus the model's as_of_lag,
        when they move), the feature table as a view, a table or a file."""
        dates = saved_dates(self.model, s)
        assert dates is not None
        shown = f"{dates[0]} .. {dates[-1]}, {len(dates)} dates"
        if s.kind in ("xlsx", "parquet"):
            result = self.features(s.request, dates, con=con)
            path = Path(out) / f"{s.name}.{s.kind}"
            (result.to_xlsx if s.kind == "xlsx" else result.to_parquet)(path)
            return [f"{s.kind} {path}: {len(result)} rows, as of {shown}", *(f"  note: {n}" for n in result.notes)]
        on = self._keeping() if s.kind == "view" else self
        with recording() as read, counted_joins() as joins:
            f = on.compile_features(s.request, dates, con=con)
        notes = (*f.notes, *on._read(read, joins))
        enforced = self.profile.enforced if self.profile is not None else ()
        keys = on._keys_told(read, [x for x in assumed(on.model, read, self._rel) if x.rsplit(".", 1)[0] not in enforced])
        self._ddl(s.name, s.kind, f.sql, notes, {"dates": [d.isoformat() for d in f.dates], **keys}, s.request, con)
        return [f"{s.kind} {s.name}: as of {shown}", *self._relies(keys), *(f"  note: {n}" for n in notes)]

    def _keys_told(self, read: Collection[str], assumes: Sequence[str]) -> dict[str, list[str]]:
        """What the comment of a view or a table says of the keys its statement joins by: those read one row per value, and those joined as they stand."""
        return {**({"one_row_per_key": [x.rstrip(CONVERTED) for x in once]} if (once := read_once(self.model, read)) else {}), **({"relies_on_unique": list(assumes)} if assumes else {})}

    def _relies(self, keys: dict[str, list[str]]) -> list[str]:
        """The keys a statement joins as they stand, among the lines printed, where the database keeps no comment of ours."""
        return [f"  relies on unique keys: {', '.join(keys['relies_on_unique'])}"] if self.dialect.name == "clickhouse" and "relies_on_unique" in keys else []

    def _ddl(self, name: str, kind: str, sql: str, notes: Sequence[str], when: dict[str, Any], request: dict[str, Any], con: Any) -> None:
        """Re-create a view or a table of a compiled statement; its comment keeps the notes, as_of (a feature table's
        dates), the keys the statement joins by and the request (PostgreSQL and DuckDB: COMMENT ON; ClickHouse: printed only)."""
        import json
        what: Literal["VIEW", "TABLE"] = "VIEW" if kind == "view" else "TABLE"
        if self.dialect.name == "clickhouse":
            engine = "" if kind == "view" else " ENGINE = MergeTree ORDER BY tuple()"
            self._command(f"CREATE OR REPLACE {what} `{name}`{engine} AS {sql}", con)
            return
        meta = json.dumps({"notes": [as_dict(n) for n in notes], **when, "request": request}, ensure_ascii=False, default=str)
        for statement in self.dialect.replace_as(what, name, sql, meta):
            self._command(statement, con)
