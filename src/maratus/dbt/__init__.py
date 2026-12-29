"""A draft of a model from a dbt project: `target/manifest.json` read as a file of data (docs/imports.md, docs/design/dbt.md). Nothing of dbt is installed or run,
no database is asked. What the project does not say is not guessed: it is a note, at the top of the YAML.

    from maratus.dbt import from_dbt
    draft = from_dbt("target/manifest.json")          # draft.model, draft.notes, draft.yaml()
"""
from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..model import ModelError
from ..model import build as build_model
from ..osi.ident import ident
from ..osi.read import printable
from .manifest import Link, Project, Relation, plain
from .semantic import Metrics

SECTIONS = {"dimension": "dimensions", "measure": "measures", "modifier": "modifiers", "fact": "facts"}


class DbtError(ValueError):
    """The file is no manifest of a dbt project, or nothing of a model is in it."""


@dataclass(frozen=True, slots=True)
class DbtDraft:
    """The model as YAML holds it, and what was not taken and why."""
    model: dict[str, Any]
    notes: tuple[str, ...]

    def yaml(self) -> str:
        head = ["# A draft from a dbt project by maratus (python -m maratus dbt import): read it before you use it."]
        if self.notes:
            head += ["# Not taken, or to be decided:", *(f"#   - {n}" for n in self.notes)]
        return "\n".join(head) + "\n" + yaml.safe_dump(self.model, sort_keys=False, allow_unicode=True, width=160)


def from_dbt(source: str | Path | Mapping[str, Any]) -> DbtDraft:
    """The draft of a model from a manifest: its path, or the mapping parsed."""
    raw = source if isinstance(source, Mapping) else _parsed(Path(source))
    if not isinstance(raw.get("nodes"), dict) or not isinstance(raw.get("metadata"), dict):
        raise DbtError("no manifest of a dbt project: `nodes` and `metadata` are not there"
                       + (" (this is semantic_manifest.json: give target/manifest.json, beside it)" if "project_configuration" in raw else ""))
    project = Project(raw)
    metrics = Metrics(project)
    project.settle()
    draft = _Draft(project, metrics)
    return DbtDraft(draft.model(), tuple(dict.fromkeys(printable(n) for n in project.notes)))


