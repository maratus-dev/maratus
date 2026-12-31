"""A model from a file or a mapping: build() reads every section in order and checks it (ModelError says how to fix it).
The sections are read by load_tables, load_facts, load_dimensions, load_measures and load_modifiers."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from ..formula import dimensions_of, reads_as_of
from .ahead import check_ahead
from .blank import read_yaml
from .checks import _check_drill, _check_nested, _check_volume, _measure_dimension, _min_group, _words, check_formulas
from .choices import choices, unnamed
from .counters import falls
from .experiments import experiments_of, trial_raw
from .groups import check_groups
from .joined import joined_instants, joined_of
from .keys import MODEL_KEYS, _at, _calendar, _locate, _mapping
from .kinds import check_kinds
from .levels import with_levels
from .lives import check_lives
from .load_dimensions import _dimensions
from .load_facts import _check_present, _facts
from .load_measures import _measure, value_links
from .load_modifiers import _check_ranked_per, _modifiers
from .load_tables import _entities, _tables
from .missing import experiment_known, with_missing
from .objects import Entity, Measure, Model, ModelError, Placed
from .own_columns import check_own_columns, own_columns
from .params import MARKED, Scalar, bind, check_placed, placed, reads
from .params import marked as with_markers
from .parts import _controls, _funnels, _rollups, _saved
from .private import check_private, private_columns, private_of
from .queries import check_queries
from .reads import check_columns
from .refs import IDENT
from .rounding import check_rounds, with_units
from .row_zones import row_zones_of
from .samples import check_sample_keys, stored_samples
from .sessions import check_sessions
from .sources import physical_sources
from .survey import check_surveys
from .tables import _circles, _routes, _single_values, with_paths
from .total_rows import check_total_rows
from .unions import check_unions
from .units import check_units
from .versions import check_versions
from .via import with_via
from .words import with_words
from .zones import made_instants, with_zones, zone_of

__all__ = ["_build", "_build_removed", "_measure", "build", "load", "load_text", "value_links"]


def build(raw: dict[str, Any]) -> Model:
    """Model from a parsed YAML document; `extends` names a pack or a file relative to the current folder."""
    from ..extend import resolve
    raw, _, removed = resolve(raw)
    return _build_removed(raw, removed)


def _build_removed(raw: Any, removed: dict[str, str]) -> Model:
    """The model; an error naming as unknown what an `except` left out says so."""
    try:
        return _build(raw)
    except ModelError as e:
        m = re.search(r"unknown (?:measure|dimension|fact|table|modifier) '?([A-Za-z_][A-Za-z0-9_.]*)'?", str(e))
        if m and m[1] in removed:
            raise ModelError(f"{e}; {m[1]} was left out by the {removed[m[1]]}: leave out what uses it too, or keep it") from e
        params = raw.get("parameters") if isinstance(raw, dict) else None
        p = re.search(r"\{([A-Za-z_]\w*)\}|unknown measure ([A-Za-z_]\w*)", str(e))
        if p and isinstance(params, dict) and (p[1] or p[2]) in params:
            raise ModelError(f"{e}; {p[1] or p[2]} is a parameter, read in a dimension's expr (of a table), a base measure's expr and where, "
                             "a filter modifier's where, a formula over measures, a nested measure's of, a funnel's within and the numbers of a trim or a cap") from e
        raise


def _build(raw: dict[str, Any], chosen: str | None = None, alone: bool = False, lost: dict[str, str] | None = None,
           values: Mapping[str, Scalar] | None = None) -> Model:
    """The model, built for one of its `entities` (`chosen`; for `entity` when None), which leaves out `lost`; `alone`: without
    the models of the others; `values`: those a request (or a check of the parameters) reads the model again with (model/params.py)."""
    raw = _mapping(raw, "model", MODEL_KEYS["model"])
    written = raw                              # as written: an experiment's model is built from it again (model/experiments.py)
    params = raw.get("parameters")
    raw, numbers = placed(raw, values or {})
    raw = with_markers(raw, [p for p in params if isinstance(p, str) and IDENT.fullmatch(p)] if isinstance(params, dict) else [])
    raw = with_levels(raw)
    tables, sources, bridges, bridge_weights, zoned, hierarchies, orphans, table_joins, groups, missing, unions, queries = _tables(raw)
    entities = _entities(raw, tables, bridges, table_joins, chosen)
    entity = entities.entity

    calendar = _calendar(raw.get("calendar"))
    facts = _facts(raw, tables, sources, entities, groups, calendar)
    check_groups(groups, facts)
    while (known := joined_instants(raw.get("dimensions"), facts, made_instants(facts, groups, zoned, sources), sources)) != zoned:       # each may be made of the other
        zoned = known
    check_queries(queries, tables, facts, sources)
    check_sessions(facts.values(), [*groups, *([entity.table] if entity else [])],
                   {**{t: u.names for t, u in unions.items()}, **{t: q.columns or () for t, q in queries.items()}})
    check_unions(unions, queries, groups, facts, sources)
    physical = physical_sources(raw, sources)
    _check_present(entity, facts)
    check_sample_keys(facts, entity)
    routes = {name: _routes(f, table_joins, tables, entity, entities=entities.tables) for name, f in facts.items()}
    _circles(table_joins)
    dimensions, parameters = _dimensions(raw, tables, facts, routes, bridges, entity, calendar, hierarchies)
    called = str(raw.get("name", "model"))
    facts, routes = with_via(_mapping(raw.get("measures"), "measures"), facts, routes, table_joins, tables, sources, bridges, entities, dimensions)
    dimensions = with_paths(Model(called, tables, facts, dimensions, {}, {}, entity, sources), _paths_named(raw)).dimensions

    measures: dict[str, Measure] = falls(facts, _mapping(raw.get("measures"), "measures"))
    for name, v in _mapping(raw.get("measures"), "measures").items():
        measures[name] = _measure(name, v, facts, dimensions)
    funnels = _funnels(raw.get("funnels"), facts, dimensions, measures, entity, routes)
    modifiers = _modifiers(raw, measures, facts, dimensions)

    check_formulas(measures, modifiers, dimensions, [*(entity.own_keys if entity else ()), *calendar.keys], _anchor_names(entity),
                   [a.key(u) for a in entity.axes.values() for u in a.units] if entity else ())
    check_units(measures)
    measures = with_units(raw.get("units"), measures, chosen is None)
    _words(raw, measures, dimensions)
    lag = raw.get("as_of_lag", 1)
    if isinstance(lag, bool) or not isinstance(lag, int) or lag < 0:
        raise ModelError("as_of_lag: expected a whole number of days, 0 or more (1: data is complete up to yesterday)")
    given = {t: own_columns(t, v) for t, v in _mapping(raw.get("tables"), "tables").items() if isinstance(v, dict) and v.get("columns") is not None}
    model = Model(called, tables, facts, dimensions, measures, modifiers, entity, sources, physical=physical, columns=given,
                  as_of_lag=lag, funnels=funnels,
                  min_group=_min_group(raw.get("min_group"), measures, modifiers, dimensions, entity.own_keys if entity else ()), joins=table_joins,
                  bridges=frozenset(bridges), bridge_weights=bridge_weights, routes=routes, parameters=parameters, calendar=calendar,
                  timezone=zone_of(raw.get("timezone")), zoned=zoned, orphans=orphans, hierarchies=hierarchies, groups=groups, missing=missing, unions=unions, queries=queries,
                  other=entities.main if entities.chosen != entities.main else None, lost=lost or {}, unnamed=unnamed(raw, facts) if chosen else ())
    for x in measures.values():
        if x.nested:
            _check_nested(model, x)
    check_kinds(model)
    for x in measures.values():
        _check_volume(model, x)
    check_rounds(model)
    from ..each import check_events  # it resolves references: imported when used, after this package
    check_events(model)
    from ..grains import check_grains
    check_grains(model)
    for mod in modifiers.values():
        _check_ranked_per(model, mod)
    for f in facts.values():
        for d in dimensions_of(f.latest_end):
            if d not in dimensions or dimensions[d].measure or dimensions[d].take or dimensions[d].over:
                raise ModelError(f"fact {f.name}: latest_end reads {{{d}}}, which is not a dimension of a table")
            if not model.reachable(f, dimensions[d]):
                raise ModelError(f"fact {f.name}: latest_end reads {{{d}}}, and {f.name} has no link to it")
            if dimensions[d].state and (mine := next((x.name for x in dimensions.values() if x.state == f.name), None)):
                raise ModelError(f"dimension {mine}: {f.name}'s latest_end reads {{{d}}}, a dimension of a state; a dimension of a state whose "
                                 f"rows end at another state is not built")
    model = replace(model, row_zones=row_zones_of(model, _mapping(raw.get("tables"), "tables")))
    for x in measures.values():
        value_links(model, x)
    _as_of_in_conditions(model)
    measured = {name: _measure_dimension(model, dim) for name, dim in dimensions.items() if dim.measure}
    model = replace(model, dimensions={**model.dimensions, **measured})
    check_lives(model)
    _check_drill(model)
    _single_values(model)
    if len(entities.every) > 1 and not alone:
        model = replace(model, entities=choices(written, entities, lambda r, n, lost: _build(r, n, alone=True, lost=lost)))
    if raw.get("rollups") is not None:
        model = replace(model, rollups=_rollups(raw["rollups"], model))
        for r in model.rollups.values():
            if reads := [m for m in r.measures if reads_as_of(model.measures[m].where)]:
                raise ModelError(f"rollup {r.name}: {reads[0]}'s condition reads {{as_of}}, the request's day; a rollup holds the rows as of the "
                                 f"day it was built: read {reads[0]} from the rows (leave it out of the rollup)")
        check_ahead(model)
    check_versions(model)
    check_total_rows(model)
    check_surveys(model)
    if raw.get("samples") is not None:
        model = replace(model, samples=stored_samples(raw["samples"], model))
    if raw.get("saved") is not None:
        model = replace(model, saved=_saved(raw["saved"], model))
    if raw.get("controls") is not None:
        model = replace(model, controls=_controls(raw.get("controls"), model))
    check_own_columns(model)
    if said := {t: private_of(t, v) for t, v in _mapping(raw.get("tables"), "tables").items() if isinstance(v, dict) and v.get("private") is not None}:
        read = replace(model, joined=joined_of(model))                # the SQL as written, before the codes of `missing` are put into it
        model = replace(model, private=private_columns(read, said))
        check_private(replace(read, private=model.private), said)
    model = with_missing(model)
    model = with_words(_bound(replace(model, joined=joined_of(model))))
    check_columns(model)
    if numbers and values is None:
        model = check_placed(model, Placed(written, numbers, chosen, lost))
    if raw.get("experiments") is not None:
        model = _with_experiments(model, written)
    return replace(with_zones(model), unzoned=model) if model.zoned or model.row_zones else model


def _paths_named(raw: dict[str, Any]) -> list[str]:
    """The `role__dimension` names the model's own conditions read: `{role__dimension}` and the keys of `filters`."""
    found: list[str] = []
    todo: list[Any] = [raw.get("facts"), raw.get("measures"), raw.get("modifiers"), raw.get("funnels")]
    while todo:
        x = todo.pop()
        if isinstance(x, str):
            found += re.findall(r"\{(\w+__\w+)\}", x)
        elif isinstance(x, list):
            todo += x
        elif isinstance(x, dict):
            if isinstance(keys := x.get("filters"), dict):
                found += [str(k) for k in keys]
            todo += x.values()
    return found


