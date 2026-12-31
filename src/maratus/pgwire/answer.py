"""One statement of a client -> its answer: a SELECT over the model's table runs a request on the engine; a SELECT over
pg_catalog or information_schema (or without FROM) reads the catalog; SET, SHOW, BEGIN and the like are what a driver
sends around its queries; anything that writes is refused: the endpoint only reads."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, SqlglotError

from .. import Engine, QueryError
from ..request_filters import joined_filters, plain_filters
from ..request_model import asked_on
from ..request_periods import DATA
from .catalog import SPELLED, Catalog, CatalogError, is_catalog
from .limits import Limits
from .messages import Field, Notice
from .pgtypes import TEXT
from .plans import Plan
from .reading import Refused
from .settings import AS_OF, State, command, transaction
from .table import Table
from .translate import plan

SQLSTATE = {"UNKNOWN_MEASURE": "42703", "UNKNOWN_DIMENSION": "42703", "UNKNOWN_MODIFIER": "42703", "UNKNOWN_KEY": "42601", "BAD_VALUE": "22023",
            "CONFLICT": "0A000", "NEEDS_PERIOD": "22023", "BAD_FORMULA": "42601"}
COMMANDS = ("SET", "RESET", "DISCARD", "DEALLOCATE", "CLOSE", "LISTEN", "UNLISTEN", "BEGIN", "START", "COMMIT", "END", "ROLLBACK", "ABORT", "SAVEPOINT", "RELEASE")
MAX_VALUES = 1000                      # the values of one dimension a slicer gets (engine.values' limit)
WRITES: tuple[type[exp.Expr], ...] = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter, exp.TruncateTable,
                                     exp.Command, exp.Copy, exp.Pragma, exp.Attach, exp.Detach, exp.LoadData, exp.Grant, exp.Revoke,
                                     exp.Analyze, exp.Comment, exp.Into)


@dataclass(frozen=True, slots=True)
class Outcome:
    """The answer of one statement: its columns (None: a command, no rows), rows, the command tag and the notices."""
    fields: tuple[Field, ...] | None
    rows: tuple[tuple[Any, ...], ...] = ()
    tag: str = "SELECT 0"
    notices: tuple[Notice, ...] = ()
    empty: bool = False                # an empty statement


class Failed(Exception):
    def __init__(self, notice: Notice):
        super().__init__(notice.message)
        self.notice = notice


class Responder:
    """Answers the statements of every connection over one engine and its model's table. A database other than DuckDB
    runs one statement at a time (its connection is not shared between threads); DuckDB a cursor per statement."""

    def __init__(self, engine: Engine, table: Table, defaults: dict[str, Any] | None = None, limits: Limits | None = None):
        self.engine, self.table, self.defaults, self.limits = engine, table, dict(defaults or {}), limits or Limits()
        self.lock = threading.Lock() if engine.dialect.name != "duckdb" else None
        self.renewing = threading.Lock()

    def answer(self, sql: str, params: list[Any], state: State, describe: bool = False) -> Outcome:
        try:
            return self._answer(sql, params, state, describe)
        except (Refused, CatalogError) as e:
            raise Failed(e.notice) from e
        except QueryError as e:
            raise Failed(Notice(SQLSTATE.get(e.code, "22023"), f"{e.code}: {e}", hint=f"did you mean {e.suggestion}?" if e.suggestion else "")) from e
        except Failed:
            raise
        except OverflowError as e:          # a date of the statement, or one counted from it, past the year 9999 or before the year 1
            raise Failed(Notice("22008", f"date out of range: {e} (the years 1 to 9999)")) from e
        except RecursionError as e:         # PostgreSQL's own answer to an expression nested too deep (stack depth limit exceeded)
            raise Failed(Notice("54001", "statement too complex: an expression nested too deep (parentheses, NOT, AND and OR inside one another)")) from e
        except Exception as e:
            raise Failed(Notice("XX000", f"{type(e).__name__}: {e}")) from e

    def _answer(self, sql: str, params: list[Any], state: State, describe: bool) -> Outcome:
        text = _strip(sql)
        if not text:
            return Outcome(None, empty=True)
        word = text.split(None, 1)[0].upper().rstrip(";")
        if state.tx == "E" and word not in ("ROLLBACK", "COMMIT", "END", "ABORT"):
            raise Failed(Notice("25P02", "current transaction is aborted, commands ignored until end of transaction block"))
        if describe and word in COMMANDS:            # asked for its columns, it is not run: it has none
            return Outcome(None)
        if word in ("BEGIN", "START", "COMMIT", "END", "ROLLBACK", "ABORT", "SAVEPOINT", "RELEASE"):
            return Outcome(None, tag=transaction(word, text, state))
        if word in COMMANDS:
            tag, said = command(word, text, state, self.engine.model.timezone or "UTC")
            return Outcome(None, tag=tag, notices=said)
        state.session.day = DATA if self.defaults.get(AS_OF) == DATA else asked_on(self.engine.model, self.defaults).isoformat()
        if word == "SHOW":
            return _show(text, state)
        if word == "EXPLAIN":
            return self._explain(re.sub(r"(?is)^explain\s+(\([^)]*\)\s*|(analyze|verbose)\s+)*", "", text), params, state)
        if word not in ("SELECT", "WITH", "VALUES", "TABLE", "("):
            raise Failed(Notice("25006", f"the endpoint only reads: {word} is not answered", hint="ask with SELECT"))
        tree = _bind(_parse(text), params)
        if written := next((n for n in tree.walk() if isinstance(n, WRITES)), None):
            what = "SELECT INTO" if isinstance(written, exp.Into) else type(written).__name__.upper()
            raise Failed(Notice("25006", f"the endpoint only reads: {what} is not answered", hint="ask with SELECT"))
        model, catalog = self._sources(tree)
        if model and catalog:
            raise Failed(Notice("0A000", "a query reads the model's table or the catalog (pg_catalog, information_schema), not both"))
        if not model:
            catalog_ = self._catalog(state)
            fields, rows = catalog_.run(tree)
            return Outcome(tuple(fields), tuple(rows), f"SELECT {len(rows)}", catalog_.notices)
        p = plan(tree, self.table, self.engine.model.calendar, describe)
        if describe:
            return Outcome(p.fields)
        with self.renewing, self.lock or contextlib.nullcontext():          # an endpoint lives for days: the profile of tables written to is read again
            self.engine = self.engine.renewed()
        rows, notices = self._evaluate(p, state)
        return Outcome(p.fields, tuple(rows), f"SELECT {len(rows)}", tuple(notices))

    def _catalog(self, state: State) -> Catalog:
        if state.catalog is None:
            zone = self.engine.model.timezone or "UTC"
            state.catalog = Catalog([self.table], state.session, self.limits, lambda name, value, local: state.give(name, value, local, zone))
        return state.catalog

    def _sources(self, tree: exp.Expr) -> tuple[bool, bool]:
        """Whether the statement reads the model's table, the catalog; a relation that is neither is an error."""
        ctes = {c.alias_or_name for c in tree.find_all(exp.CTE)}
        model = catalog = False
        for t in tree.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier) or t.name in ctes:
                continue
            if is_catalog(t):
                catalog = True
            elif t.name == self.table.name and t.db.lower() in ("", "public"):
                model = True
            else:
                name = f"{t.db}.{t.name}" if t.db else t.name
                raise Failed(Notice("42P01", f'relation "{name}" does not exist', hint=f'the model\'s table is "{self.table.name}" in schema public'))
        return model, catalog

    def _request(self, request: dict[str, Any], state: State) -> dict[str, Any]:
        """The request with the server's defaults, and the day the connection set in place of theirs."""
        out = {**self.defaults, **({AS_OF: day} if (day := state.session.settings.get(AS_OF)) else {}), **request}
        if "filters" in self.defaults and "filters" in request:       # a dimension or an `or` may be in both: all of either hold
            out["filters"] = {**plain_filters(self.defaults["filters"]), "and": [*([x] if (x := joined_filters(self.defaults["filters"])) else []), request["filters"]]}
        return out

    def _asked(self, p: Plan, state: State, ask: Callable[[dict[str, Any]], Any]) -> tuple[dict[str, Any], Any]:
        """The request of a plan and what `ask` gives for it: cut to its first rows by the engine, unless the server's own defaults order or cut the
        answers, or the engine refuses the cut one; the rows are cut here then, and an error is of the request as the client wrote it."""
        if p.top is not None and not self.defaults.keys() & {"sort", "limit", "totals", "subtotals", "others", "candidates"}:
            with contextlib.suppress(QueryError):
                return (cut := self._request(p.top, state)), ask(cut)
        request = self._request(p.request or {}, state)
        return request, ask(request)

    def _evaluate(self, p: Plan, state: State) -> tuple[list[tuple[Any, ...]], list[Notice]]:
        """The rows of a plan, in the order of its fields, with the notes of the engine's answer as notices."""
        notices: list[Notice] = []
        if p.inner is not None:
            rows, notices = self._evaluate(p.inner, state)
            names = [f.name for f in p.inner.fields]
            if p.over is not None:
                names, rows = list(p.sources), p.over.rows(rows)
            notices += p.notices
        elif p.parts:
            answers = [self._evaluate(part, state) for part in p.parts]
            names, rows = list(p.sources), [tuple(v for part, _ in answers for v in part[0])]
            notices = list(dict.fromkeys(n for _, said in answers for n in said))
        elif p.values_of is not None:
            values = self._run(lambda: self.engine.values(p.values_of or "", None, MAX_VALUES))
            names, rows = [p.values_of], [(v,) for v, _ in values]
            if len(values) == MAX_VALUES:
                notices.append(Notice("01000", f"ROWS_CUT: only the {MAX_VALUES} most frequent values of {p.values_of}", severity="NOTICE"))
        elif p.request is None:
            names, rows = list(p.sources), []
        else:
            _, result = self._asked(p, state, lambda request: self._run(lambda: self.engine.run(request)))
            names, rows = list(result.columns), [tuple(r) for r in result.rows]
            notices += [Notice("01000", f"{getattr(n, 'code', 'NOTE')}: {n}", severity="NOTICE") for n in result.notes]
        return _shape(p, names, rows), notices

    def _run(self, fn: Any) -> Any:
        if self.lock is None:
            return fn()
        with self.lock:
            return fn()

    def _explain(self, text: str, params: list[Any], state: State) -> Outcome:
        """EXPLAIN of a SELECT over the model: the request it becomes and the engine's one statement."""
        tree = _bind(_parse(text), params)
        model, _ = self._sources(tree)
        if not model:
            raise Failed(Notice("0A000", "EXPLAIN is answered for a SELECT over the model's table"))
        p = plan(tree, self.table, self.engine.model.calendar)
        lines: list[str] = []
        for leaf in _leaves(p):
            if leaf.values_of:
                lines.append(f"the values of {leaf.values_of}")
            elif leaf.request is None:
                lines.append("no rows")
            else:
                request, c = self._asked(leaf, state, self.engine.compile)
                lines += [f"request: {json.dumps(request, ensure_ascii=False, default=str)}", *c.sql.splitlines(), *(f"note {getattr(n, 'code', '')}: {n}" for n in c.notes)]
        return Outcome((Field("QUERY PLAN", TEXT),), tuple((line,) for line in lines), f"EXPLAIN {len(lines)}")


