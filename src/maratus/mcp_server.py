"""An MCP server over one model: an AI assistant lists what can be asked, reads what a measure means and runs requests.

    pip install "maratus[mcp]"
    python -m maratus mcp model.yaml shop.duckdb          # stdio, for Claude Desktop, Claude Code and others

The assistant never writes SQL: it sends a request (`catalog` tells how one is written), the engine checks it against
the model and writes the one statement. Five tools: catalog, values, query, rows, why. What they give is chosen for a reader who pays for each character: names
first and the rest when asked for, the SQL only when asked for. Every tool only reads. One tool takes SQL, and only when the server is started
with `--allow-sql`: `difference_sql`, a query someone else wrote (a dashboard's), read through the allow-list of
drafts/parse.py into a request and compared to the model's number (docs/design/difference.md, "Stage 3": the risk).
"""
from __future__ import annotations

import datetime as dt
import functools
import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from . import Engine, QueryError, Result, as_dict
from .errors import Conflict, UnknownKey
from .limits import capped
from .mcp_words import INSTRUCTIONS, SQL_INSTRUCTIONS, lean, next_step, spoken
from .model import ModelError
from .model.private import names_one, said_names, without_names
from .so_far import period_not_over
from .topics import TopicName
from .why import Ask
from .why import why as explained


