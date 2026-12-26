"""The entities of a model in its catalog (catalog.py): the keys their lives give, what each names, the section for an assistant."""
from __future__ import annotations

from typing import Any

from .model import CLOCK_UNITS, DATE_PARTS, GRAINS, Model
from .model.lives import reads_lives


def own_keys(model: Model) -> list[str]:
    """The keys of `by` read from a life: steps, cohorts, stages, lifecycles, axes."""
    units = model.calendar.units
    return [*([*(f"cohort_{g}" for g in units), *model.steps, *(f"stage_{g}" for g in units)] if reads_lives(model) else []),
            *((f"lifecycle_{g}" for g in GRAINS) if model.entity and model.entity.anchor else ()), *model.axes]


def calendar_keys(model: Model) -> list[str]:
    """The keys of `by` that are no dimension: periods of the row's date, keys of a life (of every entity of the model), parts of a date, hours."""
    keys = [*model.calendar.units, *own_keys(model), *DATE_PARTS, *(k for m in model.entities.values() for k in own_keys(m))]
    return list(dict.fromkeys([*keys, *(u for u in CLOCK_UNITS if u not in model.dimensions)]))     # finer than a day; a dimension of the model of that name comes first


def entities(model: Model) -> list[dict[str, Any]]:
    """The entities a request may pick, the model's own first: what each names, and what a request that picks it cannot ask for."""
    out = []
    for m in (model, *model.entities.values()):
        if (e := m.entity) is not None:
            item = {"name": e.name, "table": e.table, "default": m is model, "anchors": list(e.anchors), "left_out": sorted(m.lost),
                    "facts": [f.name for f in m.facts.values() if f.entity and not f.of]}
            out.append({k: v for k, v in item.items() if v != []})
    return out


def entity_lines(items: list[dict[str, Any]]) -> list[str]:
    """The section of the entities in the model's description for an assistant."""
    out = ["", "## Entities", "", ("Whose lives, cohorts, stages, trims and values per entity a request counts; it picks one with `entity`, for every measure in "
                                   "it. A name whose value is one per entity (a dimension from a measure, a median per entity) is then that one's."), ""]
    for e in items:
        out.append(f"- `{e['name']}`" + (" (the default)" if e["default"] else "") + f": the rows of {e['table']}, named by {_list(e.get('facts', []))}"
                   + (f"; anchors {_list(e['anchors'])}" if e.get("anchors") else "") + (f"; not with it: {_list(e['left_out'])}" if e.get("left_out") else "") + ".")
    return out


def _list(names: list[str]) -> str:
    return ", ".join(f"`{n}`" for n in names) or "no fact"