def _with_experiments(model: Model, raw: dict[str, Any]) -> Model:
    """The model's experiments, each with the model its requests are compiled against (model/experiments.py)."""
    taken = {*model.dimensions, *model.measures, *model.modifiers, *model.funnels, *model.facts, *(model.entity.anchors if model.entity else ())}
    found = {n: experiment_known(model, x) for n, x in experiments_of(raw, taken).items()}
    trials = {}
    for name, x in found.items():
        try:
            trials[name] = replace(_build(trial_raw(raw, x), alone=True), trial=x)
        except ModelError as e:
            raise ModelError(f"experiment {name}: {e}") from e
    return replace(model, experiments=found, trials=trials)      # read in its zone; kept as written for a request's


def _anchor_names(entity: Entity | None) -> tuple[str, ...]:
    """The names @anchor(name) may take: the entity's anchors (none without an entity)."""
    return tuple(entity.anchors) if entity else ()


def load(path: str | Path) -> Model:
    """The model of a YAML file; an error says where in the file (`model.yaml:12: measure revenue: ...`)."""
    return _read(Path(path).read_text(encoding="utf-8"), path)


def load_text(text: str) -> Model:
    """The model of YAML text; an error says the line (`<text>:12: measure revenue: ...`), and `extends` names a file relative to the current folder, as for build()."""
    return _read(text, None)


