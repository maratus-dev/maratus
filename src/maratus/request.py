"""A request: its keys checked and parsed into a Query (request_query.py; its errors in errors.py, its filters in allowed.py and
request_filters.py). What an answer carries (Compiled) is in request_answer.py; the names of both stay importable from here."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from .allowed import Allowed, _allowed
from .chart import parse_chart
from .cube import parse_sort_groups, parse_subtotals
from .errors import BadFormula, Conflict, QueryError, UnknownDimension, UnknownKey, UnknownMeasure, _dimension_words, _suggest
from .filter_values import refuse_label, refuse_unlisted
from .limits import MAX_LIMIT, MAX_MEASURES, MAX_VALUES, shallow
from .misread import cohort_filter, measure_as_dimension, no_measure
from .model import CLOCK_OF, GRAIN_OF, LIFECYCLE, PART_OF, UNIT_OF, Grain, Model, Unit, life_grain, no_unit
from .model.survey import has_replicates
from .renamed import key_now, sql_refused
from .request_answer import Compiled, RollupUse, RollupVerdict, Use
from .request_calendar import on_period
from .request_filters import (
    LIFECYCLE_VALUES,
    MAX_AXIS,
    PART_WORDS,
    _chosen,
    _number_kind,
    _on_axis,
    _on_lifecycle,
    _on_part,
    allowed_value,
    chosen,
    joined_filters,
    plain_filters,
)
from .request_formulas import (
    FLAGS,
    FORMULA_NODES,
    _having,
    _top,
    _with_refs,
    _written_out,
    formula_problem,
    formula_refused,
    is_flag,
    is_payback,
    no_labels,
    unused_names,
    with_formulas,
)
from .request_intervals import MAX_REPLICATES, _intervals, _level, _log_scale
from .request_keys import Key, KeyKind, inner_key, key_of, no_parameter
from .request_model import entity_of, request_paths, request_zone, with_anchor, with_entity
from .request_over import over_values, refuse_with_values
from .request_periods import DATA, RELATIVE, _span, relative_span
from .request_query import (
    ADDED,
    CHART_ROWS,
    ESTIMATE,
    FEW,
    FORECAST,
    FRACTION,
    HIGH,
    LOW,
    OTHER,
    PER_ENTITY,
    PER_GRAIN,
    PER_OWN,
    SUBTOTAL,
    TOTAL,
    WHOLE,
    Query,
    SpineKeys,
    interval_columns,
    interval_names,
    subtotal_flags,
    subtotal_sets,
    subtotaled,
    values_only,
)
from .request_sort import parse_sort
from .sample_spec import parse_sample
from .sketches import parse_approximate

REQUEST_KEYS = ("measures", "by", "period", "cohort", "filters", "as_of", "sort", "limit", "totals", "subtotals", "fill", "guards", "min_group", "having",
                "formulas", "snapshot", "entity", "anchor", "sort_groups", "approximate", "sample", "intervals", "timezone", "define",
                "known_as_of", "experiment", "candidates", "chart", "others")
# the words other semantic layers use for the keys of a request: MetricFlow's metrics, group_by, order_by; Cube's
# dimensions, order, dateRange; and plain ones
KEY_WORDS = {"metrics": "measures", "metric": "measures", "measure": "measures", "group_by": "by", "groupby": "by", "dimensions": "by",
             "breakdown": "by", "filter": "filters", "where": "filters", "order_by": "sort", "order": "sort", "date_range": "period", "daterange": "period",
             "time_range": "period", "asof": "as_of", "total": "totals"}
TABLE_NAME = re.compile(r'(?:[A-Za-z_][\w$]*|"[^"]+")(?:\.(?:[A-Za-z_][\w$]*|"[^"]+")){0,2}')   # a table, schema.table, catalog.schema.table
REPEATS = frozenset({"sum", "count", "avg", "median", "stddev"})   # aggregates (and quantiles) that change when a row repeats


def _within_limits(body: dict[str, Any]) -> None:
    """The measures a request names, each once (limits.py): refused before any is compiled."""
    named = {m for x in (body.get("measures"), body.get("formulas"), body.get("having"), body.get("define")) if isinstance(x, (list, dict))
             for m in x if isinstance(m, str)}
    if (n := len(named)) > MAX_MEASURES:
        raise QueryError(f"measures, formulas, having, define: at most {MAX_MEASURES} measures in a request, not {n:,}: split it into several requests")


def known_keys(body: dict[str, Any]) -> None:
    """Refuse a key that is none of a request's."""
    unknown = set(body) - set(REQUEST_KEYS)
    if unknown:
        if now := next((x for k in sorted(map(str, unknown)) if (x := key_now("request", k))), None):
            raise UnknownKey(f"query: {sql_refused(body.get('where')) or now}")
        words = {**{k: k for k in REQUEST_KEYS}, **KEY_WORDS}
        raise UnknownKey(f"query: unknown keys {sorted(map(str, unknown))}", _suggest(min(map(str, unknown)), words))


