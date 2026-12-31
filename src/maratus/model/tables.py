"""Tables and how rows reach one another: joins, routes, anchors, dimensions of a state, facts of intervals."""
from __future__ import annotations

import datetime as dt
import difflib
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any

from ..formula import (
    FormulaError,
    dimensions_of,
    field_of,
    fill,
    parse_reference,
    qualify,
    reads_as_of,
    requalify,
    tables_in,
)
from ..renamed import value_now
from .joined import through
from .keys import MODEL_KEYS, _ident, _mapping
from .last_day import check_one_day
from .objects import DAY, DAY_READS, UNLINKED, Dimension, Entity, Fact, Freshness, Hop, Model, ModelError, Orphans, Unlinked
from .reached import fills_empty, reached_by
from .refs import ENDED_BY, ON, STATES, EndedBy, Read


def _bridge(name: str, value: Any) -> tuple[str, str | None]:
    """`bridge: product_id` or `bridge: {column: product_id, weight: share}`: the column a row of a fact joins by, and
    the column that holds its share when the bridge is weighted (None: every row of the bridge counts once)."""
    what = f"table {name}: bridge"
    if isinstance(value, dict):
        spec = _mapping(value, what, MODEL_KEYS["table bridge"])
        if spec.get("column") is None:
            raise ModelError(f"{what}: give `column`, the column of {name} a row of the fact joins by (product_id)")
        column = _ident(spec["column"], f"{what}: column")
        weight = None if spec.get("weight") is None else _ident(spec["weight"], f"{what}: weight")
        return column, weight
    return _ident(value, what), None


def _joins(value: Any, tables: dict[str, str | None], what: str) -> dict[str, str]:
    joins = {_ident(t, f"{what}: joins"): _ident(c, f"{what}: joins.{t}") for t, c in _mapping(value, f"{what}: joins").items()}
    for t in joins:
        if tables.get(t) is None:
            raise ModelError(f"{what}: joins table {t}, which has no key in `tables`")
    return joins


def _anchors(e: dict[str, Any]) -> dict[str, str]:
    """`entity.anchors`: name -> a date column of the entity table, one name per column."""
    anchors = {_ident(n, "entity: anchors"): _ident(c, f"entity: anchors.{n}") for n, c in _mapping(e.get("anchors"), "entity: anchors").items()}
    seen: dict[str, str] = {}
    for n, c in anchors.items():
        if c in seen:
            raise ModelError(f"entity: anchors {seen[c]} and {n} are the same column {c}; keep one name")
        seen[c] = n
    return anchors