def _leaves(p: Plan) -> list[Plan]:
    """The plans that ask the engine, those of a SELECT over a SELECT inside it."""
    if p.parts:
        return [x for part in p.parts for x in _leaves(part)]
    return _leaves(p.inner) if p.inner is not None else [p]


def _shape(p: Plan, names: list[str], rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """ORDER BY on the answer's columns (also those not shown), then the shown columns, DISTINCT, OFFSET and LIMIT."""
    if not rows:
        return []
    for o in reversed(p.order):                  # stable sorts, the last key first
        i = names.index(o.source)
        present = sorted((r for r in rows if r[i] is not None), key=lambda r: r[i], reverse=o.desc)
        empty = [r for r in rows if r[i] is None]
        rows = empty + present if o.nulls_first else present + empty
    idx = [names.index(s) for s in p.sources]
    out = [tuple(r[i] for i in idx) for r in rows]
    if p.distinct:
        out = list(dict.fromkeys(out))
    end = None if p.limit is None else p.offset + p.limit
    return out[p.offset:end]


def _strip(sql: str) -> str:
    """The statement without leading comments and the closing semicolon."""
    s = sql.strip()
    while True:
        if s.startswith("--"):
            s = s.split("\n", 1)[1].strip() if "\n" in s else ""
        elif s.startswith("/*") and "*/" in s:
            s = s.split("*/", 1)[1].strip()
        else:
            break
    return s.rstrip().rstrip(";").rstrip()


def _parse(text: str) -> exp.Expr:
    try:
        trees = [t for t in sqlglot.parse(text, read="postgres") if t is not None]
    except (ParseError, SqlglotError) as e:
        raise Failed(Notice("42601", f"syntax error: {str(e).splitlines()[0]}")) from e
    if len(trees) != 1:
        raise Failed(Notice("42601", "one statement at a time"))
    return trees[0]


def _bind(tree: exp.Expr, params: list[Any]) -> exp.Expr:
    """The statement with each $n replaced by the literal of its bound value."""
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Literal) and not node.this.is_string:
            n = int(node.this.this)
            if not 1 <= n <= len(params):
                raise Failed(Notice("08P01", f"there is no parameter ${n}"))
            return _literal(params[n - 1])
        return node
    return tree.transform(put) if params or any(isinstance(n, exp.Parameter) for n in tree.walk()) else tree


def _literal(v: Any) -> exp.Expr:
    if v is None:
        return exp.Null()
    if isinstance(v, bool):
        return exp.Boolean(this=v)
    if isinstance(v, (int, float)):
        return exp.Literal.number(repr(v)) if v >= 0 else exp.Neg(this=exp.Literal.number(repr(-v)))
    if isinstance(v, dt.datetime):
        return exp.cast(exp.Literal.string(v.isoformat(sep=" ")), "TIMESTAMP")
    if isinstance(v, dt.date):
        return exp.cast(exp.Literal.string(v.isoformat()), "DATE")
    return exp.Literal.string(str(v))


def _show(text: str, state: State) -> Outcome:
    name = " ".join(re.sub(r"(?is)^show\s+", "", text).replace('"', "").lower().split())
    s = state.session.shown()
    if name == "all":
        return Outcome((Field("name", TEXT), Field("setting", TEXT), Field("description", TEXT)),
                       tuple((k, v, "") for k, v in sorted(s.items())), f"SHOW {len(s)}")
    name = SPELLED.get(name, name)
    if name not in s:
        raise Failed(Notice("42704", f'unrecognized configuration parameter "{name}"'))
    return Outcome((Field(name, TEXT),), ((s[name],),), "SHOW")
