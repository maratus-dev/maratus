"""Whether a model binds in a database: its tables and columns are there, its expressions have types the database can read, its dates compare with a
date. No row is read (every statement is over `WHERE 1 = 0`), and what goes together is asked in one statement, taken apart only when that one fails: a model
that fits costs about two statements a table. `check` reports what it finds; an engine made with a connection warns of it at once (engine/core.py), and
a request the database refuses is explained by it (engine/answers.py): a misspelt column is the model's, not the request's."""
from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from . import sqltree
from .derived import bare
from .formula import AS_OF, columns_in, dimensions_of, fill, qualify
from .model import DAY, IDENT, Dimension, Fact, Measure, Model, columns_read
from .model.joined import as_written
from .model.private import named_private
from .row_order import linked, valued_t
from .sqltree import duckdb_text

Error = Callable[[str], str | None]       # what the database says of a statement (`fault`); None: it runs
MEANT = re.compile(r'(?:Did you mean|Candidate bindings:)[ :]*"?([^"\n?]+)"?')       # DuckDB's own guess, on a line below the error
COLUMN = re.compile(r'(?:column named|Referenced column) "([^"]+)"')                 # the column it did not find; its candidates may be as far from it as birth_year from id

CLICKHOUSE = re.compile(r"^Received ClickHouse exception.*?DB::Exception: | ?\(for url \S+\)$", re.DOTALL)       # what its client writes around the error


def fault(run: Callable[[], object]) -> str | None:
    """The first line of the error a statement raises, with the name the database guesses was meant; None when it runs."""
    try:
        run()
    except Exception as e:  # noqa: BLE001 — whatever the database says is the answer
        text = CLICKHOUSE.sub("", str(e).strip())
        first = (text.splitlines() or [type(e).__name__])[0]
        meant = MEANT.search(text, len(first))
        if meant is not None and (asked := COLUMN.search(first)) is not None:
            near = {c.rsplit(".", 1)[-1].lower(): c for c in re.findall(r'"([^"]+)"', text[meant.start():].split("\n")[0])}
            close = difflib.get_close_matches(asked[1].lower(), near, n=1)
            return f"{first.rstrip('!')}; did you mean {near[close[0]]}?" if close else first
        own = meant is not None and not meant[1].strip().startswith(("pg_", "duckdb_", "sqlite_", "information_schema"))      # not one of the catalog's
        return f"{first.rstrip('!')}; did you mean {meant[1].strip()}?" if meant is not None and own else first
    return None


@dataclass(frozen=True, slots=True)
class Misfit:
    """What does not fit: the text, and the table and its columns a statement must read to fail by it."""
    text: str
    table: str
    columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "text", as_written(self.text))


@dataclass(frozen=True, slots=True)
class _Asked:
    """One expression to bind: what it is selected from, the select item (`where`: its condition apart, of an aggregate), what is wrong when it fails."""
    read: str
    item: str
    said: Callable[[str], str]
    table: str
    columns: tuple[str, ...]
    where: str | None = None

    @property
    def alone(self) -> str:
        return f"SELECT {self.item} FROM {self.read} WHERE " + (f"({self.where}) AND 1 = 0" if self.where is not None else "1 = 0")


EMPTIED = {"duckdb": "TRY_CAST in place of CAST leaves a text that is no date empty", "trino": "TRY_CAST in place of CAST leaves a text that is no date empty",
           "mssql": "TRY_CAST in place of CAST leaves a text that is no date empty", "clickhouse": "a text that is no date is left empty by the first, and stops the second"}


def dates_of_text(column: str, dialect: str) -> tuple[str, str, str]:
    """How the model reads a text column as a date on a database: written 2024-01-05, in another format, and what else to know. In DuckDB's SQL, as the whole
    model is, by what that database has a translation of."""
    whole = f"strptime({column}, '%Y-%m-%d')" if dialect == "oracle" else f"CAST({column} AS DATE)"       # Oracle's cast to a date goes by the session's format
    told = [*([EMPTIED[dialect]] if dialect in EMPTIED else []), *([f"the model's SQL is DuckDB's, translated for {dialect}"] if dialect != "duckdb" else [])]
    return whole, f"strptime({column}, '%d.%m.%Y')", f" ({'; '.join(told)})" if told else ""


