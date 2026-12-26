"""A query log as entries: the text of each statement, with its author, time, id and weight when the log has them.

Read from JSON lines, a JSON array or CSV (the field names of Snowflake's QUERY_HISTORY, BigQuery's
INFORMATION_SCHEMA.JOBS, PostgreSQL's pg_stat_statements and ClickHouse's system.query_log, case ignored), or from a
plain .sql file of statements separated by `;`, a comment `-- author: NAME` before a statement naming its author.
Failed queries are skipped with the reason; the texts are data, never run here.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import TokenType

TEXT = ("query_text", "query", "sql", "statement", "text")
AUTHOR = ("user_name", "user_email", "user", "usename", "rolname", "author", "userid", "username")
TIME = ("start_time", "creation_time", "event_time", "query_start", "time", "timestamp")
ID = ("query_id", "job_id", "queryid", "id")
WEIGHT = ("calls", "count", "executions")
AUTHOR_COMMENT = re.compile(r"^\s*--\s*(?:author|user)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


class LogError(ValueError):
    """A log that cannot be read at all (not a file of queries); single bad entries are skipped instead."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One statement of the log: `n` its place (1, 2, ...), the fields the log has, None where it has not."""
    n: int
    text: str
    author: str | None = None
    time: str | None = None
    id: str | None = None
    weight: int = 1


@dataclass(frozen=True, slots=True)
class Skipped:
    n: int
    reason: str


def read_log(source: str | Path | Iterable[Mapping[str, Any] | str]) -> tuple[list[Entry], list[Skipped]]:
    """The entries of a log file (.jsonl, .ndjson, .json, .csv, .sql), or of a list of texts or mappings already read."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as e:
            raise LogError(f"cannot read the log {path}: {e}") from e
        suffix = path.suffix.lower()
        if suffix == ".sql":
            return _entries(_sql_file(text))
        if suffix == ".csv":
            return _entries(list(csv.DictReader(io.StringIO(text))))
        if suffix == ".json":
            try:
                data = json.loads(text)
            except ValueError as e:
                raise LogError(f"{path}: not JSON: {e}") from e
            if not isinstance(data, list):
                raise LogError(f"{path}: a JSON log is a list of objects, one per query")
            return _entries(data)
        if suffix in (".jsonl", ".ndjson"):
            return _entries(_json_lines(text, path))
        raise LogError(f"{path}: a log is .jsonl, .ndjson, .json, .csv or .sql")
    return _entries(list(source))


def _json_lines(text: str, path: Path) -> list[Any]:
    out: list[Any] = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError as e:
                raise LogError(f"{path}:{i}: not JSON: {e}") from e
    return out


def _sql_file(text: str) -> list[dict[str, Any]]:
    """Statements of a .sql file, split at the `;` that end them (sqlglot's tokens: not one inside a string or a
    comment), each with the author named by the last `-- author:` comment before it."""
    out: list[dict[str, Any]] = []
    try:
        tokens = sqlglot.tokenize(text)
    except SqlglotError as e:
        raise LogError(f"the .sql log cannot be split into statements: {e}") from e
    start, author = 0, None
    for t in tokens:
        if t.token_type == TokenType.SEMICOLON:
            out.append(_piece(text[start:t.end + 1], author))
            author = out[-1]["author"]
            start = t.end + 1
    if text[start:].strip():
        out.append(_piece(text[start:], author))
    return [p for p in out if p["query"].strip().rstrip(";").strip()]


def _piece(text: str, author: str | None) -> dict[str, Any]:
    named = AUTHOR_COMMENT.findall(text)
    return {"query": text.strip(), "author": named[-1] if named else author}


def _entries(rows: list[Any]) -> tuple[list[Entry], list[Skipped]]:
    entries: list[Entry] = []
    skipped: list[Skipped] = []
    for n, row in enumerate(rows, 1):
        if isinstance(row, str):
            row = {"query": row}
        if not isinstance(row, Mapping):
            skipped.append(Skipped(n, "not an object with the query's text"))
            continue
        fields = {str(k).lower(): v for k, v in row.items()}
        text = _first(fields, TEXT)
        if not text or not text.strip():
            skipped.append(Skipped(n, f"no text of a query (a field {', '.join(TEXT)})"))
            continue
        if failed := _failed(fields):
            skipped.append(Skipped(n, failed))
            continue
        entries.append(Entry(n, text.strip(), _first(fields, AUTHOR), _first(fields, TIME), _first(fields, ID), _weight(fields)))
    return entries, skipped


def _first(fields: dict[str, Any], names: tuple[str, ...]) -> str | None:
    for name in names:
        v = fields.get(name)
        if v is not None and str(v).strip():
            return str(v).strip()
    return None


def _weight(fields: dict[str, Any]) -> int:
    v = _first(fields, WEIGHT)
    try:
        return max(1, int(float(v))) if v is not None else 1
    except ValueError:
        return 1


def _failed(fields: dict[str, Any]) -> str | None:
    """Why the log says the query failed (Snowflake's execution_status, BigQuery's state and error_result, ClickHouse's
    type and exception_code, an error_code), None when it did not say so."""
    status = str(fields.get("execution_status") or "").upper()
    if status and status not in ("SUCCESS", "SUCCEEDED"):
        return f"failed in the log (execution_status {status})"
    if fields.get("error_result") not in (None, "", {}):
        return "failed in the log (error_result)"
    kind = str(fields.get("type") or "")
    if kind.lower().startswith("exception"):
        return f"failed in the log (type {kind})"
    for name in ("error_code", "exception_code"):
        code = fields.get(name)
        if code not in (None, "", 0, "0"):
            return f"failed in the log ({name} {code})"
    return None