def _state_dimension(name: str, v: dict[str, Any], facts: dict[str, Fact], tables: dict[str, str | None], routes: dict[str, Any], bridges: set[str]) -> Dimension:
    """A dimension of a state: `expr` on the row of a fact of intervals that the entity has in force at the time of a row
    (the latest that started by then, while it holds), for any fact of the entity; with `table`, on the row of that
    table the interval's row reaches through its joins (the department's name, not its key)."""
    what = f"dimension {name}"
    fact = facts.get(v.get("fact", ""))
    per = None if v.get("per") is None else _ident(v["per"], f"{what}: per")
    if fact is None or not fact.interval or not (fact.entity or per):
        raise ModelError(f"{what}: fact must be a fact of intervals with the entity (one with `from` and `entity`), or give `per`, "
                         f"a dimension both facts reach (the currency of a rate), got {v.get('fact')!r}")
    table = fact.table if v.get("table") is None else _ident(v["table"], f"{what}: table")
    if table not in tables:
        raise ModelError(f"{what}: unknown table {table}")
    route = routes[fact.name].get(table)
    if route is None:
        raise ModelError(f"{what}: {fact.name} does not reach {table} through its joins")
    if any(h.to in bridges for h in route):
        raise ModelError(f"{what}: {fact.name} reaches {table} through the bridge {next(h.to for h in route if h.to in bridges)}: "
                         "a row in force has one value, not several")
    held = v.get("agg")
    if held is not None:
        if held != "count":
            raise ModelError(f"{what}: agg is count (how many rows of {fact.name} are in force at the row's time), got {held!r}; the value of the one "
                             "in force is `expr` without `agg`")
        if given := [k for k in ("expr", "table", "type") if k in v]:
            raise ModelError(f"{what}: agg: count counts the rows of {fact.name} in force: it takes no {' or '.join(given)}")
    expr = "1" if held else str(v.get("expr", name))
    if read := dimensions_of(expr):
        raise ModelError(f"{what}: expr reads {{{read[0]}}}: it reads columns of {table} only")
    try:
        qualify(expr, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(expr, table, what, "put the column on the fact's table upstream, or name its table in `table`")
    before = v.get("before", False)
    if not isinstance(before, bool):
        raise ModelError(f"{what}: before is true (the value just before the row's time: the plan a cancellation left) or false, got {before!r}")
    return Dimension(name, table, expr, str(v.get("description", "")), state=fact.name, per=per, before=before, held=held, caveat=str(v.get("caveat") or ""))


def _routes(f: Fact, table_joins: dict[str, dict[str, str]], tables: dict[str, str | None], entity: Entity | None,
            via: Mapping[str, str] = MappingProxyType({}), entities: frozenset[str] = frozenset()) -> dict[str, tuple[Hop, ...]]:
    """Every table a row of the fact reaches, with the joins on the way: its own table; the tables of its `joins` and of
    its table's `joins` in `tables`; the entity's row by its entity column; and on from each of them by their `joins`.
    A table reached in two ways, or again on the way (a circle), is refused: which of them a dimension means is not said. Only the
    table of one of several entities (`entities`) that the row names itself is reached by that column, not through another's.
    `via`: a table -> the role of it whose join leads there instead of the table's own joins (model/via.py)."""
    own = dict(table_joins.get(f.table, {}))
    for t, c in f.joins.items():
        if own.get(t, c) != c:
            raise ModelError(f"fact {f.name}: joins {t} by {c}, while its table {f.table} joins it by {own[t]} in `tables`")
        own[t] = c

    def said_by(t: str, to: str) -> str:
        """Where the model writes the join of `t` to `to`: what to remove when two joins reach one table."""
        if t == f.table and to in f.joins:
            return f"`joins` of fact {f.name}"
        return "`entity.joins`" if entity is not None and t == entity.table else f"`joins` of table {t} in `tables`"

    def edges(t: str) -> list[tuple[Hop, str]]:
        out = [(Hop(t, c, to, str(tables[to])), said_by(t, to)) for to, c in (own if t == f.table else table_joins.get(t, {})).items()]
        if t == f.table and f.entity and entity is not None and entity.table != f.table:
            out.append((Hop(t, f.entity, entity.table, entity.key), f"`entity: {f.entity}` of fact {f.name}"))
        chosen = [(replace(h, to=table), said) for h, said in out for table, role in via.items() if h.to == role]
        return [*(x for x in out if x[0].to not in via), *chosen]

    found: dict[str, tuple[Hop, ...]] = {f.table: ()}
    by: dict[str, str] = {}
    queue = [f.table]
    while queue:
        t = queue.pop(0)
        for h, said in edges(t):
            if h.to in entities and (h.to == f.table or len(found.get(h.to, ())) == 1):
                continue
            path = (*found[t], h)
            chain = " -> ".join([f.table, *(x.to for x in path)])
            if h.to == f.table or h.to in (x.frm for x in path):
                raise ModelError(f"fact {f.name}: the joins come back to {h.to} ({chain}), a circle; a table met again is another role "
                                 f"of it: declare one in `tables` (e.g. parent_{h.to}: {{table: {h.to}, key: ...}})")
            if h.to in found:
                before = " -> ".join([f.table, *(x.to for x in found[h.to])])
                raise ModelError(f"fact {f.name}: table {h.to} is reached both {before} and {chain} (the two joins to {h.to} are "
                                 f"{by[h.to]} and {said}); which one a dimension means is not said: remove one of the two joins, or, if they mean different things, "
                                 f"declare a role for one of them in `tables` (e.g. acq_{h.to}: {{table: {h.to}, key: ...}})")
            found[h.to], by[h.to] = path, said
            queue.append(h.to)
    return found


def _circles(table_joins: dict[str, dict[str, str]]) -> None:
    """Refuse joins between tables that go round in a circle (a -> b -> a): a fact would reach a table again."""
    done: set[str] = set()

    def visit(t: str, path: tuple[str, ...]) -> None:
        if t in path:
            circle = " -> ".join([*path[path.index(t):], t])
            raise ModelError(f"table {path[path.index(t)]}: the joins of `tables` go round in a circle ({circle}); a table met again "
                             f"is another role of it: declare one in `tables` (e.g. parent_{t}: {{table: {t}, key: ...}})")
        if t in done:
            return
        for to in table_joins.get(t, {}):
            visit(to, (*path, t))
        done.add(t)
    for t in list(table_joins):
        visit(t, ())


def _single_values(model: Model) -> None:
    """Where a row needs one value of a dimension, a dimension reached through a bridge (several values per row) is refused:
    a funnel's steps, `per` and `hold`; the measure of a dimension from a measure and its `per`; a fact's `latest_end`."""
    def several(f: Fact, dims: Iterable[str], what: str) -> None:
        for d in dims:
            if d in model.dimensions and model.many(f, model.dimensions[d]):
                gate = model.gate(f, model.dimensions[d].table)
                raise ModelError(f"{what}: {d} has several values per row of {f.name} (through the bridge {gate.to if gate else '?'}); "
                                 "it is a breakdown or a filter, not a value of a row")
    for fn in model.funnels.values():
        several(model.facts[fn.fact], fn.dims, f"funnel {fn.name}")
    for dim in model.dimensions.values():
        if dim.measure:
            ref = parse_reference(str(dim.measure), frozenset(model.measures))
            x = model.measures[ref.name] if ref else None
            if ref is not None and x is not None and x.base:
                mods = [model.modifiers[m] for m in ref.mods if m in model.modifiers]
                used = [*dimensions_of(x.where), *(d for m in mods for d in m.dims), *([dim.per] if dim.per else [])]
                several(model.facts[str(x.fact)], used, f"dimension {dim.name}")
    for f in model.facts.values():
        several(f, dimensions_of(f.latest_end), f"fact {f.name}: latest_end")


def _on(name: str, v: dict[str, Any], fact: Fact | None) -> Read | None:
    """How a base measure reads the rows of a fact of intervals: on the last day of each answer row unless it says otherwise."""
    on = v.get("read")
    if fact is None or not fact.interval:
        if on is not None:
            raise ModelError(f"measure {name}: read is for a measure of a fact of intervals (one with `from`)"
                             + (f"; {fact.name} has rows on a date, of which a measure of the model reads the last value known with read: closing or opening" if fact else ""))
        return None
    if on is None:
        return "closing"
    if on not in ON:
        raise ModelError(f"measure {name}: read must be one of {', '.join(ON)}{value_now('base measure', 'read', on)}")
    return next(r for r in ON if r == on)


def _read_at(name: str, v: dict[str, Any], on: str | None) -> int | None:
    """The minute of the day a state is read at: `at: "07:00"` (the handover census), from 00:00 to 23:59."""
    at = v.get("at")
    if at is None:
        return None
    if on not in STATES:
        raise ModelError(f"measure {name}: at is the time of day a state is read at; it takes a measure read on days "
                         f"(read: closing, opening, touching, each_day, average), not {'an ordinary fact' if on is None else f'read: {on}'}")
    if on == "duration":
        raise ModelError(f"measure {name}: at is a moment of each day, and read: duration measures the time inside the days: one of them")
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", at) if isinstance(at, str) else None
    if m is None:
        raise ModelError(f"measure {name}: at is a time of day in quotes, \"HH:MM\" from \"00:00\" to \"23:59\" (\"07:00\")"
                         + ("; unquoted, YAML reads 7:00 as a number" if isinstance(at, int) else ""))
    return int(m.group(1)) * 60 + int(m.group(2))


def _read_ended_by(name: str, v: dict[str, Any], on: str | None, fact: Fact | None) -> EndedBy | None:
    """Which ends a measure read on its rows' ends counts (`ended_by`): `latest_end`, the rows its fact's `latest_end` stopped (still open
    at the end of that day: a course run over, OULAD's completions), `itself`, those that ended on their own first (by
    `to`, `last_day` or the next row: a withdrawal); without it, both."""
    by = v.get("ended_by")
    if by is None:
        return None
    if on != "ended":
        raise ModelError(f"measure {name}: ended_by picks the ends a measure read on ends counts (read: ended), "
                         f"not {'an ordinary fact' if on is None else f'read: {on}'}")
    if by not in ENDED_BY:
        raise ModelError(f"measure {name}: ended_by is latest_end (the rows the fact's latest_end ended) or itself (those that ended on their own first)")
    assert fact is not None
    if not fact.latest_end:
        raise ModelError(f"measure {name}: ended_by: {by} tells the ends by a latest_end from the rows' own ends; fact {fact.name} has no latest_end, "
                         "so every end is its own: leave ended_by out")
    if by == "itself" and not fact.until:
        raise ModelError(f"measure {name}: ended_by: itself counts the rows that end on their own (to, last_day, until_next); fact {fact.name} has none, "
                         "only a latest_end: leave ended_by out")
    return next(e for e in ENDED_BY if e == by)


def _interval(name: str, v: dict[str, Any], table: str) -> dict[str, Any]:
    """The keys of a fact of intervals: a row holds from `from` until `to` (not included), its `last_day`, or the next row
    of the same `until_next` key; `open` is a value of the end that means "still open", `latest_end` where an open row stops."""
    what = f"fact {name}"
    ends = [k for k in ("to", "last_day", "until_next") if v.get(k) is not None]
    if v.get("from") is None:
        for k in ("to", "last_day", "until_next", "open", "latest_end", "observed_from"):
            if v.get(k) is not None:
                raise ModelError(f"{what}: `{k}` belongs to a fact of intervals, which has `from` (the day a row starts holding) instead of `date`")
        return {"interval": False}
    if len(ends) > 1:
        raise ModelError(f"{what}: a row ends at `to`, on its `last_day` or at the next row of a key (`until_next`): one of them, not {' and '.join(ends)}")
    until = ends[0] if ends else None
    if until == "until_next":
        end = _ident(v["until_next"], f"{what}: until_next")
    elif until:
        try:
            end = through(str(v[until]))
            qualify(end, table)
        except FormulaError as e:
            raise ModelError(f"{what}: {until}: {e}") from e
        _own_table(end, table, f"{what}: {until}", "read it through a {dimension} of that table")
    else:
        end = None
    opened = v.get("open")
    if opened is not None:
        if until not in ("to", "last_day"):
            raise ModelError(f"{what}: open is a value of `to` or `last_day` that means \"still open\" (9999-01-01); this fact has neither")
        try:
            opened = opened if isinstance(opened, dt.date) else dt.date.fromisoformat(str(opened))
        except ValueError as e:
            raise ModelError(f"{what}: open is a date, YYYY-MM-DD (9999-01-01)") from e
    latest = v.get("latest_end")
    if latest is not None:
        try:
            qualify(fill(str(latest), lambda d: f'"__d_{d}"'), table)
        except FormulaError as e:
            raise ModelError(f"{what}: latest_end: {e}") from e
        _own_table(fill(str(latest), lambda d: f'"__d_{d}"'), table, f"{what}: latest_end", "read another table through a {dimension}")
    seen = v.get("observed_from")
    if seen is not None:
        try:
            seen = seen if isinstance(seen, dt.date) else dt.date.fromisoformat(str(seen))
        except ValueError as e:
            raise ModelError(f"{what}: observed_from is a date, YYYY-MM-DD: the first day the fact's rows are all there") from e
    return {"interval": True, "until": until, "end": end, "open": opened, "latest_end": None if latest is None else str(latest), "observed_from": seen}


def _day_read(name: str, expr: str | None, on: Read | None) -> None:
    """{day} in a measure's expr is the day a state is read on: a measure of a fact of intervals read on days."""
    if DAY not in dimensions_of(expr):
        return
    if on not in DAY_READS:
        raise ModelError(f"measure {name}: expr reads {{day}}, the day a state is read on; it takes a measure of a fact of intervals read "
                         f"on a day or day by day (read: {', '.join(DAY_READS)}), not "
                         + ("an ordinary fact (its date is a column)" if on is None else f"read: {on}"))


def _watermark(name: str, v: dict[str, Any], table: str, start: str, default: bool) -> str | None:
    """`watermark` of a fact: SQL of the last day of its data, an aggregate over its table or a constant (last_day.py), read in the statement (Rill's
    `watermark`, SQLBI's DatesWithSales per fact): `true` is the day of its latest row, `max` of `date` (of `from`);
    `"max(loaded_at) - INTERVAL 1 DAY"` says it. `default`: the model's `watermark`, for a fact that does not say."""
    what = f"fact {name}: watermark"
    value = v.get("watermark", default)
    if value is False or value is None:
        return None
    if value is True:
        return f"max({start})"
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"{what}: true (the day of the fact's latest row) or SQL of an aggregate over {table}, "
                         f"e.g. \"max(loaded_at) - INTERVAL 1 DAY\", or of a constant, \"DATE '2026-02-10'\", got {value!r}")
    text = value.strip()
    try:
        qualify(text, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    if dimensions_of(text):
        raise ModelError(f"{what}: reads {{{dimensions_of(text)[0]}}}; it reads columns of {table} only")
    check_one_day(text, table, what)
    return text


def _changes_watermark(name: str, v: dict[str, Any], src: Fact) -> str | None:
    """`watermark` of a fact of changes: the last day of the source's data, since a value seen on the source's rows is
    known no further than they are; read over the source's table, all its rows. Without the key the source's own
    watermark; `true` is that, else the day of its latest row; SQL says it; `false`: each value holds on up to as_of."""
    if v.get("watermark", True) is True and (src.watermark is not None or "watermark" not in v):
        return src.watermark
    return _watermark(name, v, src.table, src.start(src.table), False)


def _loaded_at(name: str, v: dict[str, Any], table: str) -> str | None:
    """`loaded_at` of a fact: SQL over its table, the time a row was loaded (dbt's `loaded_at_field`), in UTC: the late
    rows of a changed day and the freshness of the fact (contracts)."""
    value = v.get("loaded_at")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"fact {name}: loaded_at is a column of {table} (or SQL over it) holding the time a row was loaded, e.g. loaded_at: _loaded_at")
    try:
        qualify(value.strip(), table)
    except FormulaError as e:
        raise ModelError(f"fact {name}: loaded_at: {e}") from e
    if dimensions_of(value):
        raise ModelError(f"fact {name}: loaded_at reads {{{dimensions_of(value)[0]}}}; it reads columns of {table} only")
    return value.strip()


