"""Reading a model's YAML: mappings and the keys each section takes, names, steps of life and their labels, and where a key is in the file."""
from __future__ import annotations

import datetime as dt
import difflib
import itertools
import math
import re
from pathlib import Path
from typing import Any

import yaml

from ..formula import FormulaError, columns_in, dimensions_of, reads_as_of
from ..renamed import key_now
from .calendars import MONTHS, PATTERNS, PLAIN, WEEKDAYS, Calendar, Retail
from .joined import ALONE, JOINED
from .objects import AroundRequest, Axis, Bins, Counting, EvenBins, FixedDates, ModelError
from .plain_names import instead
from .quantile_bins import load_quantiles
from .refs import AXIS_UNIT_OF, AXIS_UNITS, BRACKET, COUNTED_OF, GRAIN_OF, IDENT, LIFE_GRAINS, MAX_LIFE_DAYS, AxisUnit, Step, Within, calendar_name, life_grain


def _ident(value: Any, what: str) -> str:
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise ModelError(f"{what}: expected a plain name, got {value!r}{instead(value, what)}")
    return value


def _key_column(value: Any, what: str) -> str:
    """A column of a fact's table that tells whose its rows are, or in braces a dimension of a table they join (`entity: "{person}"`, model/joined.py)."""
    if isinstance(value, str) and (m := ALONE.fullmatch(value.strip())) is not None:
        return f"{JOINED}{m[1]}"
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise ModelError(f"{what}: expected a plain name, or a {{dimension}} of a table the rows join, got {value!r}{instead(value, what)}")
    return value


def _allowed(d: str, spec: Any, where: str) -> Any:
    """A filter modifier's values, read as a request's filters: a list, or `in`, `not`, `between`, `empty`."""
    from ..allowed import _allowed as allowed  # here: the compiler imports this module
    from ..errors import QueryError
    try:
        return allowed(d, spec, where)
    except QueryError as e:
        raise ModelError(str(e)) from None


