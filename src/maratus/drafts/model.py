"""The plan of the draft as a model's mapping, each entry with what it came from (a comment above it in the YAML), and
the build that keeps only what loads: an entry a ModelError names is left out, with the error, and the model is built
again (entries that need it go the same way)."""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

from ..model import Model, ModelError, build
from .mine import Plan

SECTIONS = ("tables", "entity", "facts", "dimensions", "measures", "modifiers", "controls")
CULPRIT = re.compile(r"^(?:[^:]*:\d+: )?(table|fact|dimension|measure|modifier|control)s? ([A-Za-z_][\w.]*)\b")


@dataclass(frozen=True, slots=True)
class Dropped:
    section: str
    name: str
    error: str


def model_of(plan: Plan) -> dict[str, Any]:
    """The model's mapping: tables with their keys and joins, the entity, facts, dimensions, measures, modifiers, controls."""
    entity = plan.entity
    tables: dict[str, dict[str, Any]] = {}
    facts: dict[str, dict[str, Any]] = {}
    for f in plan.facts.values():
        facts[f.name] = {"table": f.table, "date": f.date}
        if entity and f.table in plan.entity_columns:
            facts[f.name]["entity"] = plan.entity_columns[f.table]
        elif entity and _has(plan, f.table, entity["key"]):
            facts[f.name]["entity"] = entity["key"]
    by_table = {f.table: f.name for f in plan.facts.values()}
    entity_joins: dict[str, str] = {}
    for j in plan.joins:
        many, one = j.edge.many, j.edge.one
        if one.table in plan.roles:                              # a role: the same table under another name
            tables.setdefault(one.table, {})["table"] = plan.roles[one.table].table
        tables.setdefault(one.table, {})["bridge" if j.edge.bridge else "key"] = one.name
        if entity and one.table == entity["table"] and many.name == plan.entity_columns.get(many.table, entity["key"]) and many.table in by_table:
            continue                                          # a fact reaches its entity's row by its entity column
        if entity and many.table == entity["table"]:             # the entity's: every fact with the entity reaches them
            entity_joins[one.table] = many.name
        elif entity and j.edge.bridge and many.table in by_table and many.name == plan.entity_columns.get(many.table, entity["key"]):
            entity_joins[one.table] = entity["key"]               # a bridge by the entity's key (a semi-join's): the entity's, as its key
        elif many.table in by_table:                             # a fact's own joins, for its own rows only
            facts[by_table[many.table]].setdefault("joins", {})[one.table] = many.name
        else:
            tables.setdefault(many.table, {}).setdefault("joins", {})[one.table] = many.name
    out: dict[str, Any] = {"name": "draft"}
    if tables := {t: v for t, v in tables.items() if v}:
        out["tables"] = tables
    if entity:
        out["entity"] = dict(entity) | ({"joins": entity_joins} if entity_joins else {})
    out["facts"] = facts
    out["dimensions"] = {d.name: {"table": d.table, **({} if d.expr == d.name else {"expr": d.expr})} for d in plan.dims.values()}
    measures: dict[str, Any] = {}
    for a, name in plan.bases.items():
        if a.of is not None:
            measures[name] = plan.nested[a]
            continue
        measures[name] = {"fact": plan.facts[a.fact].name, "agg": a.agg, **({"expr": a.expr} if a.expr else {}), **({"where": a.where} if a.where else {})}
    measures.update(plan.inner)
    for versions in plan.defs.values():
        for d in versions:
            if not plan.is_base(d):
                measures[d.name] = plan.entry(d)
    out["measures"] = measures
    if plan.mods:
        out["modifiers"] = {m.name: m.entry() for m in plan.mods.values()}
    if plan.controls:
        out["controls"] = {c.name: {"request": c.request, "sql": c.sql} for c in plan.controls}
    return out


def _has(plan: Plan, table: str, column: str) -> bool:
    return column in plan.columns.get(table, ())


def loaded(raw: dict[str, Any]) -> tuple[dict[str, Any], Model | None, list[Dropped]]:
    """The model built, after leaving out every entry a ModelError names (and what then fails without it)."""
    raw = copy.deepcopy(raw)
    dropped: list[Dropped] = []
    for _ in range(sum(len(raw.get(s) or {}) for s in SECTIONS) + 2):
        try:
            return raw, build(copy.deepcopy(raw)), dropped
        except ModelError as e:
            text = str(e)
            m = CULPRIT.match(text)
            if text.startswith("entity") and "entity" in raw:
                del raw["entity"]
                for f in (raw.get("facts") or {}).values():
                    f.pop("entity", None)
                dropped.append(Dropped("entity", "entity", text))
                continue
            section = f"{m[1]}s" if m and m[1] != "fact" else "facts" if m else ""
            if not m or m[2] not in (raw.get(section) or {}):
                dropped.append(Dropped("model", "draft", text))
                return raw, None, dropped
            del raw[section][m[2]]
            dropped.append(Dropped(section, m[2], text))
    return raw, None, dropped
