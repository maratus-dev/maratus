"""Why numbers differ: top changes, the difference between two requests or from another tool's query, mix and rate, drivers, revisions."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from ..change import Split, compile_split, split_rows
from ..compiler import QueryError, parse
from ..difference import Decomposition, compile_difference, difference_rows
from ..difference_side import Sides, compile_difference_rows, side_rows
from ..drill import CHANGE, SHARE, SIZE, changes_note, changes_request
from ..drivers import MAX_DIMENSIONS, MAX_GROUPS, MIN_SHARE, checked, search
from ..key_labels import labels_of
from ..model import Model
from ..orphans import counted_joins
from ..outside import Reading, compile_difference_sql, difference_sql_rows, read_sql
from ..recorded import recording
from ..request import entity_of, values_only
from ..result import Result
from ..revision import Revision, compile_readings, compile_revision, revision_drivers, revision_rows
from ..tree import BRANCHES, DEPTH, STATEMENTS, tree
from .answers import Answers
from .dated import as_of_data


class Differences(Answers):
    """Explaining the difference of two numbers."""

    def _picked_by(self, start: Any, end: Any) -> Model:
        """The model of the entity both requests of a difference pick; the engine's own when they differ, which the difference refuses."""
        return self._picked(start) if end is None or entity_of(start) == entity_of(end) else self.model

    @as_of_data
    def change_by(self, query: dict[str, Any], dimension: str, shift: Sequence[Any] | None = None, limit: int = 10, con: Any = None) -> Result:
        """The members of `dimension` that explain the change of the request's one measure between its `period` and the
        same span `shift` (n, unit) earlier (the span just before by default: as many whole months, else days), as Tableau
        Pulse's top contributors: the measure in both, the change, and the share of the whole's change (a sum or a count
        only, whose members' changes add up to it), the largest changes up or down first, at most `limit`, and the row
        is_total of the whole. One statement, the engine's own request (`result.sql`)."""
        body, moved, adds = changes_request(self._picked(query), query, dimension, shift, limit)
        result = self._result(self.compile(values_only(parse(self._picked(query), body)), con), query, con)
        size = result.columns.index(SIZE)
        names = {CHANGE: "change", SHARE: "share"}
        return replace(result, columns=tuple(names.get(c, c) for c in result.columns if c != SIZE),
                       rows=tuple(r[:size] + r[size + 1:] for r in result.rows), notes=(*result.notes, *changes_note(body["measures"][0], moved, adds)))

    @as_of_data
    def compile_difference(self, start: dict[str, Any], end: dict[str, Any] | None = None, con: Any = None, split: str | None = None) -> Decomposition:
        """The one statement of difference(): every step between the two requests, stacked."""
        return compile_difference(self._picked_by(start, end), start, end, self.tables, self.dialect, self.built(con), split)

    @as_of_data
    def difference(self, start: dict[str, Any], end: dict[str, Any] | None = None, con: Any = None, split: str | None = None) -> Result:
        """Why two numbers differ: the difference of the end request's measure from the start request's, split into one part
        per difference of their definitions (the measure, each modifier, each condition, `period`, `as_of`, ...), each
        part that difference's change averaged over every order of the differences (Shapley), so that the parts add up to
        the whole difference. `end` absent: the start request's two measures, the first against the second. Per row of
        the breakdown: the start (step 0), the parts, the end; one statement holds every step (docs/design/difference.md).
        `split`: "formula", each part split by the terms of the measure's formula (revenue, orders of aov); "mix", the totals
        row's parts split into mix and rate by the groups of the one dimension of `by` (a column `through` names them)."""
        with recording() as read, counted_joins() as joins:
            b = self.compile_difference(start, end, con, split)
        columns, rows, notes = difference_rows(b, self._rows(b.sql, con))
        return Result(columns, rows, (*notes, *self._read(read, joins)), b.sql, b.keys, {"start": start, "end": end}, None, None, b.flags, labels_of(b.labels, b.label_rules, columns, rows))

    def read_sql(self, sql: str, con: Any = None, dialect: str = "duckdb", as_of: Any = None, extended: bool = True) -> Reading:
        """Another tool's query read as a request of this model: the request, and what the query counts otherwise (the
        gaps, in words); a query it cannot read is refused with the reason. Reads the tables' columns and keys on a
        DuckDB connection (docs/design/difference.md, "Stage 3"); `dialect`: the SQL dialect of the query's text; `extended`:
        CTEs, subqueries of FROM and semi-joins read too (False: one SELECT over tables only, the MCP tool's reader)."""
        return read_sql(self.model, sql, self._duck(con, "read_sql"), self.tables, dialect, as_of, extended)

    @as_of_data
    def difference_sql(self, sql: str, request: dict[str, Any] | None = None, con: Any = None, dialect: str = "duckdb", extended: bool = True) -> Result:
        """Why another tool's query gives another number than the model's request: the query read as a request, and
        the difference from the query's number (step 0) through its reading (step 1, its gaps in words) and the differences
        of the reading from the request to the request's number; against its own reading when `request` is absent. One
        statement holds the query and every step (DuckDB)."""
        con = self._duck(con, "difference_sql")
        with recording() as tables_read, counted_joins() as joins:
            reading, b, sql_ = compile_difference_sql(self.model, sql, request, con, self.tables, dialect, self.built(con), extended)
        columns, rows, notes = difference_sql_rows(reading, b, self._rows(sql_, con))
        return Result(columns, rows, (*notes, *self._read(tables_read, joins)), sql_, b.keys, {"sql": sql, "request": request}, None, None, b.flags, labels_of(b.labels, b.label_rules, columns, rows))

    def _duck(self, con: Any, what: str) -> Any:
        if self.dialect.name != "duckdb":
            raise QueryError(f"{what}: reading a query from outside needs a DuckDB engine and connection (the tables' columns and keys)")
        con = con if con is not None else self.con
        if con is None:
            raise QueryError(f"{what}: give `con`, a DuckDB connection to the tables the query reads")
        return con

    @as_of_data
    def compile_difference_rows(self, start: dict[str, Any], end: dict[str, Any] | None = None, cell: dict[str, Any] | None = None,
                            columns: Sequence[str] = (), limit: int = 100) -> Sides:
        """The one statement of difference_rows(): the rows behind the cell of the start, the end and the steps between."""
        return compile_difference_rows(self._picked_by(start, end), start, end, cell, tuple(columns), limit, self.tables, self.dialect)

    @as_of_data
    def difference_rows(self, start: dict[str, Any], end: dict[str, Any] | None = None, cell: dict[str, Any] | None = None, columns: Sequence[str] = (),
                    limit: int = 100, con: Any = None) -> Result:
        """For sums: the rows the start request counts in the cell (a row of the difference's breakdown; the whole when absent)
        and the end does not (`side` start), and those the end counts and the start does not (`side` end), each with the
        differences of the difference that, alone, leave it out of the other side (`left_out_by`); the end's values less the
        start's are the cell's difference. Each row: the entity, the date, `columns`, the value. One statement
        (docs/design/difference.md, "Rows on one side only")."""
        with recording() as read, counted_joins() as joins:
            s = self.compile_difference_rows(start, end, cell, columns, limit)
        cols, rows, notes = side_rows(s, self._rows(s.sql, con))
        return Result(cols, rows, (*notes, *self._read(read, joins)), s.sql, s.keys, {"start": start, "end": end, "cell": cell})

    @as_of_data
    def compile_mix_rate(self, query: dict[str, Any], dimension: str | Sequence[str], shift: Sequence[Any] | None = None, volume: str | None = None,
                         con: Any = None) -> Split:
        """The one statement of mix_rate(): the request over both periods by the dimension, stacked."""
        return compile_split(self._picked(query), query, dimension, shift, volume, self.tables, self.dialect, self.built(con))

    @as_of_data
    def mix_rate(self, query: dict[str, Any], dimension: str | Sequence[str], shift: Sequence[Any] | None = None, volume: str | None = None,
                 con: Any = None) -> Result:
        """Why a number changed: the change of the request's measure between the period `shift` (n, unit) away (the span
        just before by default) and its `period`, split by the groups of `dimension` (or of a pair of dimensions: a group
        is a pair of their values) into the mix (the groups' shares of
        the measure's denominator moved) and the rate (each group's own value moved), and for a sum with `volume` (its
        volume: revenue per visitors) the volume too; each part its factor's change averaged over every order of the
        factors, so that they add up to the change exactly (docs/design/change.md). One statement holds both periods."""
        with recording() as read, counted_joins() as joins:
            s = self.compile_mix_rate(query, dimension, shift, volume, con)
        o = split_rows(s, self._rows(s.sql, con))
        return Result(o.columns, o.rows, (*o.notes, *self._read(read, joins)), s.sql, s.dimensions, query, {"as_of": s.as_of, "period": s.periods[1], "cohort": None},
                      None, ("is_total",))

    @as_of_data
    def drivers(self, query: dict[str, Any], shift: Sequence[Any] | None = None, volume: str | None = None, dimensions: Sequence[str | Sequence[str]] | None = None,
                max_dimensions: int = MAX_DIMENSIONS, max_groups: int = MAX_GROUPS, min_share: float = MIN_SHARE, con: Any = None) -> Result:
        """Which dimensions explain the change of the request's measure (as mix_rate takes it): each of `dimensions` (every
        dimension of the model by default, at most max_dimensions) split into mix and rate in one statement of its own,
        a dimension with more than max_groups groups left out; ranked by how much of the change its mix and its most
        different group explain, those below min_share named in a note as explaining nothing (docs/design/change.md). A pair
        of names in `dimensions` is one candidate, a group of two dimensions. The noise is checked by default (95 %, the
        request's `intervals` its level, `false` to turn it off): a dimension that explains the change only within the noise
        of the entities' totals is not ranked, and a note names it."""
        built = self.built(con)
        query = checked(self._picked(query), query)
        with recording() as read, counted_joins() as joins:
            found = search(self._picked(query), query, lambda d: compile_split(self._picked(query), query, d, shift, volume, self.tables, self.dialect, built, max_groups),
                           lambda sql: self._rows(sql, con), volume, dimensions, max_dimensions, max_groups, min_share)
        return Result(found.columns, found.rows, (*found.notes, *self._read(read, joins)), found.sql, ("dimension",), query)

    @as_of_data
    def drivers_tree(self, query: dict[str, Any], shift: Sequence[Any] | None = None, volume: str | None = None,
                     dimensions: Sequence[str | Sequence[str]] | None = None, depth: int = DEPTH, branches: int = BRANCHES,
                     max_dimensions: int = MAX_DIMENSIONS, max_groups: int = MAX_GROUPS, min_share: float = MIN_SHARE,
                     max_statements: int = STATEMENTS, con: Any = None) -> Result:
        """The decomposition tree of a change: the whole split by the dimension that explains most of its change (as
        drivers ranks them), each group that carries the change through its own rate split again by the dimension that
        explains most of that group's change, to `depth` levels, at most `branches` groups a node and `max_statements`
        statements; every node's parts in the whole's units, so that they add up level by level (docs/design/change.md).
        The noise is checked by default, as by drivers: a group goes down only when its rate part is beyond it."""
        built = self.built(con)
        query = checked(self._picked(query), query)
        with recording() as read, counted_joins() as joins:
            found = tree(self._picked(query), query, lambda body, p, d: compile_split(self._picked(query), body, d, shift, p, self.tables, self.dialect, built, max_groups),
                         lambda sql: self._rows(sql, con), volume, dimensions, depth, branches, max_dimensions, max_groups, min_share, max_statements)
        return Result(found.columns, found.rows, (*found.notes, *self._read(read, joins)), found.sql, ("level", "node"), query)

    @as_of_data
    def compile_revision(self, query: dict[str, Any], sent: Any, dimension: str | None = None, limit: int = 10, con: Any = None) -> Revision:
        """The one statement of revision(): the two readings, by the dimension and whole, and the late rows' counts."""
        return compile_revision(self._picked(query), query, sent, dimension, limit, self.tables, self.dialect, self.built(con))

    @as_of_data
    def revision(self, query: dict[str, Any], sent: Any, dimension: str | None = None, limit: int = 10, con: Any = None) -> Result:
        """Why a number I sent changed: the request's one measure as known at `sent` (`known_as_of`: the rows loaded by
        then) and as known now, both as of the day it was asked as of then; the change of the whole and of each group of
        `dimension` (a calendar key too: the days the late rows were for), the largest first, at most `limit`, each with
        its share of the whole's change for a sum or a count; a note counts the rows loaded after the moment per fact.
        One statement (`result.sql`)."""
        with recording() as read, counted_joins() as joins:
            r = self.compile_revision(query, sent, dimension, limit, con)
        columns, rows, notes = revision_rows(r, self._rows(r.sql, con))
        return Result(columns, rows, (*notes, *self._read(read, joins)), r.sql, (dimension,) if dimension else (), query,
                      {"as_of": r.as_of, "period": r.period, "cohort": None}, None, ("is_total",))

    @as_of_data
    def revision_drivers(self, query: dict[str, Any], sent: Any, volume: str | None = None, dimensions: Sequence[str | Sequence[str]] | None = None,
                         max_dimensions: int = MAX_DIMENSIONS, max_groups: int = MAX_GROUPS, min_share: float = MIN_SHARE, con: Any = None) -> Result:
        """Which dimensions explain the change of the request's measure between its readings as known at `sent` and now
        (revision), ranked as drivers ranks a change between periods: each split into mix and rate (a ratio, or a sum
        against `volume`) in a statement of its own."""
        built = self.built(con)
        with recording() as read, counted_joins() as joins:
            found = revision_drivers(self._picked(query), query, sent, lambda then, now, c: compile_readings(self._picked(query), then, now, c, volume, self.tables, self.dialect,
                                                                                                    built, max_groups),
                                     lambda sql: self._rows(sql, con), volume, dimensions, max_dimensions, max_groups, min_share)
        return Result(found.columns, found.rows, (*found.notes, *self._read(read, joins)), found.sql, ("dimension",), query)