def server(engine: Engine, max_rows: int = 1000, refused: str | Path | None = None, allow_sql: bool = False) -> Any:
    """The MCP server (mcp 2.x MCPServer) of the engine's model. An answer holds at most `max_rows` rows, with a note.
    `allow_sql`: register `difference_sql`, the one tool that takes SQL (off by default; docs/design/difference.md says the risk).
    `refused`: a JSON Lines file every refused call is appended to (the time, the tool, its input, the error's code, text,
    suggestion and alternatives), and every answer with a measure empty in every row (its note's code and text): what
    people asked that the model could not answer, for its owner. The engine keeps no state; this
    file is the server's, and only when asked for."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError  # its text reaches the assistant; any other error is hidden
        from mcp.types import CallToolResult, TextContent, ToolAnnotations
        from pydantic_core import to_json  # mcp needs pydantic
    except ModuleNotFoundError as e:
        raise ModuleNotFoundError(f'the MCP server needs the mcp package, version 2 or later: pip install "maratus[mcp]" ({e})') from e

    class Lean(MCPServer[Any]):
        """The package's server, with the schemas of its tools cut to what an assistant reads."""

        async def list_tools(self) -> list[Any]:
            return [t.model_copy(update={"input_schema": lean(t.input_schema)}) for t in await super().list_tools()]

    s = Lean(name=f"measures: {engine.model.name}", instructions=INSTRUCTIONS + (SQL_INSTRUCTIONS if allow_sql else ""))
    lock = threading.Lock()

    def log(tool: str, given: dict[str, Any], code: str, error: str, suggestion: str | None, alternatives: list[dict[str, Any]]) -> None:
        if refused is not None:
            line = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "tool": tool, "input": given,
                    "code": code, "error": error, "suggestion": suggestion, "alternatives": alternatives}
            with lock, open(refused, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")

    def refuse(tool: str, given: dict[str, Any], e: QueryError) -> ToolError:
        """The error of a refused call, with the next step: for a request (query), its nearest alternatives as a JSON line; else where to read how it is written."""
        near = [a.as_dict() for a in e.alternatives_to(given["request"])] if tool == "query" else []   # not the capped copy
        log(tool, given, e.code, str(e), e.suggestion, near)
        after = f"\nalternatives: {json.dumps(near, ensure_ascii=False, default=str)}" if near else f"\nnext: {step}" if (step := next_step(e, given.get("request"))) else ""
        return ToolError(f"{e.code}: {without_names(spoken(str(e), own), private, json.dumps(given, ensure_ascii=False, default=str))}{after}")

    own, private = {*engine.model.measures, *engine.model.dimensions}, said_names(engine.model)          # the private columns the engine's words may name

    def said(n: Any) -> dict[str, str]:
        note = as_dict(n)
        return {**note, "text": without_names(spoken(note["text"], own), private)}

    def statement(sql: str) -> tuple[str | None, list[dict[str, str]]]:
        """The statement as it is shown, None with a note where it reads a private column: an assistant is not told its name."""
        if names_one(sql, private):
            return None, [{"code": "PRIVATE", "text": "the statement is not shown: it counts or joins by a column the model keeps private"}]
        return sql, []

    def shown(result: Result, sql: bool) -> dict[str, Any]:
        """An answer: its columns, rows, notes and dates, and the statement when it is asked for (a search of drivers holds one for each dimension: 186,000 characters)."""
        text, unsaid = statement(result.sql) if sql else (None, [])
        return result.to_dict() | {"notes": [*(said(n) for n in result.notes), *unsaid]} | ({"sql": text} if sql else {})

    def emptied(tool: str, request: dict[str, Any], notes: list[dict[str, str]]) -> dict[str, Any]:
        """For an answer with a measure empty in every row (its notes say why): the nearest requests that have it."""
        if not any(n["code"] in ("NO_LINK", "AFTER_AS_OF") for n in notes):
            return {}
        found = engine.nearest(request)
        if not found.refused:
            return {}
        near = [a.as_dict() for a in found.alternatives]
        for r in found.refused:
            log(tool, {"request": request}, r.code, r.text, None, near)
        return {"alternatives": near}

    read = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    def tool(answer: Callable[..., Any]) -> Callable[..., Any]:
        """A tool that only reads. Its answer is JSON on one line: the package writes a dict with indents, and the assistant
        reads (and its user pays for) every space: they were two thirds of the schema of a request."""
        @functools.wraps(answer)
        def compact(*args: Any, **given: Any) -> Any:
            nonlocal engine
            with lock:                  # a server lives for days: once the tables were written to, their profile is read again (EngineCore.renewed)
                engine = engine.renewed()
            try:
                out = answer(*args, **given)
            except (ToolError, ModelError):
                raise
            except Exception as e:              # the database's: its words may hold the data's, so they go to the server's log
                logging.getLogger(__name__).exception("%s: the statement failed", answer.__name__)
                raise ToolError(f"DATABASE_ERROR: the database did not run the statement ({type(e).__name__}): the request is written right, so do not send it again as it is; "
                                "leave out its rarest key, or tell the user") from e
            if isinstance(out, str):
                return out
            text = to_json(out, fallback=str).decode()
            return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=json.loads(text))
        s.tool(annotations=read)(compact)
        return answer

    passed: list[dict[str, bool]] = []          # the controls' outcomes on this database, run once, when the examples are first asked for

    @tool
    def catalog(search: str | None = None, names: list[str] | None = None, topic: TopicName | Literal["examples"] | None = None) -> dict[str, Any]:
        """What can be asked. Without arguments: the measures, dimensions and modifiers, a line each, how a request is written, and the topics that tell the rest of it: read it
        first, once. One of: `search`, the names whose words hold this text ("refund"); `names`, all about these: how a measure is counted, what it can be broken down by, what a
        reference with modifiers counts (["arpu@D7@no_whales", "country"]); `topic`, the keys and functions of one subject, of the overview's `topics`
        (with "examples", `search` keeps those that contain it)."""
        given = {k: v for k, v in (("search", search), ("names", names), ("topic", topic)) if v is not None}
        try:
            if topic == "examples" and names is None:
                return _examples(search)
            if len(given) > 1:
                raise Conflict(f"catalog: {' and '.join(given)}: one at a time (`search` goes with the topic examples alone)")
            if search is not None:
                return engine.find(search)
            if names is not None:
                return engine.details(names)
            return engine.overview() if topic is None or topic == "examples" else engine.topic(topic)
        except QueryError as e:
            raise refuse("catalog", given, e) from e

    def _examples(search: str | None) -> dict[str, Any]:
        with lock:
            if not passed:
                passed.append({o.name: o.ok for o in engine.reconcile().outcomes})
        found, notes = engine.examples(search=search, passed=passed[0])
        return {"examples": found, "notes": notes}

    @tool
    def values(dimension: str, search: str | None = None, limit: int = 50) -> dict[str, Any]:
        """Values of a dimension as written in the data, the most frequent first, with the number of rows of its table;
        `search` keeps those that contain the text, case aside (search "germ" before filtering on a country)."""
        try:
            rows = engine.values(dimension, search, limit)
        except QueryError as e:
            raise refuse("values", {"dimension": dimension, "search": search, "limit": limit}, e) from e
        return {"dimension": dimension, "values": [{"value": v, "rows": n} for v, n in rows], "complete": len(rows) < limit}

    @tool
    def query(request: dict[str, Any], run: bool = True, sql: bool = False) -> dict[str, Any]:
        """Run a request, e.g. {"measures": ["revenue", "arpu@D7"], "by": ["cohort_month"], "as_of": "2026-03-31"}. The answer: columns (name, role, type), rows, notes, dates.
        `sql`: the statement too. `run` false: the statement, its notes and the keys it relies on being unique, and nothing is run."""
        given = {"request": request} | ({} if run else {"run": False})
        try:
            if beside := [k for k in ("sql", "run") if k in request]:
                raise UnknownKey(f"query: {beside[0]} stands beside `request`, not in it")
            if not run:
                return _compiled(request)
            result = engine.run(capped(request, max_rows))
        except QueryError as e:
            raise refuse("query", given, e) from e
        out = shown(result, sql)
        if (so_far := period_not_over(engine.model, request, out)) is not None:
            out["notes"].insert(0, so_far)
        if len(out["rows"]) > max_rows:
            marks = [k for k, c in enumerate(out["columns"]) if c["name"] == "is_total"]
            totals = [r for r in out["rows"][max_rows:] if any(r[k] is True for k in marks)]         # the last row, and often the one asked for
            out["notes"].append({"code": "ROWS_CUT", "text": f"only the first {max_rows} rows: narrow the request, or use sort and limit"
                                                             + ("; the last row, is_total, is of the whole answer, not of the rows left" if totals else "")})
            out["rows"] = [*out["rows"][:max_rows], *totals]
        return out | emptied("query", request, out["notes"])

    def _compiled(request: dict[str, Any]) -> dict[str, Any]:
        c = engine.compile(request)
        text, unsaid = statement(c.sql)
        notes = [*(said(n) for n in c.notes), *unsaid]
        return {"sql": text, "columns": list(c.columns), "notes": notes, **({"relies_on_unique": [without_names(x, private) for x in c.assumes]} if c.assumes else {}),
                "dates": {"as_of": str(c.as_of), "period": c.period and [str(d) for d in c.period], "cohort": c.cohort and [str(d) for d in c.cohort],
                          **({"entity": c.entity} if c.entity else {}), **({"anchor": c.anchor} if c.anchor else {})}} | emptied("query", request, notes)

    @tool
    def rows(request: dict[str, Any], cell: dict[str, Any] | None = None, measure: str | None = None, columns: list[str] | None = None, limit: int = 20,
             end: dict[str, Any] | None = None, sql: bool = False) -> dict[str, Any]:
        """The rows of the data behind one cell of a request's answer, as the measure counts them (its filters, life window,
        trim): `cell` is the row of the answer, its keys of `by` with their values ({"country": "DE", "month": "2026-02-01"});
        a key left out is added up. `measure`: one of the request (the first by default); `columns`: dimensions to show on
        each row (the measure's `drill` list in the model when absent; an empty list asks for none). Each row: the entity, the date, those dimensions and the measure's value on it.
        With `end`, a second request, each of one measure that is a sum or a count: the rows one of the two counts and the other does not, with the difference of the definitions that
        leaves each out (`left_out_by`); the end's rows less the request's add up to the difference."""
        given = {"request": request, "cell": cell, "measure": measure, "columns": columns, "limit": limit} | ({"end": end} if end is not None else {})
        try:
            if end is None:
                return shown(engine.rows(request, cell or {}, measure, columns, limit), sql)
            if measure is not None:
                raise Conflict("rows: with `end` each request names its one measure: leave `measure` out")
            return shown(engine.difference_rows(request, end, cell, columns or (), limit), sql)
        except QueryError as e:
            raise refuse("rows", given, e) from e

    @tool
    def why(ask: Ask, request: dict[str, Any], dimension: str | list[str] | None = None, dimensions: list[str | list[str]] | None = None, end: dict[str, Any] | None = None,
            sent: str | None = None, shift: list[Any] | None = None, volume: str | None = None, split: Literal["formula", "mix"] | None = None, limit: int | None = None,
            depth: int | None = None, branches: int | None = None, sql: bool = False) -> dict[str, Any]:
        """Why a number changed, or why two differ. `request` names one measure and its `period`, compared with the span just before (`shift`: [-1, "year"] for another). `ask`:
        "dimensions": which dimensions explain the change, ranked, those within the noise left out: start here for a ratio (aov, a conversion) or a sum with `volume`, what it is a
        rate of ("orders"); `dimensions` narrows the search (every one of the model by default; a pair in the list is one candidate).
        "groups": the groups of `dimension` whose change is largest, with their share of the whole's: start here for a sum or a count (`limit`, 10).
        "mix": the change split by the groups of `dimension` (or a pair of them) into mix (their shares moved) and rate (their own value moved), parts that add up to it.
        "tree": the change split by its best dimension, the groups that carry it split again, `depth` levels (2), `branches` groups a node (2). Slow on big data.
        "definitions": two requests that give two numbers (`request` and `end`, or `request` with two measures): the difference as one part for each difference of their definitions
        (a modifier, a filter, the period), parts that add up; `split`: "formula" (by the terms of the measure's formula) or "mix" (of the totals row, by the dimension of `by`).
        `sent`, the moment a number was reported ("2026-04-02T09:30"): compared are that number as known then and now (late rows); with "groups" (`dimension` optional; day: the days
        the late rows were for) or "dimensions"."""
        others = {"dimension": dimension, "dimensions": dimensions, "end": end, "sent": sent, "shift": shift, "volume": volume, "split": split, "limit": limit, "depth": depth, "branches": branches}
        try:
            return shown(explained(engine, ask, request, others), sql)
        except QueryError as e:
            raise refuse("why", {"ask": ask, "request": request, **{k: v for k, v in others.items() if v is not None}}, e) from e

    if allow_sql:            # the one tool that takes SQL, off unless asked for (docs/design/difference.md, the risk)
        @tool
        def difference_sql(sql: str, request: dict[str, Any] | None = None, dialect: str = "duckdb") -> dict[str, Any]:
            """Why a query from another tool gives another number than the model: `sql`, the user's query as they gave it (one
            SELECT over tables by name: joins on equal columns, WHERE, GROUP BY, aggregates; `dialect`, the SQL it is written in: duckdb,
            snowflake, postgres, ...); `request`, the model's request for the same number (one measure, the same `by`), e.g.
            {"measures": ["revenue@paid"], "by": ["month"], "period": "last 3 months"}; without it, the query against its own
            reading. Per row: the query's number (step 0), the query to its reading (what it counts otherwise, in words), one part
            per difference of the reading from the request, the model's number. The note DIFFERENCE_OUTSIDE gives the reading."""
            given = {"sql": sql, "request": request, "dialect": dialect}
            try:
                result = engine.difference_sql(sql, request, dialect=dialect, extended=False)   # the narrow reader: docs/design/difference.md, the risk
            except QueryError as e:
                raise refuse("difference_sql", given, e) from e
            out = shown(result, True)
            if len(out["rows"]) > max_rows:
                out["notes"].append({"code": "ROWS_CUT", "text": f"only the first {max_rows} rows: narrow the query's period or its keys"})
                out["rows"] = out["rows"][:max_rows]
            return out

    return s
