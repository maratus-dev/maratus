"""Points for a chart (`chart: {"width": 800}` in a request; docs/design/sketches.md): of the rows of each line, those that
draw it on that many pixel columns. M4 (Jugel, Jerzak, Hackenbroich and Markl 2014): the first, the last, the smallest and the
largest row of each pixel column; the line between them covers the pixels the whole line covers. What a request may ask and what
its answer says; the statement is chart_points.py's."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .errors import Conflict, QueryError
from .notes import Note
from .request_keys import Key
from .request_query import CHART_ROWS

MAX_WIDTH = 10_000             # pixel columns: more than any screen has
CHART_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["width"], "properties": {"width": {"type": "integer", "minimum": 1, "maximum": MAX_WIDTH}},
                "description": "the answer as the points of a line chart whose plot is `width` pixels wide: along the one key of a date in `by` (day, hour, ...), "
                               "of each line (a combination of the other keys) and pixel column the first and last rows and those with the smallest and the largest "
                               "value of each measure, at most 4 rows a measure: the picture is the same as from every row. The column chart_rows says how many rows "
                               "the answer has; every value is a value of a row, nothing is averaged. Not with `limit`"}


def parse_chart(body: Mapping[str, Any], keys: Sequence[Key], names: Sequence[str]) -> int | None:
    """The width of the plot in pixels, or None without `chart`. `keys`: the keys of `by`; `names`: the columns the request names."""
    spec = body.get("chart")
    if spec is None:
        return None
    width = spec.get("width") if isinstance(spec, Mapping) and set(spec) == {"width"} else None
    if isinstance(width, bool) or not isinstance(width, int) or not 0 < width <= MAX_WIDTH:
        raise QueryError(f'chart: expected {{"width": 800}}, the width of the plot in pixels, a whole number from 1 to {MAX_WIDTH}')
    if given := next((k for k in ("limit", "candidates", "sort_groups") if body.get(k)), None):
        raise Conflict("chart, sort_groups: the rows of a chart are points of lines, not groups" if given == "sort_groups" else
                       f"chart, {given}: a line with its rows cut is another line: `chart` keeps the rows it needs itself; choose the lines by a filter")
    along_of(keys)
    if CHART_ROWS in names:
        raise QueryError(f"chart: the column {CHART_ROWS!r} of its answer is a requested name too")
    return width


def along_of(keys: Sequence[Key]) -> int:
    """The position in `by` of the key a chart's lines go along, the one key of a date or a clock; refused without it or with several."""
    dated = [j for j, k in enumerate(keys) if k.kind in ("date", "clock")]
    if not dated:
        raise QueryError("chart: a line goes along time: `by` needs one key of a date (day, week, hour, ...)")
    if len(dated) > 1:
        raise Conflict(f"chart: a line goes along one key of a date, not {' and '.join(keys[j].name for j in dated)}: leave the finest of them in `by`")
    return dated[0]


def chart_note(width: int, rows: int | None = None, kept: int | None = None) -> Note:
    """What the answer's rows are: compiled, where to read how many there were; run, how many."""
    how = (f"of each line and pixel column (`chart`, {width} wide) the first and the last row and those with the smallest and the largest value of each "
           f"measure: a line chart of that width is the same as from every row; do not add up or average these rows")
    if rows is None or kept is None:
        return Note("CHART_POINTS", f"the rows are the points of a line chart: {how}; the column {CHART_ROWS} says how many rows the answer has")
    if kept == rows:
        return Note("CHART_POINTS", f"the answer's {rows:,} rows are all here: no more than `chart` ({width} pixels wide) needs")
    return Note("CHART_POINTS", f"{kept:,} rows stand for {rows:,}: {how}")


def counted(notes: Sequence[str], width: int, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> tuple[str, ...]:
    """The notes of an answer run, CHART_POINTS with its counts."""
    if CHART_ROWS not in columns:
        return tuple(notes)
    whole = int(rows[0][list(columns).index(CHART_ROWS)]) if rows else 0
    return tuple(chart_note(width, whole, len(rows)) if getattr(n, "code", None) == "CHART_POINTS" else n for n in notes)