def _read(text: str, file: str | Path | None) -> Model:
    path = "<text>" if file is None else file
    try:
        raw = read_yaml(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        raise _at(ModelError(f"not valid YAML: {getattr(e, 'problem', None) or e}"), path, mark.line + 1 if mark else None) from e
    from ..extend import Layer, resolve
    layers = [Layer(str(path), text)]
    try:
        raw, files, removed = resolve(raw, None if file is None else Path(file), text)
        layers = [*files, *layers] if file is None else files
        return _build_removed(raw, removed)
    except ModelError as e:
        if e.path is not None:
            raise
        where, line = _locate(layers, str(e))
        raise _at(e, where, line) from e


def _bound(model: Model) -> Model:
    """The model with each parameter's default where the model reads it (`{report_currency}`), written as a marker;
    a marker anywhere else (a dimension that copied another's SQL) is refused."""
    read = {p for x in model.measures.values() for t in (x.expr, x.where) for p in reads(t)}
    read |= {p for x in model.modifiers.values() for p in reads(x.where)}
    read |= {p for x in model.dimensions.values() if x.table and not x.measure and not x.state for p in reads(x.expr)}
    if not read:
        return model
    bound = bind(model, {})
    if MARKED.search(repr(bound)):
        raise ModelError("a parameter is read where the model cannot read one: {parameter} is read in a dimension's expr, a "
                         "base measure's expr and where, and a filter modifier's where")
    return bound


def _as_of_in_conditions(model: Model) -> None:
    """{as_of} (the request's day) is read in the `where` of measures and modifiers and in a dimension over dimensions
    only: a value, a dimension of a table, a latest_end or a funnel's step that read it are refused (not built)."""
    texts = [*((f"dimension {d.name}: expr", d.expr) for d in model.dimensions.values() if not d.over),     # over dimensions: as a condition
             *((f"measure {x.name}: expr", x.expr) for x in model.measures.values() if x.base),
             *((f"fact {f.name}: latest_end", f.latest_end) for f in model.facts.values()),
             *((f"funnel {fn.name}: step {step}", c) for fn in model.funnels.values() for step, c in fn.steps)]
    for what, text in texts:
        if reads_as_of(text):
            raise ModelError(f"{what}: reads {{as_of}}; the request's as_of is read in a condition (`where` of a measure or a modifier), "
                             f"not here (not built)")