def parse(model: Model, body: dict[str, Any], stacks: bool = False) -> Query:
    """Validate a request (a plain dict, e.g. decoded JSON) against the model. `stacks`: the caller answers a row per value of a parameter in
    `by` (per_value.py); every other way of asking refuses such a key."""
    if not isinstance(body, dict):
        raise QueryError("query: expected a mapping")
    shallow(body)
    if body.get("experiment") is not None:
        raise Conflict("experiment: a request of an experiment is answered by run, sql and compile (and the MCP server's query); "
                       "not by this way of asking")
    known_keys(body)
    measures = body.get("measures") or []
    if not isinstance(measures, list) or not measures or not all(isinstance(m, str) for m in measures):
        raise QueryError("measures: expected a non-empty list of names")
    if misplaced := no_measure(body, REQUEST_KEYS, model.measures):
        raise UnknownMeasure(f"unknown measure {misplaced[0]!r}: {misplaced[1]}")
    if len(set(measures)) != len(measures):
        raise QueryError("measures: a measure is listed twice")
    by = body.get("by") or []
    if not isinstance(by, list) or not all(isinstance(d, str) for d in by) or len(set(by)) != len(by):
        raise QueryError("by: expected a list of distinct dimensions")
    _within_limits(body)
    model = request_paths(model, body)
    filters = body.get("filters") or {}
    if not isinstance(filters, dict):
        raise QueryError("filters: expected a mapping of dimension -> values, `or` and `and` each with a list of such mappings")
    over = over_values(model, by, filters) if stacks else ()
    if over:
        refuse_with_values(over, body)
    for d in by:
        if d not in dict(over):
            key_of(model, d)
    flt = []
    params = []
    on_axes = []
    on_parts: list[tuple[str, Allowed]] = []
    on_calendar: list[tuple[str, Unit, Any]] = []
    on_lifecycles: list[tuple[Grain, Allowed]] = []
    for d, vs in plain_filters(filters).items():
        if d in dict(over):
            continue
        if d in model.parameters:
            params.append((d, _chosen(d, vs, model.parameters[d])))
            continue
        if d in model.axes:
            on_axes.append((d, _on_axis(d, vs)))
            continue
        if d in PART_OF:
            on_parts.append((d, _on_part(PART_OF[d], vs)))
            continue
        if d.startswith(LIFECYCLE) and (grain := GRAIN_OF.get(d[len(LIFECYCLE):])) is not None:
            if model.entity is None:
                raise UnknownDimension(f"{d}: the model has no entity, so its rows are neither new nor returning")
            on_lifecycles.append((grain, _on_lifecycle(d, vs)))
            continue
        if d not in model.dimensions and (unit := model.calendar.unit(d)) is not None:
            on_calendar.append((d, unit, vs))             # read below: a relative value counts back from as_of
            continue
        if d not in model.dimensions and d in UNIT_OF:
            raise UnknownDimension(f"filters: {no_unit(d)}")
        if d not in model.dimensions and d in CLOCK_OF:
            raise UnknownDimension(f"filters: {d} is a key of `by`, a time: the days of an answer are its `period`, and hour_of_day (0 to 23) cuts the hours of the day")
        if d not in model.dimensions:
            if isinstance(d, str) and life_grain(d) is not None or d in model.steps:
                raise QueryError(f"filters: {d}: a step of life is not a filter (a measure of the entity's own table, the size of the cohort, is in every step): "
                                 "give the measure the days of life it counts (revenue@life(30, 59)), or break the answer down by it and take the rows you need")
            if isinstance(d, str) and (instead := cohort_filter(model, d, vs, model.default_as_of())):
                raise QueryError(instead)
            hint = measure_as_dimension(model, d, "filters")
            raise UnknownDimension(f"filters: unknown dimension {d!r}{hint}", None if hint else _suggest(d, _dimension_words(model, calendar=False)))
        a = _allowed(d, vs, dates=model.dimensions[d].value_type == "date")
        refuse_unlisted(model.dimensions[d], a, "filters")
        refuse_label(model.dimensions[d], a, "filters")
        flt.append((d, a))
    formulas = body.get("formulas") or {}
    if not isinstance(formulas, dict) or not all(isinstance(t, str) and t.strip() for t in formulas.values()):
        raise BadFormula("formulas: expected a mapping of name -> formula over measures (roas_d7: \"revenue@D7 / nullif(spend, 0)\")")
    formulated = with_formulas(model, tuple(formulas.items()))             # formulas refused now, with the reason
    hav = _having(formulated, body.get("having") or {})
    sort = parse_sort(body.get("sort"), measures, by)
    limit = body.get("limit")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= MAX_LIMIT):
        raise QueryError(f"limit: expected an integer from 1 to {MAX_LIMIT}")
    as_of = body.get("as_of")
    if as_of == DATA:                      # read before the request is parsed (as_of_data.py), by an engine with a connection
        raise QueryError("as_of: data is the last complete day of the data, read from it first: ask through an Engine with a connection "
                         "(run, sql, compile and the others that answer a request), or give the date")
    try:
        as_of = None if as_of is None else as_of if isinstance(as_of, dt.date) else dt.date.fromisoformat(str(as_of))
    except ValueError as e:
        raise QueryError("as_of: expected a date (YYYY-MM-DD), or data: the last complete day of the data the request reads") from e
    from .shown import check_shown, parse_totals
    totals, shown = parse_totals(body, by)
    guards = body.get("guards", True)
    if not isinstance(guards, bool):
        raise QueryError("guards: expected true or false (false shows the measures without the model's guards)")
    min_group = body.get("min_group", True)
    if not isinstance(min_group, bool):
        raise QueryError("min_group: expected true or false (false shows the small groups of the breakdown as they are)")
    approximate = parse_approximate(body.get("approximate"))
    sample, sampling = parse_sample(model, body.get("sample"))
    if sample is not None and model.entity is None:
        raise Conflict("sample: a sample is of entities (each with all of its rows), and the model has no entity")
    intervals, replicates = _intervals(body.get("intervals"))
    log_scale = _log_scale(body.get("intervals"))
    if replicates is not None and sampling.whole is not None:
        raise Conflict("sample.whole, intervals.bootstrap: the bootstrap of a sample with entities kept whole is not built; `intervals: true` "
                       "gives the delta method's")
    if replicates is not None and sampling.error is not None:
        raise Conflict("sample.error, intervals.bootstrap: the fraction an error needs is read from the delta method's intervals; `intervals: true` "
                       "gives those")
    if intervals is not None and model.entity is None and not has_replicates(model):
        raise Conflict("intervals: an interval comes from the entities' own totals, and the model has no entity (nor a fact with a sample `survey`)")
    snapshot = body.get("snapshot")
    if snapshot is not None and (isinstance(snapshot, bool) or not isinstance(snapshot, int) or snapshot < 0):
        raise QueryError("snapshot: expected the number of a snapshot of the data, a whole number from 0 (DuckLake's snapshot id)")
    if totals and TOTAL in (*measures, *by):
        raise QueryError(f"totals: the column {TOTAL!r} that marks the totals row is a requested name too")
    anchor = body.get("anchor")
    if anchor is not None:
        with_anchor(model, anchor)                          # refused now, with the reason
    subtotals, sets = parse_subtotals(body.get("subtotals", False), by)
    sort_groups = parse_sort_groups(body.get("sort_groups", False), subtotals, sort, measures, sets)
    if clash := [f for f in subtotal_flags(by, subtotals, sets) if f in (*measures, *by)]:
        raise QueryError(f"subtotals: the column {clash[0]!r} that marks the subtotal rows is a requested name too")
    if approximate and approximate != ("counts",) and (by_itself := "sample" if sample is not None else "intervals" if intervals is not None else None):
        raise Conflict(f"approximate, {by_itself}: with `{by_itself}` only `counts` are approximated (`\"approximate\": true`): the error of a quantile's "
                       f"sketch and the sampling error are not put into one interval")
    if (sample is not None or intervals is not None or approximate) and (clash := [c for c in [*interval_names(measures), *([FEW, FRACTION] if sample is not None else [])]
                                                                   if c in (*measures, *by)]):
        raise QueryError(f"{'intervals' if intervals is not None else 'sample' if sample is not None else 'approximate'}: the column {clash[0]!r} of an interval is a requested name too")
    if asked := [k for k, v in (("intervals", intervals), ("sample", sample), ("approximate", approximate), ("chart", body.get("chart"))) if v]:
        no_labels(formulated, tuple(formulas.items()), measures, asked[0])
    from .filter_tree import conjuncts, parse_filter_tree  # it reads the filters' values as this module does: imported when used
    trees = conjuncts(parse_filter_tree(model, joined) if (joined := joined_filters(filters)) else None)
    from .candidates import parse_candidates
    from .fill_values import parse_fill
    fill, fill_values = parse_fill(model, body, by, flt, trees)
    from .define import parse_define
    from .define_dimensions import refuse_ahead
    from .known import parse_known  # the moment of `known_as_of`, and the day the request was asked as of then
    from .others import parse_others
    known = parse_known(model, body, request_zone(body) or model.timezone)
    as_of = as_of or (known[1] if known else None)
    day = as_of or model.default_as_of()     # what "last 3 months" counts back from
    define = parse_define(model, body.get("define"), day)
    sizes = [*(w.size() for w in trees), *(d.filters.size() for d in define if d.filters is not None)]
    on_parts += [(d, on_period(d, unit, vs, day, model.calendar)) for d, unit, vs in on_calendar]
    if (n := sum(a.size() for _, a in (*flt, *on_axes, *on_parts, *on_lifecycles)) + sum(sizes)) > MAX_VALUES:
        raise QueryError(f"filters: at most {MAX_VALUES:,} values in a request, not {n:,}: filter on a dimension with fewer values "
                         "(a region, not its cities), or put the values in the model (a dimension or a filter modifier)")
    keys = [] if over else [key_of(model, n) for n in by]
    if shown:
        check_shown(body, keys)
    period = _span(body.get("period"), "period", day, model.calendar)
    refuse_ahead(model, define, period, day)
    chart = None if over else parse_chart(body, keys, (*measures, *by))
    return Query(tuple(measures), tuple(by), period, _span(body.get("cohort"), "cohort", day, model.calendar),
                 tuple(flt), sort, limit, as_of, totals, guards, min_group, fill, tuple(hav), tuple(formulas.items()), snapshot, anchor, subtotals, trees,
                 tuple(params), tuple(on_axes), sort_groups=sort_groups, fill_values=fill_values, approximate=approximate, sample=sample, timezone=request_zone(body),
                 intervals=intervals, bootstrap=replicates, log_scale=log_scale, sampling=sampling, define=define, on_parts=tuple(on_parts), sets=sets,
                 known_as_of=known[0] if known else None, on_lifecycles=tuple(on_lifecycles),
                 candidates=parse_candidates(model, body.get("candidates"), body, sort, limit, by), chart=chart, entity=body.get("entity"), unused=unused_names(model, body), over=over,
                 others=parse_others(body, limit, keys), shown=shown)