class Binds:
    """A model bound to a database's tables: `readable`, the model tables it can read; `missing`, the (table, column) not there; `misfits`."""

    def __init__(self, model: Model, rel: Callable[[str], str], error: Error, dialect: str = "duckdb"):
        self.model, self.rel, self.error, self.dialect = model, rel, error, dialect
        self.readable: set[str] = set()
        self.missing: set[tuple[str, str]] = set()
        self.misfits: list[Misfit] = []
        self._sources: dict[str, str] = {}
        self._tables()
        self._expressions()

    def _tables(self) -> None:
        """Every table can be read and has the columns the model reads in it."""
        model, rel, error = self.model, self.rel, self.error
        readers = columns_read(model)                      # model table -> column -> what reads it
        for t, c in named_private(model):                  # a misspelt one would hide nothing
            readers.setdefault(t, {}).setdefault(c, f"table {t}: private")
        made = {**{t: h.reads for t, h in model.hierarchies.items()}, **{t: model.behind(t) for t in readers if model.inputs(t) is not None}}
        made |= {t: (*made.get(t, ()), *joined) for t in readers if (joined := model.joined_to(t))}
        for t, cols in sorted(readers.items(), key=lambda x: x[0] in made):      # a hierarchy, a union, a query, rows with columns through joins after the tables they are made from
            if t in made and any(x in made[t] for x in {x for x, _ in self.missing} | readers.keys() - self.readable - made.keys()):
                continue            # reported where the table or the column is
            whole = bool(cols) and error(f"SELECT {', '.join(f'{duckdb_text(sqltree.column(c, t))}' for c in cols)} FROM {rel(t)} AS {t} WHERE 1 = 0") is None
            if not whole and (e := error(f"SELECT * FROM {rel(t)} AS {t} WHERE 1 = 0")) is not None:
                with bare(t):
                    own = [Misfit(f"table {t}: columns.{n}: {sql} fails: {x}", t) for n, sql in model.columns_of(t)
                           if (x := error(f"SELECT {qualify(sql, t)} FROM {rel(t)} AS {t} WHERE 1 = 0")) is not None]
                if own:
                    self.misfits += own
                    continue
                self.misfits.append(Misfit(f"table {t} ({rel(t) if model.queried(t) is None else 'its sql'}) cannot be read: {e}", t))
                continue
            self.readable.add(t)
            with bare(t):               # the table without the sessions made of its rows
                for f, s in model.sessions_in(t):
                    if error(f"SELECT {t}.{s.name} FROM {rel(t)} AS {t} WHERE 1 = 0") is None:
                        self.misfits.append(Misfit(f"fact {f.name}: sessions.{s.name}: the table {t} has a column of that name; give the sessions another", t, (s.name,)))
                for n, sql in model.columns_of(t):
                    if error(f"SELECT {t}.{n} FROM {rel(t)} AS {t} WHERE 1 = 0") is None:
                        self.misfits.append(Misfit(f"table {t}: columns.{n}: the table has a column of that name; give this one another", t, (n,)))
            for c, who in () if whole else cols.items():
                if (e := error(f"SELECT {duckdb_text(sqltree.column(c, t))} FROM {rel(t)} AS {t} WHERE 1 = 0")) is not None:
                    self.missing.add((t, c))
                    self.misfits.append(Misfit(f"table {t}: column {c}, read by {who}, is not there: {e}", t, (c,)))

    def fine(self, table: str | None, *texts: str | None) -> bool:
        """Whether the table is there with every column the texts read: what is not is reported once, by its table."""
        return table in self.readable and not any((table, c) in self.missing for text in texts if text for c in columns_in(text))

    def source(self, fact: Fact) -> str:
        """The rows of a fact as FROM reads them, under its table's name: with the values of the rows around each, when it has them."""
        if fact.name not in self._sources:           # the same for each of a fact's measures
            self._sources[fact.name] = duckdb_text(valued_t(self.model, fact, lambda as_: sqltree.relation(f"{self.rel(fact.table)} AS {as_}"), fact.table, linked(self.model, self.rel)))
        return self._sources[fact.name]

    def typed(self, name: str) -> str:
        """A {dimension} of a `where`, as a value of its type (an untyped NULL breaks `{day} + INTERVAL 1 DAY`); {day} in a
        state's value is a date."""
        model = self.model
        if name in (DAY, AS_OF):     # {as_of}: the request's day
            return "CAST(NULL AS DATE)"
        d = model.dimensions[name]
        if d.over:                 # over dimensions: its expression over the values of theirs
            return f"({fill(d.expr, self.typed)})"
        if d.measure:              # a measure per entity: a time for min and max of a time (`{first_icu_in} + INTERVAL 1 DAY`)
            x = model.measures.get(str(d.measure).split("@")[0])
            if x is not None and x.base and x.agg in ("min", "max") and x.expr and not dimensions_of(x.expr) and self.fine(t := model.facts[str(x.fact)].table, x.expr):
                return f"(SELECT {qualify(x.expr, t)} FROM {self.rel(t)} AS {t} WHERE 1 = 0 LIMIT 1)"
            return "CAST(NULL AS DOUBLE)"
        table, expr, rows = self.read_on(d)[0]
        if not self.fine(table, expr):
            return "CAST(NULL AS DOUBLE)"
        return f"(SELECT {qualify(expr, table)} FROM {rows} WHERE 1 = 0 LIMIT 1)"

    def read_on(self, d: Dimension) -> list[tuple[str, str, str]]:
        """(table, SQL over it, what FROM reads) of the dimension's values: one per fact of a dimension of facts."""
        model = self.model
        if d.of_facts:
            return [(model.facts[n].table, sql, self.source(model.facts[n])) for n, sql in d.of_facts]
        fact = model.facts.get(d.take_fact or str(d.state))
        return [(d.table, d.expr, self.source(fact) if fact is not None and fact.table == d.table else f"{self.rel(d.table)} AS {d.table}")]

    def _expressions(self) -> None:
        """Expressions bind in the database (types, functions); one reading a missing column is reported above."""
        model = self.model
        self._bind(self._dates())
        for d in model.dimensions.values():
            if d.over and (e := self.error(f"SELECT {self.typed(d.name)}")):
                self.misfits.append(Misfit(f"dimension {d.name}: {d.expr} fails: {e}", self.read_on(model.dimensions[d.over[0]])[0][0]))
        self._bind([_Asked(read, f"({qualify(text, on)})", lambda e, d=d, text=text: f"dimension {d.name}: {text} fails: {e}", on, tuple(columns_in(text)))      # type: ignore[misc]
                    for d in model.dimensions.values() if not (d.measure or d.over) for on, text, read in self.read_on(d) if self.fine(on, text)])
        self._bind([a for m in model.measures.values() if m.base and (a := self._measure(m)) is not None])

    def _measure(self, m: Measure) -> _Asked | None:
        fact = self.model.facts[str(m.fact)]
        where = fill(m.where, self.typed) if m.where else "TRUE"
        expr = fill(m.expr, self.typed) if m.expr else m.expr      # a {dimension} of the value too, as a value of its type
        if not self.fine(fact.table, expr, where, *(sql for _, sql in fact.along)):
            return None
        value = f"{m.agg}({expr})" if expr else "count(*)"
        if m.agg not in ("sum", "count", "count_distinct", "min", "max", "avg"):
            value = f"min({expr})" if expr else "count(*)"     # the same type check, in every database (a time to convert: no expr)
        if m.agg == "count_distinct":
            value = f"count(DISTINCT {expr})"
        columns = tuple(c for text in (m.expr, m.where) if text for c in columns_in(text))
        return _Asked(self.source(fact), value, lambda e: f"measure {m.name}: fails: {e}", fact.table, columns, where)

    def _dates(self) -> list[_Asked]:
        """The moments of the facts' rows and the anchor of the entity's: each compares with a date, as every request compares it."""
        model, out = self.model, list[_Asked]()
        ent = model.entity
        if ent is not None and ent.anchor and IDENT.fullmatch(ent.anchor) and self.fine(ent.table, ent.anchor) and not any(f.table == ent.table and f.date == ent.anchor for f in model.facts.values()):
            out.append(self._dated(ent.table, f"{ent.table}.{ent.anchor}", ent.anchor, "entity: anchor"))
        for f in model.facts.values():
            own = model.redated(f)
            if f.date and self.fine(f.table, f.date):
                key = f"fact {f.name}: {'from' if f.interval else 'date'}" if own is None else f"fact {own.name}: dates.{next((d for d, moment in own.dates if moment == f.date), f.date)}"
                out.append(self._dated(f.table, f.start(f.table), f.date, key))
            if f.interval and f.until in ("to", "last_day") and f.end and self.fine(f.table, f.end):
                out.append(self._dated(f.table, f.ended(f.table) or qualify(f.end, f.table), f.end, f"fact {f.name}: {f.until}"))
            if f.time and not f.of and self.fine(f.table, f.time, f.date):
                out.append(_Asked(f"{self.rel(f.table)} AS {f.table}", self.one(f"coalesce({f.moment(f.table)}, CAST({f.start(f.table)} AS TIMESTAMP))"),
                                  lambda e, f=f: f"fact {f.name}: time: {f.time} is no time of a row, a timestamp: {e}", f.table, tuple(columns_in(str(f.time)))))      # type: ignore[misc]
        return out

    def one(self, moment: str) -> str:
        """A moment as one value of no rows. ClickHouse compares a text with a date without a word until it has a value to compare: it gets the default of the type."""
        return f"assumeNotNull(min({moment}))" if self.dialect == "clickhouse" else f"min({moment})"

    def _dated(self, table: str, moment: str, text: str, key: str) -> _Asked:
        def said(e: str) -> str:
            head = f"{key}: {text} is no date to the database, so every request that reads it fails: {e}"
            whole, other, note = dates_of_text(text, self.dialect)
            if (ent := self.model.entity) is not None and (table, text) == (ent.table, ent.anchor):       # a column by name: an expression in `date` would be no anchor
                rows = f"* REPLACE ({whole} AS {text})" if self.dialect in ("duckdb", "clickhouse") else f"{ent.key}, {whole} AS {text}, ..."
                return (f"{head}; make it one upstream, or in the model: `{table}: {{key: {ent.key}, sql: \"SELECT {rows} FROM {{{table}_raw}}\"}}` over `{table}_raw: {{source: {table}}}`"
                        + ("" if rows.startswith("*") else " (... the other columns the model reads)"))
            if IDENT.fullmatch(text) is None:
                return head
            return (f"{head}; say in the model how it is read: `{key.split(': ')[1].split('.')[-1]}: \"{whole}\"` for text like 2024-01-05, `\"{other}\"` for a format of its own{note}")
        return _Asked(f"{self.rel(table)} AS {table}", f"CASE WHEN {self.one(moment)} >= DATE '2000-01-01' THEN 1 ELSE 0 END", said, table, tuple(columns_in(text)))

    def _bind(self, asked: Sequence[_Asked]) -> None:
        """The expressions over the same rows in one statement; one by one where it fails, to name those that do. (Some databases refuse in one statement what
        they take alone, a subquery inside an aggregate: then nothing is found.)"""
        together: dict[str, list[_Asked]] = {}
        for a in asked:
            together.setdefault(a.read, []).append(a)
        failed: set[int] = set()
        for read, members in together.items():
            items = [x for a in members for x in (a.item, *([f"count(CASE WHEN {a.where} THEN 1 END)"] if a.where not in (None, "TRUE") else []))]
            if len(members) == 1 or self.error(f"SELECT {', '.join(items)} FROM {read} WHERE 1 = 0") is not None:
                failed |= {id(a) for a in members}
        self.misfits += [Misfit(a.said(e), a.table, a.columns) for a in asked if id(a) in failed and (e := self.error(a.alone)) is not None]


def misfits_of(found: Sequence[Misfit], sql: str) -> list[Misfit]:
    """Those a statement meets: it reads the table and the columns."""
    def named(word: str) -> bool:
        return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", sql, re.IGNORECASE) is not None
    return [m for m in found if named(m.table) and all(named(c) for c in m.columns)]
