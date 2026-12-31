"""The answer to a query: rows plus what is needed to read them."""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .console import every_character, written
from .notes import CODES, as_dict
from .request import CHART_ROWS, FEW, FRACTION, HIGH, LOW

EMPTY = "—"
TYPES = ("date", "timestamp", "number", "string", "boolean", "null")
MAX_FORMATS = 200                    # labels of a workbook, each a number format of its own: Excel keeps between 200 and 250
META = "maratus"          # the key of the notes in the metadata of an Arrow table or a Parquet file


def answer_schema() -> dict[str, Any]:
    """JSON Schema (2020-12) of `Result.to_dict()`, the same for every model; `sql` is added by the MCP server and the
    HTTP example. With the request schema it gives a client its types (json-schema-to-typescript, quicktype)."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Answer",
        "type": "object",
        "additionalProperties": False,
        "required": ["columns", "rows", "notes"],
        "properties": {
            "columns": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["name", "role", "type"], "properties": {
                    "name": {"type": "string", "description": "a dimension of `by`, a measure as requested, <measure>__low or <measure>__high, "
                                                              "is_few_sampled, sample_fraction, is_forecast, is_other, is_estimate, is_total or is_total_<dimension>; in a difference "
                                                              "(engine.difference), step and part (keys) and value (the measure); in a split (engine.mix_rate), "
                                                              "start, end, share_start, share_end, volume, mix, rate, part; in a search "
                                                              "(engine.drivers), dimension (a key), groups, volume, mix, rate, top, top_lift, explained"},
                    "role": {"enum": ["key", "measure", "interval", "few_sampled", "sample_fraction", "forecast", "total", "other", "estimate", "chart_rows"],
                             "description": "key: a column of `by`; interval: in an answer from a sample, an end of a measure's 95 % interval "
                                            "(<measure>__low, <measure>__high; empty where it has none); few_sampled: in an answer from a sample, the flag of the rows "
                                            "where a measure's cell holds too few sampled entities for its interval to be trusted (is_few_sampled: fewer than 30, "
                                            "or fewer than 25 times the squared skewness of their totals; empty where no measure has the sample's interval); "
                                            "sample_fraction: the fraction of the entities an error target (`sample.error`) needed and read; "
                                            "total: the flag of the totals row (is_total) "
                                            "or of the rows where a dimension is rolled up (is_total_<dimension>); other: the flag of the merged small groups; "
                                            "forecast: the flag of the rows whose forecasts are estimates (is_forecast); "
                                            "estimate: the flag of the cells of the triangle not lived, where projected(x) is an estimate (is_estimate)"},
                    "type": {"enum": list(TYPES), "description": "dates and timestamps are ISO text; null: every value is empty; a number key may "
                                                                 "be the text -Infinity (the bin below the first edge of `bins`)"},
                    "labels": {"type": "array", "items": {
                        "type": "object", "additionalProperties": False, "required": ["value", "label"], "properties": {
                            "value": {"type": ["number", "string"]}, "label": {"type": "string"}}},
                               "description": "how people read the values of a key: a bracket of days of life, keyed by its first day, "
                                              "1 -> \"1-6\", 30 -> \"30+\" (a step of life of the model's own), a bin, 500 -> \"500-999\", "
                                              "a fiscal or retail period, 2026-02-01 -> \"FY2027-Q1\"; the rows keep the value"}}}},
            "rows": {"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "boolean", "null"]}},
                     "description": "one value per column, in the order of `columns`"},
            "notes": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["code", "text"], "properties": {
                    "code": {"enum": list(CODES), "description": "stable: a program branches on it"},
                    "text": {"type": "string", "description": "for people; may change between versions"}}},
                      "description": "what the numbers cannot show: a measure empty or less than it seems, and why"},
            "dates": {"type": "object", "additionalProperties": False, "required": ["as_of", "period", "cohort"], "properties": {
                "as_of": {"type": "string", "description": "the last complete day the answer counts"},
                "period": {"type": ["array", "null"], "items": {"type": "string"}, "description": "from and to; a relative period resolved"},
                "cohort": {"type": ["array", "null"], "items": {"type": "string"}, "description": "from and to; a relative period resolved"},
                "entity": {"type": "string", "description": "the entity the request picked: whose lives, cohorts, trims and values are counted (only when the request names one)"},
                "anchor": {"type": "string", "description": "the anchor the request chose: the day each entity's life starts (only when the request names one)"},
                "known_as_of": {"type": "string", "description": "the moment (UTC) whose loaded rows the answer reads (only when the request names one)"}},
                      "description": "the dates the answer counted"},
            "snapshot": {"type": "integer", "minimum": 0,
                         "description": "the snapshot of the data the answer was computed at (DuckLake time travel), when the request gave one"},
            "sql": {"type": "string", "description": "the statement that was run"},
        },
    }


@dataclass(frozen=True, slots=True)
class Result:
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    notes: tuple[str, ...] = ()
    sql: str = ""
    keys: tuple[str, ...] = ()          # the columns of the breakdown
    request: Any = None                 # the request as it was given, when it was a mapping
    dates: dict[str, Any] | None = None  # as_of, period and cohort the answer counted (a relative period resolved)
    snapshot: int | None = None         # the snapshot of the data the answer was computed at, when the request gave one
    flags: tuple[str, ...] = ()         # the columns that mark total rows: is_total_<dimension> (subtotals), is_total
    labels: dict[str, tuple[tuple[Any, str], ...]] | None = None   # a key column -> (key, label): a bracket of days of life 1 reads "1-6"

    def to_dict(self) -> dict[str, Any]:
        """The answer as plain JSON data: columns with their role (key, measure, total) and type (date, timestamp, number,
        string, boolean; null when every value is empty), rows as lists (dates as ISO text, NaN as null; a key of minus
        infinity, the bin below the first edge, as the text "-Infinity", as protobuf's JSON mapping writes it), the notes."""
        keyed = [c in self.keys for c in self.columns]
        rows = [[_plain(v, k) for v, k in zip(r, keyed)] for r in self.rows]
        flags = self.flags or (("is_total",) if self.columns and self.columns[-1] == "is_total" else ())
        sampled = isinstance(self.request, dict) and (self.request.get("sample") is not None or any(self.request.get(k) not in (None, False) for k in ("intervals", "approximate")))
        ranges = {f"{c}{end}" for c in self.columns for end in (LOW, HIGH)} if sampled else set()
        few = isinstance(self.request, dict) and self.request.get("sample") is not None

        charted = isinstance(self.request, dict) and self.request.get("chart") is not None       # its column stands before the flags of the total rows

        def role(j: int, c: str) -> str:
            return ("key" if c in self.keys else "chart_rows" if c == CHART_ROWS and charted else "total" if c in flags and j >= len(self.columns) - len(flags)
                    else "other" if c == "is_other" and j >= len(self.columns) - len(flags) - 2 - charted
                    else "forecast" if c == "is_forecast" and j >= len(self.columns) - len(flags) - 3 - charted
                    else "estimate" if c == "is_estimate" and j >= len(self.columns) - len(flags) - 1 - charted
                    else "interval" if c in ranges else "few_sampled" if c == FEW and few else "sample_fraction" if c == FRACTION and few else "measure")
        labels = self.labels or {}
        columns = [{"name": c, "role": role(j, c), "type": _type([r[j] for r in self.rows]),
                    **({"labels": [{"value": _plain(k, key=True), "label": t} for k, t in labels[c]]} if c in labels and c in self.keys else {})}
                   for j, c in enumerate(self.columns)]
        out: dict[str, Any] = {"columns": columns, "rows": rows, "notes": [as_dict(n) for n in self.notes]}
        if self.dates is not None:
            out["dates"] = {k: _plain(v) if not isinstance(v, tuple) else [_plain(x) for x in v] for k, v in self.dates.items()}
        if self.snapshot is not None:
            out["snapshot"] = self.snapshot
        return out

    def json(self, **kwargs: Any) -> str:
        """to_dict() as JSON text (keyword arguments go to json.dumps)."""
        return json.dumps(self.to_dict(), ensure_ascii=False, **kwargs)

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.dicts())

    def dicts(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, row)) for row in self.rows]

    def df(self) -> Any:
        """pandas.DataFrame (pandas must be installed); the notes, keys and SQL in `attrs["maratus"]`."""
        import pandas as pd
        frame = pd.DataFrame(list(self.rows), columns=list(self.columns))
        frame.attrs[META] = {"notes": [as_dict(n) for n in self.notes], "keys": list(self.keys), "sql": self.sql}
        return frame

    def pl(self) -> Any:
        """polars.DataFrame (polars must be installed). polars has no place for notes: they stay here, in `notes`."""
        import polars as pl
        return pl.DataFrame(list(self.rows), schema=list(self.columns), orient="row")

    def arrow(self) -> Any:
        """pyarrow.Table (pyarrow must be installed). The notes, the key columns and the SQL travel with it, as JSON
        under the key `maratus` of the schema metadata, the way pandas keeps its own."""
        import pyarrow as pa
        table = pa.table({c: pa.array([r[j] for r in self.rows]) for j, c in enumerate(self.columns)})
        meta = {"notes": [as_dict(n) for n in self.notes], "keys": list(self.keys), "sql": self.sql,
                **({"snapshot": self.snapshot} if self.snapshot is not None else {}),
                **({"labels": {c: [[_plain(k, key=True), t] for k, t in lab] for c, lab in self.labels.items()}} if self.labels else {})}
        return table.replace_schema_metadata({META: json.dumps(meta, ensure_ascii=False)})

    def to_xlsx(self, path: Any) -> None:
        """The answer as an Excel workbook (pip install "maratus[excel]"): the sheet `answer` with dates as
        dates and numbers as numbers, the header frozen and a filter on it, the total rows in bold; the sheet `notes`
        with the notes, the request and the SQL, so that a file sent on still says what its numbers cannot show. A key
        with labels (a bracket of days of life) keeps its number in the cell and shows the label through the cell's
        number format: 1 reads "1-6", 1 February 2026 "2026-02-01 FY2027-Q1", and sorting and filtering still go by the number (Excel keeps some 200 formats of a
        workbook's own: with more labels than MAX_FORMATS the cells show the keys)."""
        try:
            import xlsxwriter
        except ModuleNotFoundError as e:
            raise ModuleNotFoundError(f'.xlsx needs xlsxwriter: pip install "maratus[excel]" ({e})') from e
        with xlsxwriter.Workbook(path, {"remove_timezone": True}) as wb:
            fmt = {(kind, bold): wb.add_format({"bold": bold, **({"num_format": kind} if kind else {})})
                   for kind in ("", "yyyy-mm-dd", "yyyy-mm-dd hh:mm:ss") for bold in (False, True)}
            sheet = wb.add_worksheet("answer")
            for j, c in enumerate(self.columns):
                sheet.write_string(0, j, c, fmt["", True])
                sheet.set_column(j, j, max(10, min(40, len(c) + 2)))
            flags = len(self.flags) or int(bool(self.columns) and self.columns[-1] == "is_total")
            labels = {j: dict(self.labels[c]) for j, c in enumerate(self.columns) if self.labels and c in self.labels and c in self.keys}
            if len({text for named in labels.values() for text in named.values()}) > MAX_FORMATS:
                labels = {}
            shown: dict[tuple[str, bool], Any] = {}         # a number format that is the label itself, as text: "1-6"
            for i, row in enumerate(self.rows, start=1):
                bold = any(v is True for v in row[len(row) - flags:]) if flags else False
                for j, v in enumerate(row):
                    if j in labels and (text := labels[j].get(v)) is not None:
                        key = (text, bold)
                        if key not in shown:
                            shown[key] = wb.add_format({"bold": bold, "num_format": ("yyyy-mm-dd " if isinstance(v, dt.date) else "") + '"' + text.replace('"', '""') + '"'})
                        if isinstance(v, dt.date):          # a period of the calendar: its first day, then its name
                            sheet.write_datetime(i, j, v, shown[key])
                        elif math.isinf(v):       # the bin below the first edge: a cell holds no infinity, so its label as text
                            _write_cell(sheet, i, j, text, fmt, bold)
                        else:
                            sheet.write_number(i, j, float(v) if isinstance(v, Decimal) else v, shown[key])
                        continue
                    _write_cell(sheet, i, j, v, fmt, bold)
            sheet.freeze_panes(1, 0)
            if self.columns:
                sheet.autofilter(0, 0, len(self.rows), len(self.columns) - 1)
            notes = wb.add_worksheet("notes")
            notes.set_column(0, 0, 120)
            lines = [("notes", True), *((n, False) for n in self.notes or ("none",)), ("", False)]
            if self.request is not None:
                lines += [("request", True), (json.dumps(self.request, ensure_ascii=False, default=str), False), ("", False)]
            lines += [("sql", True), *((line, False) for line in self.sql.splitlines())]
            for i, (text, bold) in enumerate(lines):
                notes.write_string(i, 0, text[:32767], fmt["", bold])  # a cell holds at most 32 767 characters

    def to_parquet(self, path: Any) -> None:
        """The answer as a Parquet file, its notes in the file's metadata (see arrow())."""
        import pyarrow.parquet as pq
        pq.write_table(self.arrow(), path)

    def _cells(self, digits: int, max_rows: int | None, empty: str = EMPTY) -> tuple[list[list[str]], list[bool], int]:
        rows = self.rows if max_rows is None else self.rows[:max_rows]
        numeric = [all(isinstance(r[j], (int, float, Decimal)) or r[j] is None for r in rows) and any(r[j] is not None for r in rows)
                   for j in range(len(self.columns))]
        labels = [dict(self.labels[c]) if self.labels and c in self.labels and c in self.keys else {} for c in self.columns]
        def read(j: int, v: Any) -> str:
            text, cell = labels[j].get(v) if labels[j] else None, empty if v is None else _cell(v, digits)
            return cell if text is None else f"{cell} {text}" if isinstance(v, dt.date) else text        # a period is told by its first day, and named
        return [[read(j, v) for j, v in enumerate(r)] for r in rows], numeric, len(self.rows) - len(rows)

    def text(self, digits: int = 2, max_rows: int | None = 50) -> str:
        """The rows as an aligned text table; numbers are rounded for reading only."""
        return self.text_for(None, digits, max_rows)

    def text_for(self, stream: Any, digits: int = 2, max_rows: int | None = 50) -> str:
        """`text` as a stream can write it (console.py): in an encoding that is not Unicode, a character it lacks is its escape, and an empty value is `-`,
        since a dash of a code page is another letter to whoever reads the file as UTF-8."""
        plain = not every_character(stream)
        cells, numeric, hidden = self._cells(digits, max_rows, "-" if plain else EMPTY)
        cells, columns = [[written(v, stream) for v in r] for r in cells], [written(c, stream) for c in self.columns]
        widths = [max(len(c), *(len(r[j]) for r in cells)) if cells else len(c) for j, c in enumerate(columns)]
        def line(r: list[str]) -> str:
            return "  ".join(v.rjust(w) if num else v.ljust(w) for v, w, num in zip(r, widths, numeric)).rstrip()
        out = [line(columns), "  ".join("-" * w for w in widths), *(line(r) for r in cells)]
        if hidden:
            out.append(f"{'...' if plain else '…'} {hidden} more rows")
        out.extend(written(f"note: {n}", stream) for n in self.notes)
        return "\n".join(out)

    def show(self, digits: int = 2, max_rows: int | None = 50) -> None:
        """Print the answer as a table (`text`); whatever the encoding of stdout, it is printed."""
        print(self.text_for(sys.stdout, digits, max_rows))

    def __str__(self) -> str:
        return self.text()

    def _repr_html_(self) -> str:
        """Rendering in Jupyter."""
        cells, numeric, hidden = self._cells(2, 50)
        def td(v: str, num: bool) -> str:
            return f'<td style="text-align:{"right" if num else "left"}">{html.escape(v)}</td>'
        head = "".join(f"<th>{html.escape(c)}</th>" for c in self.columns)
        body = "".join("<tr>" + "".join(td(v, num) for v, num in zip(r, numeric)) + "</tr>" for r in cells)
        tail = (f"<p>… {hidden} more rows</p>" if hidden else "") + "".join(f"<p>note: {html.escape(n)}</p>" for n in self.notes)
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>{tail}"