FRESHNESS_PERIODS = {"minute": dt.timedelta(minutes=1), "hour": dt.timedelta(hours=1), "day": dt.timedelta(days=1)}    # dbt's


def _freshness(name: str, v: dict[str, Any]) -> Freshness | None:
    """`freshness: {warn_after: {count: 12, period: hour}, error_after: {count: 1, period: day}}` of a fact, as dbt writes it."""
    if v.get("freshness") is None:
        return None
    raw = _mapping(v["freshness"], f"fact {name}: freshness", MODEL_KEYS["freshness"])
    limits: dict[str, dt.timedelta | None] = {}
    for k in ("warn_after", "error_after"):
        if raw.get(k) is None:
            limits[k] = None
            continue
        lim = _mapping(raw[k], f"fact {name}: freshness: {k}", MODEL_KEYS["freshness limit"])
        count, period = lim.get("count"), lim.get("period")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1 or period not in FRESHNESS_PERIODS:
            raise ModelError(f"fact {name}: freshness: {k} is {{count: N, period: minute | hour | day}} with N a whole number, 1 or more "
                             f"(e.g. {{count: 12, period: hour}}), got {raw[k]!r}")
        limits[k] = count * FRESHNESS_PERIODS[period]
    warn, error = limits["warn_after"], limits["error_after"]
    if warn is None and error is None:
        raise ModelError(f"fact {name}: freshness takes warn_after, error_after or both (dbt's), e.g. {{error_after: {{count: 1, period: day}}}}")
    if warn is not None and error is not None and warn >= error:
        raise ModelError(f"fact {name}: freshness: warn_after ({warn}) must be shorter than error_after ({error})")
    return Freshness(warn, error)


