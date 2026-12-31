"""A request compiled and answered: rows, columnar answers, the rows behind a cell, the SQL of a rollup. The methods under `short` take the request as a
mapping, or its measures first and its other keys by name (asked.py)."""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Unpack, cast

from .. import columnar
from ..binds import fault, misfits_of
from ..compiler import Compiled, Query, compile_query, rollup_commented, rollup_filled
from ..data_notes import timeless
from ..drill import compile_rows
from ..errors import ModelMisfit, QueryError
from ..experiments import read as experiment_read
from ..kept import relied
from ..key_labels import labels_of
from ..nearest import Nearest, Refusal, nearest
from ..notes import Note, as_dict
from ..orphans import counted_joins, uncounted
from ..quack import Served
from ..recorded import recording
from ..repeated import read_keyed
from ..result import Result
from .asked import Asked, RequestKeys, short
from .core import _duckdb
from .dated import as_loaded, as_of_data, can_read, day_read
from .notes import Noted


class Answers(Noted):
    """A request compiled and run."""

    @short
    @as_of_data
    def compile(self, query: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> Compiled:
        c = compile_query(self._ranged, cast("Query | dict[str, Any]", query), self.tables, self.dialect, self.built(con), self.profile.known() if self.profile is not None else None,
                          self.profile.repeats() if self.profile is not None else None)
        if self.profile is None or not self.profile.enforced:
            return c
        return replace(c, assumes=tuple(x for x in c.assumes if x.rsplit(".", 1)[0] not in self.profile.enforced))        # the database keeps those unique

    @short
    def sql(self, query: Asked, **keys: Unpack[RequestKeys]) -> str:
        """The statement of a request, to run elsewhere. It begins with a comment that names the keys it relies on and nobody checked (an engine without a
        data profile), without a semicolon, at which some clients cut a script. `compile(query).assumes` has every key it relies on, `compile(query).sql` the
        statement alone."""
        c = self.compile(query)
        unsure = [x for x in c.assumes if self.profile is None or x.rsplit(".", 1)[0] in self.profile.unsure()]
        return relied(unsure) + c.sql

    @short
    def nearest(self, request: Asked, **keys: Unpack[RequestKeys]) -> Nearest:
        """Why the request is not answered as asked (an error, or a measure empty in every row), and the nearest requests
        the model answers, each compiled, with what it changes (docs/design/nearest.md); nothing refused when it is
        answered. Nothing is run, but for the day of `as_of: data` on an engine with a connection."""
        if can_read(self):
            try:
                request, _ = day_read(self, request)
            except QueryError as e:                    # refused before there is a day: the same request without one
                return Nearest((Refusal(e.code, str(e)),), e.alternatives)
        return nearest(self.model, request, self.tables, self.dialect)

    def rollup_sql(self, name: str, as_of: Any = None, month: str | None = None) -> str:
        """The SELECT that fills the model's rollup `name`, built as of `as_of` (today minus the model's as_of_lag when
        not given): run it with CREATE TABLE ... AS, or as a dbt model, after every load."""
        return rollup_filled(self._keeping().model, name, as_of, self.tables, self.dialect, month, self.profile.enforced if self.profile is not None else ())

    def rollup_comment_sql(self, name: str, as_of: Any = None) -> str:
        """The statement that writes the day the rollup `name` was built as of into its table's comment: run it after the
        table is built, and the engine reads the days of all rollups in one query instead of one per rollup."""
        return rollup_commented(self._keeping().model, name, as_of, self.tables, self.dialect)

    @as_loaded
    def _columnar(self, query: Asked, con: Any, kind: columnar.Kind) -> Any:
        """A columnar answer (df, pl, arrow, numpy) from DuckDB, with the notes `run` would give (columnar.py). An
        experiment's answer is rewritten from its rows, so it is built from `run`'s; so is one a server gives."""
        if self.dialect.name != "duckdb":
            raise ValueError(f"columnar answers come from DuckDB only; with {self.dialect.name} use run(...).df()")
        c = self.compile(query, con)
        con = con if con is not None else self.con
        if c.experiment is not None or isinstance(con, Served):          # DuckDB hands over rows alone from a server, no relation and no Arrow
            result = self._result(c, query, con)
            if kind == "numpy":
                import numpy as np
                return columnar.attach({n: np.array([r[j] for r in result.rows]) for j, n in enumerate(result.columns)}, kind,
                                       [as_dict(n) for n in result.notes], result.keys, result.sql)
            data = result.df() if kind == "df" else result.arrow() if kind == "arrow" else result.pl()
            return columnar.attach(data, kind, [as_dict(n) for n in result.notes], result.keys, result.sql)
        sent = c.probe.sql if c.probe is not None else c.sql
        cur = con.cursor() if con is not None else _duckdb().connect()
        with self._explained(c, con), self._unquoted(sent):
            data = columnar.fetch(cur.sql(sent), kind)
        absent: list[Note] = []
        if c.probe is not None:
            data, first = columnar.split(data, kind, len(c.columns))
            _, absent = c.probe.split(len(c.columns), (first,))
        rows = columnar.rows_of(data, kind) if self._reads_rows(c, query) else ()
        _, noted = self._noted(c, query, c.columns, rows, absent)
        return columnar.attach(data, kind, [as_dict(n) for n in noted], c.keys, sent)

    @contextmanager
    def _explained(self, c: Compiled, con: Any) -> Iterator[None]:
        """A failure of the database with a statement that reads a `time` the profile knows for a number, or what of the model the database cannot read
        (binds.py): said in the model's words. Any other failure is the database's own."""
        try:
            yield
        except Exception as e:
            if self.profile is not None and (why := timeless(self._picked(c), self.profile, [*(f for f, _ in c.reads), *c.lookups])) is not None:
                raise QueryError(why) from e
            if fault(lambda: self._rows(self.dialect.finish("SELECT 1"), con, quiet=True)) is None and (found := misfits_of(self.misfits(con), c.sql)):       # a connection that still answers
                raise ModelMisfit("the model does not fit the database: " + "; ".join(m.text for m in found)) from e
            raise

    @short
    @as_loaded
    def run(self, query: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> Result:
        """Execute the query and return its rows: `run({"measures": ["revenue"], "by": ["month"]})`, or `run("revenue", by="month")`. `con` overrides the
        engine's connection for this call."""
        return self._result(self.compile(query, con), query, con)

    def _result(self, c: Compiled, query: Any, con: Any) -> Result:
        """The answer of a compiled statement: from the cache when it has one for the statement on the data as it is now."""
        sent = c.probe.sql if c.probe is not None else c.sql      # the answer, with its filter values looked for in the data
        key = self.cache.key(sent) if self.cache is not None else None
        if key is not None and self.cache is not None and (kept := self.cache.get(key)) is not None:
            return replace(kept, request=_given(query))
        with self._explained(c, con):
            rows = tuple(tuple(r) for r in self._rows(sent, con))
        absent: list[Note] = []
        if c.probe is not None:                                     # a filter value in no row of the data (a misspelt one)?
            rows, absent = c.probe.split(len(c.columns), rows)
        columns, noted_ = self._noted(c, query, c.columns, rows, absent)
        noted = tuple(noted_)
        if c.experiment is not None:     # an A/B test: the sample ratio check, the units in two variants, the lifts within the noise
            columns, rows, read = experiment_read(c.experiment, columns, rows)
            noted = (*noted, *(n for n in read if n not in noted))        # the units left out are counted beside the answer too: it may have no row
        result = Result(columns, rows, noted, sent, c.keys, _given(query), _dates(c), c.snapshot, c.flags, labels_of(c.labels, c.label_rules, columns, rows))
        if key is not None and self.cache is not None:
            self.cache.put(key, result)
        return result

    @as_of_data
    def rows(self, query: Query | dict[str, Any], cell: dict[str, Any], measure: str | None = None, columns: Sequence[str] | None = None, limit: int = 100,
             con: Any = None) -> Result:
        """The rows of a fact behind one cell of the request's answer (drill-through), as the measure counts them: the same
        filters, life window, trim, shift. `cell`: the keys of `by` with the row's values (a row of `result.dicts()`
        will do); a key it leaves out, or one its is_total flag marks, is added up as in a total row. `measure`: a
        measure of the request, the first by default; a formula whose base measures read the same rows shows each. Each
        row: the entity, the date (the anchor too for a cohort), the dimensions in `columns` (the measure's `drill` list
        in the model when `columns` is None; an empty list asks for none), and each base measure's value, what its
        aggregate adds up. At most `limit` rows (up to 10 000), by date and entity, with a note when cut."""
        with recording() as read, counted_joins() as joins:
            c = compile_rows(self.model, query, cell, measure, None if columns is None else tuple(columns), limit, self.tables, self.dialect)
        result = self._result(replace(c, joins=read_keyed(self.model, read), uncounted=uncounted(self._picked(query), joins, ())), query, con)
        if len(result.rows) <= limit:
            return result
        cut = Note("ROWS_CUT", f"only the first {limit} rows behind the cell: give `limit` (up to 10 000), or a cell of a finer breakdown")
        return replace(result, rows=result.rows[:limit], notes=(*result.notes, cut))

    @short
    def show(self, query: Asked, con: Any = None, digits: int = 2, max_rows: int | None = 50, **keys: Unpack[RequestKeys]) -> None:
        """Run the query (as `run` takes it) and print the answer as a table."""
        self.run(query, con).show(digits, max_rows)

    # Columnar answers: DuckDB hands over whole columns, no Python object per row is created.
    @short
    def df(self, query: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> Any:
        """pandas.DataFrame; the notes in `attrs["maratus"]`."""
        return self._columnar(query, con, "df")

    @short
    def pl(self, query: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> Any:
        """polars.DataFrame; polars has no place for notes, so they come as a `NotesWarning`."""
        return self._columnar(query, con, "pl")

    @short
    def arrow(self, query: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> Any:
        """pyarrow.Table; the notes in the schema's metadata."""
        return self._columnar(query, con, "arrow")

    @short
    def numpy(self, query: Asked, con: Any = None, **keys: Unpack[RequestKeys]) -> dict[str, Any]:
        """Column name -> numpy array; the notes come as a `NotesWarning`."""
        out: dict[str, Any] = self._columnar(query, con, "numpy")
        return out


def _dates(c: Compiled) -> dict[str, Any]:
    return {"as_of": c.as_of, "period": c.period, "cohort": c.cohort, **({"entity": c.entity} if c.entity else {}), **({"anchor": c.anchor} if c.anchor else {}),
            **({"known_as_of": c.known_as_of} if c.known_as_of else {})}


def _given(query: Any) -> Any:
    return dict(query) if isinstance(query, dict) else None