__all__ = [
    "ADDED", "CHART_ROWS", "ESTIMATE", "FEW", "FLAGS", "FORECAST", "FORMULA_NODES", "FRACTION", "HIGH", "KEY_WORDS", "LIFECYCLE_VALUES", "LOW", "MAX_AXIS",
    "MAX_REPLICATES", "OTHER", "PART_WORDS", "PER_ENTITY", "PER_GRAIN", "PER_OWN", "RELATIVE", "REPEATS", "REQUEST_KEYS", "SUBTOTAL", "TABLE_NAME", "TOTAL", "WHOLE",
    "Compiled", "Key", "KeyKind", "Query", "RollupUse", "RollupVerdict", "SpineKeys", "Use", "_chosen", "_having", "_intervals", "_level", "_log_scale",
    "_number_kind", "_on_axis", "_on_lifecycle", "_on_part", "_span", "_top", "_with_refs", "_written_out", "allowed_value", "chosen", "entity_of",
    "formula_problem", "formula_refused", "inner_key", "interval_columns", "interval_names", "is_flag", "is_payback", "key_of", "no_parameter", "parse",
    "relative_span", "request_paths", "request_zone", "subtotal_flags", "subtotal_sets", "subtotaled", "values_only", "with_anchor", "with_entity",
    "with_formulas",
]