def _orphans(t: str, v: dict[str, Any]) -> Orphans | None:
    """`orphans` of a table: what the contract of the references to it says of rows that find no row of it."""
    value = v.get("orphans")
    match value:
        case None:
            return None
        case "warn":
            return "warn"
        case "fail":
            return "fail"
        case "accept":
            return "accept"
        case _:
            raise ModelError(f"table {t}: orphans is warn (rows pointing to no row of {t} are in the empty group, the contract warns), "
                             f"fail (they must not happen) or accept (they are expected), got {value!r}")


def _not_null(name: str, v: dict[str, Any]) -> tuple[str, ...]:
    """`not_null: user_id` (or a list): the columns of the fact's table that are never empty, as dbt's test of that name
    says it; `check` counts the empty ones. A trim's note of the rows without an entity (NOT_RANKED) is not said then."""
    given = v.get("not_null")
    if given is None:
        return ()
    if not isinstance(given, (str, list)) or not given:
        raise ModelError(f"fact {name}: not_null names the columns of its table that are never empty (not_null: user_id, or a list), got {given!r}")
    return tuple(dict.fromkeys(_ident(c, f"fact {name}: not_null") for c in ([given] if isinstance(given, str) else given)))


def _unlinked(name: str, v: dict[str, Any]) -> Unlinked:
    """`unlinked: whole`: a dimension of the request the fact cannot reach does not break it down nor filter it (its
    value over all of it in each row: @total and @ignore), as a filter on products does not reach DAX's date table;
    `empty` (the default): the measure is empty there, with a note."""
    u = v.get("unlinked", "empty")
    for ok in UNLINKED:
        if u == ok:
            return ok
    raise ModelError(f"fact {name}: unlinked is one of {', '.join(UNLINKED)} (what a measure of it is by a dimension it cannot reach), got {u!r}")


