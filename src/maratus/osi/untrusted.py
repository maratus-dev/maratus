"""Reading this library's extension from an untrusted Ossie document.

The SQL checks are in checks.py. Entries whose SQL passes are kept (canonical SQL), the rest are left out with a note
that names them, and entries that read a left-out part go with it. A source must be a table's name, and `extends`,
`map` and `except` are not read: they would read files from the machine."""
from __future__ import annotations

import copy
import re
from typing import Any

from ..formula import FormulaError, dimensions_of, parse_formula, parse_reference
from .checks import (
    DROP_SECTIONS,
    Blocked,
    _drop_notes,
    _formula_names,
    canonical_formula,
    canonical_sql,
    check_control,
    check_dimension,
    check_experiment,
    check_fact,
    check_funnel,
    check_measure,
    check_modifier,
    check_table,
)


def _refs(text: Any) -> set[str]:
    if not isinstance(text, str):
        return set()
    try:
        f = parse_formula(text, _formula_names(text))
    except FormulaError:
        return set()
    return {r.name for r in f.refs}


def _uses(text: str, names: set[str]) -> bool:
    return any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", text) for n in names)


def _request_uses(value: Any, names: set[str]) -> bool:
    if isinstance(value, str):
        return _uses(value, names)
    if isinstance(value, dict):
        return any(_request_uses(v, names) for v in value.values())
    if isinstance(value, list):
        return any(_request_uses(v, names) for v in value)
    return False


def _has_dim(text: Any, gone: set[str]) -> bool:
    return bool(gone) and bool(set(dimensions_of(str(text))) & gone)


def _values(section: Any) -> list[Any]:
    return list(section.values()) if isinstance(section, dict) else []


def _section(model: dict[str, Any], name: str) -> dict[str, Any]:
    raw = model.get(name)
    return raw if isinstance(raw, dict) else {}