def _mapping(value: Any, what: str, keys: tuple[str, ...] | None = None, hint: str = "") -> dict[str, Any]:
    """A mapping, or {} for none. With `keys`, a key outside them is refused: a typo or a key in the wrong place would
    otherwise be dropped silently and change the numbers (`filters` written on a measure filters nothing)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ModelError(f"{what}: expected a mapping")
    for k in value if keys is not None else ():
        if keys is not None and k not in keys:
            if now := key_now(next((s for s, taken in MODEL_KEYS.items() if taken is keys), ""), str(k)):
                raise ModelError(f"{what}: {now}")
            close = difflib.get_close_matches(str(k), keys, n=1)
            cut = "" if close or IDENT.fullmatch(str(k)) else ": a value with a comma in {...} is cut there, write it in quotes"
            raise ModelError(f"{what}: unknown key {k!r}" + (f", did you mean {close[0]}?" if close else "")
                             + f" (it takes {', '.join(keys)}){hint}{cut}")
    return value


MODEL_KEYS = {                     # every key a model reads, by section: any other key is refused (docs/reference.md)
    "model": ("extends", "map", "except", "name", "as_of_lag", "min_group", "tables", "entity", "entities", "facts", "dimensions", "measures", "funnels", "modifiers", "controls", "saved",
              "rollups", "samples", "parameters", "calendar", "watermark", "timezone", "experiments", "units"),
    "sample": ("fraction", "facts", "whole", "description"),
    "unit": ("round",),
    "sample whole": ("measure", "above_quantile", "above_value"),
    "experiment": ("table", "entity", "variant", "exposed", "control", "split", "where", "ends", "cuped", "sequential", "loaded_at", "description"),
    "calendar": ("week_start", "fiscal_year_start", "retail", "year_named"),
    "retail calendar": ("weeks", "year_end", "week_start", "year_ends"),
    "table": ("key", "bridge", "table", "source", "hierarchy", "joins", "columns", "zoned", "zone", "missing", "private", "orphans", "groups", "union", "sql"),
    "table groups": ("of", "per", "columns", "where", "order"),
    "table groups column": ("agg", "expr", "where", "skip_empty"),
    "table union": ("column", "columns", "parts"),
    "table union part": ("table", "columns", "where"),
    "table bridge": ("column", "weight"),
    "table hierarchy": ("parent", "closure", "node", "ancestor", "distance", "max_levels"),
    "entity": ("table", "key", "anchor", "anchors", "joins", "steps", "axes", "present", "hash"),
    "axis": ("since", "units"),
    "fact": ("table", "date", "dates", "from", "to", "last_day", "until_next", "open", "latest_end", "observed_from", "time", "entity", "entities", "joins", "needs_period",
             "previous", "next", "previous_per", "ties", "row_number", "pairs", "counters", "watermark", "loaded_at", "freshness", "changes", "unlinked", "grain", "gaps", "ahead", "not_null", "versions", "stored_totals", "needs_one", "sessions", "sample_by", "survey", "caveat"),
    "fact neighbour": ("expr", "where", "skip_empty"),
    "fact row number": ("per", "where"),
    "fact pair": ("agg", "expr", "where"),
    "fact sessions": ("pause", "per", "where", "cut"),
    "fact versions": ("version", "per", "lines", "values", "default"),
    "fact stored total": ("values", "default"),
    "fact survey": ("weight", "replicates", "method", "factor", "waves"),
    "fact counter": ("of", "reset"),
    "fact changes": ("of", "key", "value", "where", "pick"),
    "freshness": ("warn_after", "error_after"),
    "freshness limit": ("count", "period"),
    "dimension": ("table", "expr", "bins", "labels", "type", "longest", "description", "caveat", "synonyms", "examples", "values"),
    "dimension of a state": ("fact", "table", "expr", "agg", "type", "per", "before", "description", "caveat", "synonyms", "examples", "values"),
    "dimension from a measure": ("measure", "per", "peers", "agg", "bins", "labels", "description", "caveat", "synonyms", "period"),
    "first or last value": ("fact", "take", "table", "expr", "where", "ties", "type", "description", "caveat", "synonyms", "examples", "values", "period"),
    "dimension of facts": ("facts", "type", "description", "caveat", "synonyms", "examples", "values"),
    "dimension over dimensions": ("expr", "type", "description", "caveat", "synonyms", "examples", "values"),
    "parameter": ("of", "default", "values", "description"),
    "base measure": ("fact", "date", "via", "agg", "expr", "where", "life", "read", "at", "merge_overlaps", "ended_by", "one_entity_per_value", "never_negative", "kind", "unit", "round", "drill", "description", "caveat", "guard", "volume", "synonyms", "questions"),
    "derived measure": ("expr", "round", "drill", "description", "caveat", "guard", "volume", "synonyms", "questions"),
    "nested measure": ("agg", "of", "per", "round", "drill", "description", "caveat", "guard", "volume", "synonyms", "questions"),
    "filter modifier": ("filters", "where", "description"),
    "trim modifier": ("trim", "description"),
    "trim": ("measure", "drop_above", "drop_below", "drop_largest", "per", "unranked"),
    "cap modifier": ("cap", "description"),
    "cap": ("measure", "quantile", "per"),
    "funnel": ("fact", "per", "within", "steps", "order", "exclude", "times", "hold", "description"),
    "funnel exclusion": ("where", "between"),
    "funnel time": ("agg", "from", "to", "unit"),
    "control": ("request", "sql", "expect", "tolerance", "source", "description"),
    "saved request": ("request", "as", "description", "dates"),
    "rollup": ("measures", "dimensions", "grain", "cohort", "table", "description", "partition"),
}
NO_FILTER = ("; a measure takes no `filters`: put them in a modifier (modifiers: {completed: {filters: {status: completed}}}) "
             "and name revenue@completed, or give the measure a `where`")


def _quantile(value: Any, what: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1:
        raise ModelError(f"{what}: expected a number between 0 and 1")
    return float(value)


def _steps(value: Any) -> dict[str, int | tuple[tuple[int, int | None], ...]]:
    """The entity's own steps of life: `life_fortnight: 14` (steps of 14 days, numbered 0, 1, ... as life_week) or
    `life_bracket: [0, 1-6, 7-29, 30+]` (brackets of days of life, each named by its first day; days in none are left out)."""
    out: dict[str, int | tuple[tuple[int, int | None], ...]] = {}
    for name, v in _mapping(value, "entity: steps").items():
        what = f"entity: steps: {name}"
        _ident(name, "entity: steps")
        if not name.startswith("life_") or name == "life_":
            raise ModelError(f"{what}: a step of life is named life_<something> (life_fortnight), as life_week")
        if life_grain(name):
            size = f"{LIFE_GRAINS[name[5:]]} days a step" if name[5:] in LIFE_GRAINS else "periods of the calendar"
            raise ModelError(f"{what}: built in ({size}); give the step another name")
        if isinstance(v, int) and not isinstance(v, bool):
            if not 1 <= v <= MAX_LIFE_DAYS:
                raise ModelError(f"{what}: a step has from 1 to {MAX_LIFE_DAYS} days")
            out[name] = v
            continue
        if not isinstance(v, list) or not v:
            raise ModelError(f"{what}: expected the days in a step (14) or a list of brackets of days of life ([0, 1-6, 7-29, 30+])")
        brackets: list[tuple[int, int | None]] = []
        for k, b in enumerate(v):
            m = BRACKET.fullmatch(str(b).replace(" ", "")) if isinstance(b, (int, str)) and not isinstance(b, bool) else None
            if m is None:
                raise ModelError(f"{what}: {b!r} is not a bracket of days of life: a day (0), days a-b (1-6), or a day and every later one (30+)")
            first, last = int(m[1]), None if m[3] else int(m[2] or m[1])
            if last is not None and last < first:
                raise ModelError(f"{what}: {b}: the first day of life comes after the last")
            if last is None and k != len(v) - 1:
                raise ModelError(f"{what}: {b}: only the last bracket is open (30+)")
            if brackets and first <= (brackets[-1][1] or 0):
                raise ModelError(f"{what}: {b}: brackets go up and do not overlap (each starts after the one before ends)")
            brackets.append((first, last))
        out[name] = tuple(brackets)
    return out


DEFAULT_AXIS_UNITS: tuple[AxisUnit, ...] = ("day", "week")


def _axes(value: Any, anchors: dict[str, str]) -> dict[str, Axis]:
    """The entity's second time axes: `course: {since: course_start, units: [day, week]}` (or `course: course_start`):
    the keys course_day, course_week of `by`, whole units from the entity's `since` (a column or SQL of the entity table,
    or a name of `anchors`), floored."""
    out: dict[str, Axis] = {}
    for name, v in _mapping(value, "entity: axes").items():
        what = f"entity: axes: {name}"
        _ident(name, "entity: axes")
        spec = {"since": v} if isinstance(v, str) else _mapping(v, what, MODEL_KEYS["axis"])
        since = spec.get("since")
        if not isinstance(since, str) or not since.strip():
            raise ModelError(f"{what}: `since` is the entity's date or time the axis counts from: a column or SQL of the entity table (since: course_start)")
        since = anchors.get(since, since)
        try:
            if dimensions_of(since) or reads_as_of(since) or not columns_in(since):
                raise ModelError(f"{what}: since: {since!r} reads no column of the entity table ({{dimension}} is not read here)")
        except FormulaError as e:
            raise ModelError(f"{what}: since: {e}") from None
        units = spec.get("units", list(DEFAULT_AXIS_UNITS))
        if not isinstance(units, list) or not units or any(u not in AXIS_UNIT_OF for u in units) or len(set(units)) < len(units):
            raise ModelError(f"{what}: units: a list of {', '.join(AXIS_UNITS)} (each once), e.g. [day, week]")
        axis = Axis(name, since.strip(), tuple(AXIS_UNIT_OF[u] for u in units))
        for u in axis.units:
            if calendar_name(axis.key(u)):
                raise ModelError(f"{what}: {axis.key(u)} is a calendar dimension or a step of life already; give the axis another name")
        out[name] = axis
    return out


def step_last(spec: int | tuple[tuple[int, int | None], ...], step: int) -> int:
    """The last day of life of a step: the step k of n days is the days n k to n k + n - 1; of a bracket, its last day (an open
    one: its first, as DAY30+)."""
    if isinstance(spec, int):
        return step * spec + spec - 1
    return next(a if b is None else b for a, b in spec if a == step)


def bracket_label(first: int, last: int | None) -> str:
    """How people read a bracket of days of life: 0, 1-6, 30+ (as written in the model)."""
    return f"{first}+" if last is None else str(first) if last == first else f"{first}-{last}"


def step_labels(spec: Step) -> tuple[tuple[int, str], ...]:
    """(key, label) of every bracket of a step of life: (1, "1-6"), the key being the bracket's first day; none for a
    step of n days or of the calendar, whose key (the second fortnight) needs no label."""
    return tuple((a, bracket_label(a, b)) for a, b in spec) if isinstance(spec, tuple) else ()


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _bins(value: Any, what: str, measured: bool = False) -> Bins:
    """Edges of bins, ascending: [0, 1, 100, 500] makes the bins from 0 below 1, from 1 below 100, ... and 500 or more;
    or bins of one width, {width: 50} (every multiple of 50 an edge) or {width: 50, from: 25} (25, 75, ...; below 25 the
    bin below the first edge); of a dimension from a measure (`measured`), by the quantiles of its values: {quantiles: 4}."""
    if value is None:
        return ()
    if isinstance(value, dict) and "quantiles" in value:
        if not measured:
            raise ModelError(f"{what}: quantiles are of a value per entity (or `per` a dimension): put the column in a measure (need: {{fact: schools, agg: max, "
                             "expr: need}) and the bins on a dimension from it ({measure: need, bins: {quantiles: 4}})")
        return load_quantiles(value, what)
    if isinstance(value, dict):
        if set(value) - {"width", "from"} or not _number(value.get("width")) or value["width"] <= 0 or not _number(value.get("from", 0)):
            raise ModelError(f"{what}: bins of one width take `width` (a number above 0) and maybe `from` (the first edge): "
                             "{width: 50} or {width: 50, from: 25}")
        return EvenBins(value["width"], value.get("from"))
    if (not isinstance(value, list) or not value or not all(_number(b) for b in value)
            or any(a >= b for a, b in itertools.pairwise(value))):
        raise ModelError(f"{what}: expected numbers in ascending order, the lower edge of each bin: [0, 1, 100, 500], "
                         "or bins of one width: {width: 50}" + (", or by quantiles: {quantiles: 4}" if measured else ""))
    return tuple(value)


MAX_AROUND = 9999       # units a period around the request's may reach before or after it (as a shift's)


def _counted(value: Any, name: str) -> Counting:
    """The rows a dimension from a measure counts (a first or last value is one of): `as_of` (every row up to as_of, the default), `request` (the rows of
    the request's period, as a Tableau FIXED expression under a date filter in context), dates of its own
    ([1999-01-01, 2001-12-31]), or whole units around the request's period ({unit: year, from: -2, to: 0}); always up to as_of."""
    what = f"dimension {name}: period"
    match value:
        case "as_of" | "request":
            return COUNTED_OF[value]
        case [first, last]:
            try:
                a, b = (d if isinstance(d, dt.date) and not isinstance(d, dt.datetime) else dt.date.fromisoformat(str(d)) for d in (first, last))
            except ValueError:
                raise ModelError(f"{what}: expected two dates, the first and the last day counted ([1999-01-01, 2001-12-31]), got {value!r}") from None
            if a > b:
                raise ModelError(f"{what}: the first day {a} is after the last {b}")
            return FixedDates(a, b)
        case {"unit": str(unit), "from": int(start), "to": int(end)} if len(value) == 3 and unit in GRAIN_OF and not isinstance(start, bool) and not isinstance(end, bool):
            if start > end or max(abs(start), abs(end)) > MAX_AROUND:
                raise ModelError(f"{what}: `from` ({start}) is after `to` ({end}), or one is beyond {MAX_AROUND} {unit}s from the request's period")
            return AroundRequest(GRAIN_OF[unit], start, end)
        case _:
            raise ModelError(f"{what}: expected as_of (every row up to as_of, the default), request (the rows of the request's period), "
                             f"two dates of its own ([1999-01-01, 2001-12-31]) or whole units around the request's period "
                             f"({{unit: year, from: -2, to: 0}}: the request's year and the two before; unit one of {', '.join(GRAIN_OF)}), got {value!r}")


WITHIN = re.compile(r"([1-9]\d{0,4}) (minute|hour|day)s?")
WITHIN_OF: dict[str, Within] = {"minute": "minute", "hour": "hour", "day": "day"}


SECTIONS = {"measure": "measures", "dimension": "dimensions", "fact": "facts", "modifier": "modifiers", "funnel": "funnels",
            "control": "controls", "saved": "saved", "table": "tables", "rollup": "rollups", "sample": "samples",
            "parameter": "parameters", "experiment": "experiments", "unit": "units"}


def _at(e: ModelError, path: str | Path, line: int | None) -> ModelError:
    out = ModelError(f"{path}:{line}: {e}" if line else f"{path}: {e}")
    out.line, out.path = line, str(path)
    return out


def _line(text: str, message: str) -> int | None:
    """The line of the thing an error names: `measure revenue: guard: ...` (or `funnel f: within is required`) -> the
    line of that key under `revenue` under `measures`; the line of `revenue` when the next word is no key of it."""
    return _found(text, message)[0]


def _found(text: str, message: str) -> tuple[int | None, int]:
    """(the line, how many keys of the path down to it the file has): _line, and how close the file came."""
    parts = message.split(": ")
    kind, _, name = parts[0].partition(" ")
    path = [SECTIONS[kind], name] if kind in SECTIONS and name else [parts[0]] if parts[0] in MODEL_KEYS["model"] else None
    try:
        node = yaml.compose(text) if path else None
    except yaml.YAMLError:
        return None, 0
    line = None
    keys = [*(path or []), *(p.split(" ")[0] for p in parts[1:2])]
    for depth, key in enumerate(keys):
        found = next(((k, v) for k, v in node.value if k.value == key), None) if isinstance(node, yaml.MappingNode) else None
        if found is None:
            return (line, depth) if depth >= len(path or []) else (None, 0)
        line, node = found[0].start_mark.line + 1, found[1]
    return line, len(keys)


def _locate(layers: list[Any], message: str) -> tuple[str, int | None]:
    """The file and line of what an error names, in a model made of several files (bases first): the file that writes
    the deepest part of it (the key named, not only its entry), the extending one when both do."""
    best: tuple[int | None, int] = (None, 0)
    where = layers[-1].path
    for layer in reversed(layers):
        line, depth = _found(layer.text, message)
        if line is not None and depth > best[1]:
            best, where = (line, depth), layer.path
    return where, best[0]


def _weekday(value: Any, what: str) -> int:
    if not isinstance(value, str) or value.lower() not in WEEKDAYS:
        raise ModelError(f"{what}: a day of the week, one of {', '.join(WEEKDAYS)}")
    return WEEKDAYS.index(value.lower())


def _month(value: Any, what: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 12:
        return value
    if isinstance(value, str) and value.lower() in MONTHS:
        return MONTHS.index(value.lower()) + 1
    raise ModelError(f"{what}: a month, its name (april) or its number (4)")


def _calendar(raw: Any) -> Calendar:
    """`calendar:` of a model: week_start, fiscal_year_start, retail."""
    if raw is None:
        return PLAIN
    v = _mapping(raw, "calendar", MODEL_KEYS["calendar"])
    week = _weekday(v["week_start"], "calendar: week_start") if v.get("week_start") is not None else 0
    fiscal = _month(v["fiscal_year_start"], "calendar: fiscal_year_start") if v.get("fiscal_year_start") is not None else None
    retail = None
    if v.get("retail") is not None:
        r = _mapping(v["retail"], "calendar: retail", MODEL_KEYS["retail calendar"])
        weeks = r.get("weeks", "4-5-4")
        if str(weeks) not in PATTERNS:
            raise ModelError(f"calendar: retail: weeks: the weeks of the three months of a quarter, one of {', '.join(PATTERNS)}")
        ends = r.get("year_ends", "nearest")
        if ends not in ("last", "nearest"):
            raise ModelError("calendar: retail: year_ends: last (the year ends on the last week's end in year_end) or nearest (on the "
                             "one nearest the end of year_end)")
        retail = Retail(PATTERNS[str(weeks)], _month(r.get("year_end", "january"), "calendar: retail: year_end"),
                        _weekday(r.get("week_start", "sunday"), "calendar: retail: week_start"), "last" if ends == "last" else "nearest")
    named = v.get("year_named")
    if named not in (None, "end", "start"):
        raise ModelError("calendar: year_named: end (a year is named by the calendar year it ends in: FY2026 ends in 2026) or start (by the one it starts in)")
    if named is not None and fiscal is None and retail is None:
        raise ModelError("calendar: year_named names the years of `fiscal_year_start` or `retail`, and the calendar has neither")
    return Calendar(week, fiscal, retail, None if named is None else "end" if named == "end" else "start")