def _facts_dimension(name: str, v: dict[str, Any], facts: dict[str, Fact]) -> Dimension:
    """`channel: {facts: {store_lines: "'store'", web_lines: "'web'"}}`: a value each fact gives its rows, SQL over the
    fact's own table, a constant to say which fact a row comes from: the measures of several facts broken down by it
    stack their rows by fact (three channels in one ranked list); a fact not named has no link to it."""
    what = f"dimension {name}: facts"
    out = []
    for f, expr in _mapping(v.get("facts"), what).items():
        if f not in facts:
            close = difflib.get_close_matches(str(f), list(facts), n=1)
            raise ModelError(f"{what}: unknown fact {f}" + (f", did you mean {close[0]}?" if close else ""))
        if not isinstance(expr, str) or not expr.strip():
            raise ModelError(f"{what}.{f}: expected SQL over the columns of {facts[f].table} (a text in quotes: \"'store'\")")
        if read := dimensions_of(expr):
            raise ModelError(f"{what}.{f}: reads {{{read[0]}}}: the value is SQL over the fact's own columns")
        try:
            qualify(expr, facts[f].table)
        except FormulaError as e:
            raise ModelError(f"{what}.{f}: {e}") from e
        _own_table(expr, facts[f].table, f"{what}.{f}", "a dimension of facts reads each fact's own columns")
        out.append((str(f), expr.strip()))
    if not out:
        raise ModelError(f"{what}: name the facts and the value each gives its rows ({{store_lines: \"'store'\"}})")
    return Dimension(name, "", "", str(v.get("description", "")), of_facts=tuple(out), caveat=str(v.get("caveat") or ""))