def _write_cell(sheet: Any, i: int, j: int, v: Any, fmt: dict[tuple[str, bool], Any], bold: bool) -> None:
    if isinstance(v, Decimal):
        v = float(v)
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        sheet.write_blank(i, j, None, fmt["", bold])
    elif isinstance(v, bool):
        sheet.write_boolean(i, j, v, fmt["", bold])
    elif isinstance(v, dt.datetime):
        sheet.write_datetime(i, j, v, fmt["yyyy-mm-dd hh:mm:ss", bold])
    elif isinstance(v, dt.date):
        sheet.write_datetime(i, j, v, fmt["yyyy-mm-dd", bold])
    elif isinstance(v, (int, float)):
        sheet.write_number(i, j, v, fmt["", bold])
    else:
        sheet.write_string(i, j, str(v)[:32767], fmt["", bold])


def _plain(v: Any, key: bool = False) -> Any:
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float) and math.isinf(v) and key:      # JSON has no infinity: a key keeps it apart from an empty one
        return "-Infinity" if v < 0 else "Infinity"
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


def _type(values: list[Any]) -> str:
    """The JSON type of a column from its values."""
    kinds = set()
    for v in values:
        if v is None:
            continue
        kinds.add("boolean" if isinstance(v, bool) else "timestamp" if isinstance(v, dt.datetime) else "date" if isinstance(v, dt.date)
                  else "number" if isinstance(v, (int, float, Decimal)) else "string")
    return kinds.pop() if len(kinds) == 1 else "null" if not kinds else "string"


def _cell(v: Any, digits: int) -> str:
    if v is None:
        return EMPTY
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (float, Decimal)):      # a DECIMAL sum (a marketplace, a bank) with separators, as a DOUBLE one
        return f"{v:,.{digits}f}"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return printable(str(v))


ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def printable(text: str) -> str:
    """A text of the data as one line of a table: a character that is not printable (a line break, a control, a
    right-to-left override, a zero-width space: Python's str.isprintable) written as its escape, as DuckDB's and
    psql's tables show a line break, so that a value cannot start a line of its own (a "note: ..." under the rows)
    or turn the text around it."""
    if text.isprintable():
        return text
    return "".join(c if c.isprintable() else ESCAPES.get(c) or (f"\\x{ord(c):02x}" if ord(c) < 0x100 else f"\\u{ord(c):04x}" if ord(c) < 0x10000
                                                                   else f"\\U{ord(c):08x}") for c in text)
