"""Loading `dimensions` and `parameters`: each kind of dimension, the `per` of a dimension of a value or of a state, the
values a request chooses."""
from __future__ import annotations

import difflib
from dataclasses import replace
from typing import Any

from ..decimals import widened
from ..formula import AS_OF, FormulaError, dimensions_of, qualify
from .bin_labels import load_labels
from .calendars import Calendar
from .fits import check_fits
from .hierarchies import hierarchy_dimensions
from .keys import MODEL_KEYS, WITHIN, WITHIN_OF, _bins, _counted, _ident, _mapping
from .neighbours import on_its_rows
from .objects import Dimension, Entity, Fact, Hierarchy, Hop, ModelError, Parameter
from .over import _check_over, _over_dimension
from .params import check_default
from .peers import load_peers
from .reached import with_reach
from .refs import PART_OF, PERIOD, Within, life_grain
from .tables import _facts_dimension, _own_table, _state_dimension
from .taken import _taken_dimension, check_taken_where


def _dimensions(raw: dict[str, Any], tables: dict[str, str | None], facts: dict[str, Fact], routes: dict[str, dict[str, tuple[Hop, ...]]],
                bridges: set[str], entity: Entity | None, calendar: Calendar,
                hierarchies: dict[str, Hierarchy]) -> tuple[dict[str, Dimension], dict[str, Parameter]]:
    """`dimensions` (with the ones the hierarchies add) and `parameters`."""
    dimensions: dict[str, Dimension] = {}
    for name, v in _mapping(raw.get("dimensions"), "dimensions").items():
        kind = ("dimension from a measure" if isinstance(v, dict) and "measure" in v else "first or last value" if isinstance(v, dict) and "take" in v
                else "dimension of a state" if isinstance(v, dict) and "fact" in v
                else "dimension of facts" if isinstance(v, dict) and "facts" in v
                else "dimension over dimensions" if isinstance(v, dict) and "table" not in v and dimensions_of(str(v.get("expr", ""))) else "dimension")
        v = _mapping(v, f"dimension {name}", MODEL_KEYS[kind])
        _ident(name, "dimension")
        if (calendar.unit(name) or name.startswith("cohort_") or life_grain(name) or (entity and name in entity.steps)
                or (name.startswith("stage_") and calendar.unit(name[6:]))):
            raise ModelError(f"dimension {name}: the name is reserved for calendar dimensions" + (" (a step of life of the entity)" if entity and name in entity.steps else ""))
        if name in PART_OF:
            raise ModelError(f"dimension {name}: the name is reserved for a part of a row's date ({', '.join(PART_OF)} are keys of every "
                             "dated fact; delete this dimension, the key reads the date the measure follows)")
        if name == PERIOD:
            raise ModelError(f"dimension {name}: the name is reserved (@ignore(period) lifts the request's period)")
        if name == AS_OF:
            raise ModelError(f"dimension {name}: the name is reserved ({{as_of}} in a condition is the request's as_of)")
        if entity and (axis := next((a for a in entity.axes.values() for u in a.units if a.key(u) == name), None)):
            raise ModelError(f"dimension {name}: the name is a key of the entity's axis {axis.name} (entity: axes)")
        if v.get("measure") is not None:
            if not isinstance(v["measure"], str):
                raise ModelError(f"dimension {name}: a dimension from a measure takes `measure` (a reference, e.g. orders@D30), `per` and `description`")
            per, bins = v.get("per"), _bins(v.get("bins"), f"dimension {name}: bins", measured=True)
            counted, peers = _counted(v.get("period", "as_of"), name), load_peers(v.get("peers"), v.get("agg"), f"dimension {name}", v)
            labels = load_labels(v.get("labels"), bins, f"dimension {name}")
            if per is not None:     # its table is that of `per`, known once every dimension is read
                dimensions[name] = Dimension(name, "", "", str(v.get("description", "")), measure=v["measure"].strip(),
                                             per=_ident(per, f"dimension {name}: per"), bins=bins, labels=labels,
                                             period=counted, caveat=str(v.get("caveat") or ""))
                continue
            if entity is None:
                raise ModelError(f"dimension {name}: a measure is a dimension per entity, and the model has no `entity` (or give `per`)")
            dimensions[name] = Dimension(name, entity.table, "", str(v.get("description", "")), measure=v["measure"].strip(), bins=bins, labels=labels, period=counted, peers=peers,
                                         caveat=str(v.get("caveat") or ""))
            continue
        if kind == "dimension of a state":
            dimensions[name] = _state_dimension(name, v, facts, tables, routes, bridges)
            continue
        if kind == "first or last value":
            dimensions[name] = _taken_dimension(name, v, facts, tables, routes, bridges, entity)
            continue
        if kind == "dimension of facts":
            dimensions[name] = _facts_dimension(name, v, facts)
            continue
        if kind == "dimension over dimensions":
            dimensions[name] = _over_dimension(name, v)
            continue
        table = _ident(v.get("table"), f"dimension {name}: table")
        if table not in tables:
            raise ModelError(f"dimension {name}: unknown table {table}")
        bins = _bins(v.get("bins"), f"dimension {name}: bins")
        if bins and (clash := [k for k in ("values", "type", "longest") if k in v]):
            raise ModelError(f"dimension {name}: bins puts a number column into bins (its values are their lower edges), so it takes no {clash[0]}")
        dimensions[name] = Dimension(name, table, widened(str(v.get("expr", name))), str(v.get("description", "")), longest=_longest(v.get("longest"), name), bins=bins,
                                     labels=load_labels(v.get("labels"), bins, f"dimension {name}"), caveat=str(v.get("caveat") or ""))
        if read := dimensions_of(dimensions[name].expr):
            raise ModelError(f"dimension {name}: expr reads {{{read[0]}}}: a dimension of {table} reads its columns only; without "
                             "`table`, a dimension over dimensions reads {dimensions} only")
        try:
            qualify(dimensions[name].expr, table)       # refuse an expression that is not valid SQL now, not at the first query
        except FormulaError as e:
            raise ModelError(f"dimension {name}: {e}") from e
        _own_table(dimensions[name].expr, table, f"dimension {name}", "declare a dimension on {other} for its column")
        dimensions[name] = on_its_rows(dimensions[name], facts)
    dimensions |= hierarchy_dimensions(hierarchies, dimensions)
    dimensions = with_reach(dimensions, tables, entity)
    _value_types(raw, dimensions)
    _check_over(dimensions)
    parameters = _parameters(raw.get("parameters"), dimensions)
    for name, dim in list(dimensions.items()):          # per a value of another dimension: on that dimension's table
        if dim.state and dim.per in parameters:         # per the request's value of a parameter: the rate of the report currency
            if (of := parameters[dim.per].of) is None:
                raise ModelError(f"dimension {name}: per: {dim.per} is a parameter without `of`; a state per a parameter reads "
                                 f"the rows of its value of a dimension: give {dim.per} `of` (of: currency)")
            dim = dimensions[name] = replace(dim, per=of, pick=dim.per)
        if dim.per and dim.state:                       # a state per a value of a dimension: the rate in force for the row's currency
            per = dimensions.get(dim.per)
            if per is None or per.measure or per.state or per.of_facts or per.over:
                raise ModelError(f"dimension {name}: per: {dim.per} is not a dimension of a table (a value both facts reach: a currency)")
            route = routes[str(dim.state)].get(per.table)
            if route is None:
                raise ModelError(f"dimension {name}: per: {dim.state} has no link to {dim.per} (a dimension of its table or of a table it joins): "
                                 + _linked_by(dim.per, per, facts[str(dim.state)], facts, tables))
            if any(h.to in bridges for h in route):
                raise ModelError(f"dimension {name}: per: {dim.state} reaches {dim.per} through a bridge: a row in force has one value, not several")
            dimensions[name] = replace(dim, per_sql=per.sql)
            continue
        if dim.per:
            per = dimensions.get(dim.per)
            if per is None or per.measure or per.state or per.of_facts or per.over:
                close = difflib.get_close_matches(dim.per, [d for d, x in dimensions.items() if not x.measure and not x.of_facts and not x.over], n=1)
                raise ModelError(f"dimension {name}: per: {dim.per} is not a dimension of a table" + (f", did you mean {close[0]}?" if close else ""))
            dimensions[name] = replace(dim, table=per.table, per_sql=per.sql)
    check_taken_where(dimensions, facts, routes, bridges)
    check_fits(dimensions, facts, routes, bridges)
    return dimensions, parameters