def _own_table(text: str, table: str | None, what: str, fix: str) -> None:
    """Refuse a column qualified by a table other than the expression's own: nothing joins that table for it. And {as_of}: the rows of a table are
    the same in every request, and until 24 Dec 2026 a fact's date, a union, a group or a neighbour that read it loaded and failed in the database."""
    if reads_as_of(text):
        raise ModelError(f"{what}: reads {{as_of}}; the request's as_of is read in a condition (`where` of a measure or a modifier), not here (not built)")
    for other in tables_in(text):
        if other != table:
            raise ModelError(f"{what}: reads {other}.…, but an expression here reads only "
                             f"{'its own table ' + table if table else 'columns of the fact'}; {fix.replace('{other}', other)}{_or_field(field_of(text, other, table))}")


def _or_field(path: tuple[str, ...]) -> str:
    """How to read `v.plan` where v is a column with fields: SQL writes it as a table's column, so the two cannot be told apart here."""
    if len(path) < 2:
        return ""
    column, fields = path[0], ["'" + x.replace("'", "''") + "'" for x in path[1:]]
    return (f"; where {column} is a column that has fields, write {column}{''.join(f'[{x}]' for x in fields)} (a STRUCT, MAP or VARIANT) "
            f"or {'->'.join([column, *fields[:-1]])}->>{fields[-1]} (JSON)")