def _prune(model: dict[str, Any], dropped: dict[str, set[str]], notes: list[str]) -> None:
    """Remove entries that read a part left out, naming what they read, until nothing depends on a removed part."""
    if not any(dropped.values()):
        return
    changed = True
    while changed:
        changed = False
        measures = _section(model, "measures")
        dimensions = _section(model, "dimensions")
        facts = _section(model, "facts")
        modifiers = _section(model, "modifiers")
        funnels = _section(model, "funnels")
        gone_m, gone_d, gone_f = dropped["measure"], dropped["dimension"], dropped["fact"]
        gone_mod, gone_fun, gone_t = dropped["modifier"], dropped["funnel"], dropped["table"]
        gone_all = gone_m | gone_d | gone_mod | gone_fun | gone_t

        orphan_tables: set[str] = set()
        for n, v in list(facts.items()):
            if not isinstance(v, dict):
                continue
            why = n if n in gone_f else str(v.get("table", n)) if v.get("table", n) in gone_t else ""     # the database may have a table of that name
            why = why or next((d for x in (*(v.get(k) for k in ("date", "time", "from", "entity")), *_values(v.get("dates")), *_values(v.get("entities")))
                               for d in dimensions_of(str(x or "")) if d in gone_d), "")
            if why:
                del facts[n]
                dropped["fact"].add(n)
                orphan_tables.add(str(v.get("table", n)))
                notes.append(f"fact {n}: left out (reads {why}, which was left out)")
                changed = True
        model_tables = _section(model, "tables")
        for t, v in list(model_tables.items()):
            if isinstance(v, dict) and isinstance(v.get("groups"), dict) and v["groups"].get("of") in gone_f:
                del model_tables[t]
                gone_t.add(t)
                notes.append(f"table {t}: left out (made of the rows of {v['groups']['of']}, which was left out)")
                changed = True
        for t, v in list(model_tables.items()):
            of = v["union"].get("parts") if isinstance(v, dict) and isinstance(v.get("union"), dict) else None
            read = {str(p.get("table", n)) if isinstance(p, dict) else str(n) for n, p in of.items()} if isinstance(of, dict) else set()
            if isinstance(v, dict) and v.get("table") in gone_t:
                read = {str(v["table"])}
            if read & gone_t:
                del model_tables[t]
                gone_t.add(t)
                notes.append(f"table {t}: left out ({'a union that reads' if of is not None else 'a role of'} {min(read & gone_t)}, which was left out)")
                changed = True
        if gone_t:
            _unjoined(model, gone_t, notes)
        for t in orphan_tables:
            if t not in model_tables and not any(isinstance(f, dict) and str(f.get("table", fn)) == t for fn, f in facts.items()):
                gone_t.add(t)

        for n, v in list(dimensions.items()):
            if not isinstance(v, dict):
                continue
            why = n if n in gone_d else ""
            if not why and "measure" in v:
                ref = parse_reference(str(v["measure"]), frozenset(measures))
                base = ref.name if ref is not None else str(v["measure"]).split("@")[0]
                mods = {m.split("(", 1)[0] for m in ref.mods} if ref is not None else set()
                if base in gone_m:
                    why = base
                elif mods & gone_mod:
                    why = min(mods & gone_mod)
                elif v.get("per") in gone_d:
                    why = str(v.get("per"))
            elif not why and "fact" in v:
                if v.get("fact") in gone_f:
                    why = str(v.get("fact"))
                elif v.get("table") in gone_t:
                    why = str(v.get("table"))
                elif v.get("per") in gone_d:
                    why = str(v.get("per"))
                elif _has_dim(v.get("expr"), gone_d) or _has_dim(v.get("where"), gone_d):
                    why = "a dimension left out"
            elif not why and isinstance(v.get("facts"), dict):
                bad = [f for f in v["facts"] if f in gone_f]
                if bad:
                    if len(bad) == len(v["facts"]):
                        why = bad[0]
                    else:
                        for f in bad:
                            v["facts"].pop(f, None)
                        notes.append(f"dimension {n}: facts {', '.join(bad)} left out (their fact was left out)")
                        changed = True
            elif not why:
                if v.get("table") in gone_t:
                    why = str(v.get("table"))
                elif _has_dim(v.get("expr"), gone_d):
                    why = "a dimension left out"
            if why:
                del dimensions[n]
                dropped["dimension"].add(n)
                notes.append(f"dimension {n}: left out (reads {why}, which was left out)")
                changed = True

        for n, v in list(measures.items()):
            if not isinstance(v, dict):
                continue
            why = n if n in gone_m else ""
            refs = set()
            if not why and ("agg" in v or "fact" in v):
                if v.get("fact") in gone_f:
                    why = str(v.get("fact"))
                elif _has_dim(v.get("expr"), gone_d) or _has_dim(v.get("where"), gone_d):
                    why = "a dimension left out"
                elif _refs(v.get("guard")) & gone_all:
                    why = min(_refs(v.get("guard")) & gone_all)
                else:
                    ref = parse_reference(str(v.get("volume")), frozenset(measures)) if isinstance(v.get("volume"), str) else None
                    if ref is not None and ref.name in gone_m:
                        why = ref.name
            elif not why and ("of" in v or "per" in v):
                ref = parse_reference(str(v.get("of", "")), frozenset(measures))
                if ref is not None and ref.name in gone_m:
                    why = ref.name
                elif v.get("per") in gone_d or (isinstance(v.get("per"), list) and set(v["per"]) & gone_d):
                    why = "a dimension left out"
                elif _refs(v.get("guard")) & gone_all:
                    why = min(_refs(v.get("guard")) & gone_all)
            elif not why:
                refs = _refs(v.get("expr")) | _refs(v.get("guard"))
                if refs & gone_all:
                    why = min(refs & gone_all)
            if why:
                del measures[n]
                dropped["measure"].add(n)
                notes.append(f"measure {n}: left out (reads {why}, which was left out)")
                changed = True

        for n, v in list(modifiers.items()):
            if not isinstance(v, dict):
                continue
            why = n if n in gone_mod else ""
            if not why and isinstance(v.get("filters"), dict) and set(v["filters"]) & gone_d:
                why = min(set(v["filters"]) & gone_d)
            elif not why and _has_dim(v.get("where"), gone_d):
                why = "a dimension left out"
            elif not why and isinstance(v.get("trim"), dict):
                t = v["trim"]
                if t.get("measure") in gone_m:
                    why = str(t.get("measure"))
                elif t.get("per") in gone_d:
                    why = str(t.get("per"))
            elif not why and isinstance(v.get("cap"), dict):
                c = v["cap"]
                if c.get("measure") in gone_m:
                    why = str(c.get("measure"))
                elif c.get("per") in gone_d:
                    why = str(c.get("per"))
            if why:
                del modifiers[n]
                dropped["modifier"].add(n)
                notes.append(f"modifier {n}: left out (reads {why}, which was left out)")
                changed = True

        for n, v in list(funnels.items()):
            if not isinstance(v, dict):
                continue
            why = n if n in gone_fun else ""
            if not why and v.get("fact") in gone_f:
                why = str(v.get("fact"))
            elif not why and (v.get("per") in gone_d or v.get("hold") in gone_d):
                why = str(v.get("per") if v.get("per") in gone_d else v.get("hold"))
            elif not why and (_has_dim(v.get("steps"), gone_d) or _has_dim(v.get("exclude"), gone_d)):
                why = "a dimension left out"
            if why:
                del funnels[n]
                dropped["funnel"].add(n)
                notes.append(f"funnel {n}: left out (reads {why}, which was left out)")
                changed = True

        experiments = _section(model, "experiments")
        for n, v in list(experiments.items()):
            if isinstance(v, dict) and (v.get("table") in gone_t or _uses(str(v.get("where") or ""), gone_all)):
                del experiments[n]
                notes.append(f"experiment {n}: left out (reads a table or fact that was left out)")
                changed = True

        for section, kind in (("controls", "control"), ("saved", "saved request"), ("rollups", "rollup")):
            items = _section(model, section)
            for n, v in list(items.items()):
                if not isinstance(v, dict):
                    continue
                hit: set[str] = set()
                if section == "rollups":
                    hit = set(v.get("measures") or []) & gone_m | set(v.get("dimensions") or []) & gone_d
                elif _request_uses(v.get("request", v), gone_all):
                    hit = {min(gone_all)}
                if hit:
                    del items[n]
                    notes.append(f"{kind} {n}: left out (reads {min(hit)}, which was left out)")
                    changed = True

        text = model.get("min_group")
        if isinstance(text, str) and _refs(text) & gone_m:
            hit_name = min(_refs(text) & gone_m)
            del model["min_group"]
            notes.append(f"min_group: left out (reads {hit_name}, which was left out)")
            changed = True
        parameters = _section(model, "parameters")
        for n, v in list(parameters.items()):
            if isinstance(v, dict) and (v.get("of") in gone_d or v.get("of") in gone_t):
                del parameters[n]
                notes.append(f"parameter {n}: left out (reads a dimension or table that was left out)")
                changed = True