def _parsed(path: Path) -> Mapping[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as e:
        raise DbtError(f"{path}: not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise DbtError(f"{path}: no manifest of a dbt project")
    return raw


class _Draft:
    def __init__(self, project: Project, metrics: Metrics):
        self.p, self.m, self.notes = project, metrics, project.notes
        self.tables: dict[str, dict[str, Any]] = {}

    def model(self) -> dict[str, Any]:
        """The sections, each entry one the loader takes: what it refuses is left out, with its words."""
        semantic = {s.relation.id for s in self.m.models.values()}
        links = self._links()
        taken = {*semantic, *(i for x in links for i in (x.frm, x.to)), *(r.id for r in self.p.relations.values() if r.key or r.values)}
        for r in self.p.relations.values():
            if r.id in taken:
                self.tables[r.table] = {**({"key": r.key} if r.key else {}), "source": r.source}
        self.m.read()
        if not semantic:
            self._without_semantics({x.to for x in links}, {x.frm for x in links})
        self._settle({"tables": self.tables, "facts": self.m.facts})
        self._join(links)
        self.p.unread(taken)
        name = ident(str(self.p.raw["metadata"].get("project_name") or "model"))
        out: dict[str, Any] = {"name": name, "tables": self.tables, "facts": self.m.facts, "dimensions": self.m.dimensions, "measures": self.m.measures, "modifiers": self.m.modifiers}
        if not self.tables:
            raise DbtError("nothing of a model in the project: no unique, relationships or accepted_values test, no constraint, no semantic model")
        self._settle(out)
        used = json.dumps(out["measures"])
        out["modifiers"] = {n: v for n, v in out["modifiers"].items() if f"@{n}" in used}
        self.notes.append("to say by hand: `entity`, whose lives are counted (its table, key and the date a life starts), for cohorts, @D30, retention and trims; dbt has no place for it")
        return {k: v for k, v in out.items() if v}

    # joins

    def _links(self) -> list[Link]:
        """The joins onto a key; one onto a column nobody says is unique is told."""
        out: dict[tuple[str, str, str], Link] = {}
        for x in self.p.links:
            frm, to = self.p.relations[x.frm], self.p.relations[x.to]
            what = f"join {frm.table}.{x.column} -> {to.table}.{x.key} ({x.said})"
            if to.key is None:
                self.notes.append(f"{what}: nothing says {x.key} is unique in {to.table} (a `unique` test, a primary key): a join by a column that repeats counts rows twice; not read")
            elif to.key != x.key:
                self.notes.append(f"{what}: the key of {to.table} is {to.key}, and a table is joined by its key; not read")
            elif not plain(x.column):
                self.notes.append(f"{what}: {x.column} is no plain name of a column; not read")
            elif x.frm == x.to and x.column == x.key:
                continue
            else:
                out.setdefault((x.frm, x.column, x.to), x)
        return list(out.values())

    def _join(self, links: list[Link]) -> None:
        """The joins written on their tables; two from one table to another are roles, named after their columns; one that makes a second way to a table, or a circle, is left out."""
        ways: list[tuple[str, str, str]] = []
        for x in links:
            frm, to = self.p.relations[x.frm], self.p.relations[x.to]
            target = to.table
            if x.frm == x.to or sum(1 for y in links if (y.frm, y.to) == (x.frm, x.to)) > 1:
                target = self._role(frm, to, x.column)
                self.notes.append(f"table {target}: a role of {to.table}, joined by {frm.table}.{x.column}; its dimensions are read as {target}__<dimension>")
            ways.append((frm.table, target, x.column))
        counted = {f.get("table", n) for n, f in self.m.facts.items()}
        ways.sort(key=lambda w: w[0] not in counted)                  # a fact's own joins first
        for t, target, column in ways:
            self.tables[t].setdefault("joins", {})[target] = column
        if self._refused() is None:
            return
        for t, target, _ in ways:
            del self.tables[t]["joins"][target]
        for t, target, column in ways:
            self.tables[t]["joins"][target] = column
            if (why := self._refused()) is not None:
                del self.tables[t]["joins"][target]
                self.notes.append(f"join {t}.{column} -> {target}: {why}; not read")
        for v in self.tables.values():
            if v.get("joins") == {}:
                del v["joins"]

    def _role(self, frm: Relation, to: Relation, column: str) -> str:
        name = re.sub(r"_(id|key|sk|fk)$", "", column, flags=re.IGNORECASE)
        if name in self.tables or name in self.m.facts:
            name = f"{frm.table}_{name}"
        self.tables[name] = {"table": to.table, "key": to.key}
        return name

    def _refused(self) -> str | None:
        try:
            build_model({"tables": copy.deepcopy(self.tables), "facts": copy.deepcopy(self.m.facts)})
        except ModelError as e:
            return str(e)
        return None

    # what the loader takes

    def _without_semantics(self, pointed: set[str], pointing: set[str]) -> None:
        """A project without semantic models: a fact for each table with one date, its rows counted; a dimension for each column with a list of values."""
        for r in self.p.relations.values():
            if r.table not in self.tables:
                continue
            for column, (values, closed) in r.values.items():
                name = ident(f"{r.table}_{column}" if ident(column) in self.m.dimensions else column)
                self.m.dimensions[name] = {"table": r.table, **({"expr": column} if name != column else {}), "values" if closed else "examples": list(values)}
            event = r.raw.get("config", {}).get("event_time") if isinstance(r.raw.get("config"), dict) else None
            dates = [str(event)] if plain(event) else r.dates
            if r.id in pointed and r.id not in pointing and not plain(event):
                continue                       # a table others look things up in
            if len(dates) == 1:
                self.m.facts[r.table] = {"date": dates[0]}
                self.m.measures[f"{r.table}_count"] = {"fact": r.table, "agg": "count", "description": f"rows of {r.table}"}
            elif dates:
                self.notes.append(f"table {r.table}: a fact by which of {', '.join(dates)}? Write `facts: {{{r.table}: {{date: ...}}}}`")
            elif r.id in pointing:
                self.notes.append(f"table {r.table}: which column dates its rows is not said (no `event_time`, no `data_type` of a date): write `facts: {{{r.table}: {{date: ...}}}}`")
        if self.m.facts:
            self.notes.append("the project has no semantic models: what is summed is not said; a fact has a count of its rows, add the measures; "
                              "then `check` them on the data: a table of order lines often has the order's own amounts on each line, and a sum adds them once a line")

    def _settle(self, out: dict[str, Any]) -> None:
        for _ in range(2000):
            try:
                build_model(copy.deepcopy(out))
                return
            except ModelError as e:
                m = re.match(r"(dimension|measure|modifier|fact) ([^:]+):", str(e))
                section = SECTIONS[m[1]] if m else ""
                if m is None or m[2] not in out.get(section, {}):
                    raise DbtError(f"the model read from the project does not load: {e}") from e
                del out[section][m[2]]
                self.notes.append(f"{e}; left out")


__all__ = ["DbtDraft", "DbtError", "from_dbt"]