def _linked_by(name: str, per: Dimension, state: Fact, facts: dict[str, Fact], tables: dict[str, str | None]) -> str:
    """What to write so that a fact of intervals and the facts that read it reach one dimension: the join to its table, or a table of its values."""
    if tables.get(per.table) is not None and all(f.table != per.table for f in facts.values()):
        return f"give fact {state.name} the join to its table, `joins: {{{per.table}: COLUMN}}`, COLUMN its column with the key of {per.table}"
    table = next(t for t in (f"{name}s", f"{name}_values", f"{name}_values_") if t not in tables)
    return (f"it takes a table of the values that both {state.name} and the facts that read the value join. In `tables`, "
            f"`{table}: {{key: {name}, sql: \"SELECT DISTINCT {name} FROM {{{state.table}}}\"}}`; on each of those facts, `joins: {{{table}: COLUMN}}`, COLUMN its column "
            f"with the {name}; and the dimension `{name}: {{table: {table}}}`")


def _value_types(raw: dict[str, Any], dimensions: dict[str, Dimension]) -> None:
    """A dimension whose values are dates (`type: date`), as Cube's, LookML's and MetricFlow's time dimensions are
    declared: a request's text value of it is read as a date."""
    for name, v in (raw.get("dimensions") or {}).items():
        if isinstance(v, dict) and "type" in v:
            if v["type"] != "date":
                raise ModelError(f"dimension {name}: type is date (its values are dates: a request's filter writes them as YYYY-MM-DD "
                                 f"text), the one type a model declares; not {v['type']!r}")
            dimensions[name] = replace(dimensions[name], value_type="date")