def _unjoined(model: dict[str, Any], gone: set[str], notes: list[str]) -> None:
    """The joins to a table left out go, and an entity whose table it is: the database may have a table of that name."""
    for where, name, what in [(model, "entity", "entity"), *((_section(model, "entities"), n, f"entities.{n}") for n in list(_section(model, "entities")))]:
        if (table := _section(where, name).get("table")) in gone:
            notes.append(f"{what}: left out (its table {table} was left out)")
            del where[name]
    holders = [("entity", _section(model, "entity")), *((f"{kind} {n}", v) for kind, section in (("fact", "facts"), ("table", "tables"), ("entities", "entities"))
                                                       for n, v in _section(model, section).items())]
    for what, v in holders:
        joins = v.get("joins") if isinstance(v, dict) else None
        for t in [t for t in joins if t in gone] if isinstance(joins, dict) else ():
            del v["joins"][t]
            notes.append(f"{what}: joins {t}: left out (the table was left out)")


class Sanitizer:
    """The extension's model, checked for an untrusted import: entries that pass are kept (SQL canonical), others are
    left out with a note that names them, and entries that read a left-out part go with it."""

    def __init__(self, raw: dict[str, Any]):
        self.model = copy.deepcopy(raw)
        self.notes: list[str] = []
        self.dropped: dict[str, set[str]] = {k: set() for k in ("measure", "dimension", "fact", "modifier", "funnel", "table")}

    def run(self) -> tuple[dict[str, Any], list[str]]:
        model = self.model
        for key in DROP_SECTIONS:
            if key in model:
                del model[key]
                self.notes.append(f"model: `{key}` is not read in a document read untrusted; left out")
        if isinstance(model.get("name"), str):
            model["name"] = "".join(c if c.isprintable() else repr(c)[1:-1] for c in model["name"])
        self._section("tables", "table", check_table)
        self._section("facts", "fact", check_fact)
        self._section("dimensions", "dimension", check_dimension)
        self._section("measures", "measure", check_measure)
        self._section("modifiers", "modifier", check_modifier)
        self._section("funnels", "funnel", check_funnel)
        self._section("experiments", "experiment", check_experiment)
        self._section("controls", "control", check_control)
        self._entities()
        self._min_group()
        _prune(model, self.dropped, self.notes)
        return model, self.notes

    def _section(self, section: str, kind: str, check: Any) -> None:
        items = self.model.get(section)
        if not isinstance(items, dict):
            return
        for n, v in list(items.items()):
            if not isinstance(v, dict):
                continue
            try:
                check(v, f"{kind} {n}", self.notes)
            except Blocked as e:
                del items[n]
                self.dropped.setdefault(kind, set()).add(str(n))
                _drop_notes(self.notes, kind, str(n), e)

    def _entities(self) -> None:
        self._axes("entity", self.model.get("entity"))
        others = self.model.get("entities")
        for n, e in others.items() if isinstance(others, dict) else ():
            self._axes(f"entities.{n}", e)

    def _axes(self, what: str, e: Any) -> None:
        if not isinstance(e, dict):
            return
        axes = e.get("axes")
        if not isinstance(axes, dict):
            return
        for n, spec in list(axes.items()):
            if isinstance(spec, str):
                try:
                    axes[n] = canonical_sql(spec)
                except Blocked as err:
                    del axes[n]
                    self.notes.append(f"{what}.axes.{n}: since: {err}; left out")
            elif isinstance(spec, dict) and isinstance(spec.get("since"), str):
                try:
                    spec["since"] = canonical_sql(spec["since"])
                except Blocked as err:
                    del axes[n]
                    self.notes.append(f"{what}.axes.{n}: since: {err}; left out")

    def _min_group(self) -> None:
        text = self.model.get("min_group")
        if not isinstance(text, str):
            return
        try:
            self.model["min_group"] = canonical_formula(text)
        except Blocked as e:
            del self.model["min_group"]
            self.notes.append(f"min_group: {e}; left out")


def clean_model(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The extension's model read untrusted: its passing parts, and the notes of those left out."""
    return Sanitizer(raw).run()


def clean_measure_entry(name: str, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """A measure entry stored in a metric's own extension, read untrusted: the checked entry or the reason it is left
    out (None: the core's metric is read instead)."""
    out = copy.deepcopy(entry)
    try:
        check_measure(out, f"measure {name}", [])
    except Blocked as e:
        return None, str(e)
    return out, None


def clean_dimension_entry(name: str, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """A dimension entry stored in a field's own extension, read untrusted: the checked entry or the reason it is left
    out (None: the core's field is read instead)."""
    out = copy.deepcopy(entry)
    notes: list[str] = []
    try:
        check_dimension(out, f"dimension {name}", notes)
    except Blocked as e:
        return None, str(e)
    return out, None