PATH = "__"         # role__dimension: a dimension read through another role of its table (MetricFlow's entity__dimension)


def path_dimension(model: Model, name: str) -> Dimension | None:
    """The dimension a request names `role__dimension` (MetricFlow's entity path, `user__country`): the dimension's
    expression read on the row of another role of its table, the one the fact reaches as `role` (the campaign that
    brought the customer, `acq_campaigns__channel`, with `channel` written once, on campaigns). None when the name is
    no such path; a ModelError when it names a table and a dimension that do not go together."""
    if name in model.dimensions:
        return None
    for at in (m.start() for m in re.finditer(f"(?={PATH})", name)):
        role, of = name[:at], name[at + len(PATH):]
        dim = model.dimensions.get(of)
        if role not in model.tables or dim is None:
            continue
        if dim.measure or dim.state or dim.take or dim.over:
            what = ('a measure counted per entity' if dim.measure else 'a dimension of a state' if dim.state else 'a first or last value' if dim.take
                    else 'a dimension over dimensions')
            raise ModelError(f"{name}: {of} is {what}, not a column of a "
                             f"table; a path reads a dimension of a table through another role of that table")
        if model.source(role) != model.source(dim.table):
            raise ModelError(f"{name}: {of} is a dimension of {model.source(dim.table)}, and {role} is "
                             f"{'a role of ' + model.source(role) if role in model.sources else 'another table'}: a path reads a "
                             f"dimension through a role of its own table ({', '.join(roles(model, of)) or 'it has none'})")
        description = f"{dim.description or of}, of {role}"
        return Dimension(name, role, requalify(dim.expr, dim.table, role), description, caveat=dim.caveat, synonyms=(), examples=dim.examples, value_type=dim.value_type,
                         bins=dim.bins, labels=dim.labels, codes=dim.codes, reached=reached_by(role, model.tables, model.entity) if fills_empty(dim.expr) else "")
    return None


def roles(model: Model, name: str) -> list[str]:
    """Every `role__dimension` a request can name for the dimension: a table of the model that is its table in another role."""
    dim = model.dimensions[name]
    if dim.measure or dim.state or dim.take or dim.over:
        return []
    return [f"{t}{PATH}{name}" for t in model.tables if t != dim.table and model.source(t) == model.source(dim.table)
            and f"{t}{PATH}{name}" not in model.dimensions]


def with_paths(model: Model, texts: Iterable[str]) -> Model:
    """The model with the dimensions that the names in `texts` (a request's `by`, `filters`, measures and formulas) read
    through another role of their table (path_dimension)."""
    found = {n: d for t in texts for n in re.findall(r"[A-Za-z_]\w*", t) if PATH in n and (d := path_dimension(model, n)) is not None}
    return replace(model, dimensions={**model.dimensions, **found}) if found else model