def _longest(value: Any, name: str) -> tuple[int, Within] | None:
    """How long a value of a dimension (a session) lasts at most: its rows are within that time of each other."""
    if value is None:
        return None
    m = WITHIN.fullmatch(str(value).strip().lower())
    if m is None:
        raise ModelError(f"dimension {name}: longest: the longest time from a value's first row to its last, as '30 minutes', "
                         f"'2 hours' or '1 day', got {value!r}")
    return int(m.group(1)), WITHIN_OF[m.group(2)]


def _parameters(raw: Any, dimensions: dict[str, Dimension]) -> dict[str, Parameter]:
    """`parameters`: values a request chooses in its `filters` (Looker's `parameter`), each one value of a dimension of a
    table (`of`) or a value of its own (a breakdown chosen, a threshold), `default` when the request gives none, one of
    `values` when the model lists them (Looker's `allowed_value`)."""
    out: dict[str, Parameter] = {}
    for name, v in _mapping(raw, "parameters").items():
        v = _mapping(v, f"parameter {name}", MODEL_KEYS["parameter"])
        _ident(name, "parameter")
        if name in dimensions:
            raise ModelError(f"parameter {name}: a dimension has the name; a parameter is a value the request chooses, not a column")
        of = None if v.get("of") is None else dimensions.get(v["of"])
        if v.get("of") is not None and (of is None or of.measure or of.state):
            close = difflib.get_close_matches(str(v.get("of")), [d for d, x in dimensions.items() if not x.measure and not x.state], n=1)
            raise ModelError(f"parameter {name}: `of` names the dimension of a table whose values it takes (of: currency)"
                             + (f", did you mean {close[0]}?" if close else ""))
        default = v.get("default")
        if isinstance(default, str) and default == "" or not isinstance(default, (str, int, float, bool)):
            raise ModelError(f"parameter {name}: `default` is the value when a request gives none: a non-empty string, a number or a boolean")
        check_default(name, default)
        values = _allowed_values(name, v.get("values"), default)
        out[name] = Parameter(name, None if of is None else of.name, default, str(v.get("description", "")), values)
    return out


def _allowed_values(name: str, raw: Any, default: Any) -> tuple[str | int | float | bool, ...]:
    """`values` of a parameter: the values a request may choose (Looker's `allowed_value`), the default among them, each
    of the default's kind (text, number, boolean)."""
    if raw is None:
        return ()
    kind = _kind(default)
    if not isinstance(raw, list) or not raw or any(_kind(x) != kind or x == "" for x in raw):
        raise ModelError(f"parameter {name}: `values` lists the values a request may choose, each {kind} as the default is ({default!r})")
    for x in raw:
        check_default(name, x)
    if len(set(map(repr, raw))) < len(raw):
        raise ModelError(f"parameter {name}: `values` lists a value twice")
    if default not in raw:
        raise ModelError(f"parameter {name}: the default {default!r} is not among its `values` {raw}")
    return tuple(raw)


def _kind(v: Any) -> str:
    return "a boolean" if isinstance(v, bool) else "a number" if isinstance(v, (int, float)) else "a text" if isinstance(v, str) else "another kind"
