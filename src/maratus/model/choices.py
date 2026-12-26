"""Several entities of one model (SEMANTICS section 2): `entity` is the one a request that names none counts, `entities` the
others (the users beside their organisations). A request picks one by name, and is compiled against a model built with that
one in the place of `entity`: every module that reads Model.entity and Fact.entity reads the chosen one's and needs no word
of the others. What the model writes that the chosen entity cannot have (a trim by a measure whose rows name none of them)
is left out of that model with the reason, and a request that names it is refused with it (docs/design/entities.md)."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .error import ModelError
from .keys import _key_column, _mapping
from .objects import Entity, Fact, Model

ALONE = ("experiments", "controls", "saved", "rollups", "samples")     # read under the model's `entity` only
NAMED = re.compile(r"(measure|dimension|modifier|funnel) ([A-Za-z_]\w*)")
SECTION = {"measure": "measures", "dimension": "dimensions", "modifier": "modifiers", "funnel": "funnels"}


@dataclass(frozen=True, slots=True)
class Entities:
    """The entities of a model by name, `main` that of `entity`, and the one it is built for (`chosen`)."""
    every: dict[str, Entity]
    main: str | None = None
    chosen: str | None = None

    @property
    def entity(self) -> Entity | None:
        return None if self.chosen is None else self.every[self.chosen]

    @property
    def tables(self) -> frozenset[str]:
        """The tables of entities, when the model declares several: a fact with a column of its own for one is joined to it by that column."""
        return frozenset(e.table for e in self.every.values()) if len(self.every) > 1 else frozenset()


def fact_columns(name: str, v: dict[str, Any], entities: Entities) -> dict[str, str]:
    """Entity -> the fact's column that holds its key: `entity` for the model's own, `entities` for the others."""
    given = _mapping(v.get("entities"), f"fact {name}: entities")
    others = [n for n in entities.every if n != entities.main]
    if given and not others:
        raise ModelError(f"fact {name}: entities: the model declares one entity; the others are written in the model's `entities`")
    out = {} if v.get("entity") is None or entities.main is None else {entities.main: _key_column(v["entity"], f"fact {name}: entity")}
    for n, column in given.items():
        if n not in others:
            raise ModelError(f"fact {name}: entities: {n!r} is " + ("the model's `entity`: write its column in `entity` of the fact" if n == entities.main
                             else f"none of the model's `entities` ({', '.join(others)})"))
        out[n] = _key_column(column, f"fact {name}: entities.{n}")
    return out


def linked(name: str, table: str, joins: dict[str, str], columns: dict[str, str], entities: Entities) -> dict[str, str]:
    """The fact's joins with those its entity columns make: to the table of every entity it names but the chosen one, whose
    row it reaches by its entity column."""
    if not entities.tables:
        return joins
    out = dict(joins)
    for n, column in columns.items():
        t = entities.every[n].table
        if out.get(t, column) != column:
            raise ModelError(f"fact {name}: joins {t} by {out[t]}, and its {n} are named by {column}: two links to one table; declare a role of it "
                             f"in `tables` for one of them (e.g. other_{t}: {{table: {t}, key: ...}})")
        if n == entities.chosen:
            out.pop(t, None)
        elif t != table:
            out[t] = column
    return out


def of_changes(columns: dict[str, str], key: str) -> dict[str, str]:
    """The entity columns of a fact of changes: its table keeps the key alone of the columns that name entities."""
    return {n: c for n, c in columns.items() if c == key}


def going_along(f: Fact, main: str | None) -> Fact:
    """A row's `previous`, `next` and `counters` go along the column the model wrote them for, whichever entity a request picks."""
    return replace(f, previous_per=(main,)) if main and f.along and not f.previous_per and f.entity != main else f


Build = Callable[[dict[str, Any], str, dict[str, str]], Model]        # (the model's YAML, the entity, what is left out and why)


def unnamed(raw: dict[str, Any], facts: dict[str, Fact]) -> tuple[str, ...]:
    """The facts whose rows name an entity of the model and not the one it is built for."""
    named = {n for n, v in _mapping(raw.get("facts"), "facts").items() if v.get("entity") is not None or v.get("entities")}
    return tuple(n for n, f in facts.items() if f.entity is None and (f.of or n) in named)


def choices(raw: dict[str, Any], entities: Entities, build: Build) -> dict[str, Model]:
    """Name -> the model of a request that picks this entity."""
    plain = {k: v for k, v in raw.items() if k not in ALONE}
    return {n: _choice(n, plain, build) for n in entities.every if n != entities.main}


def _choice(entity: str, raw: dict[str, Any], build: Build) -> Model:
    """The model built for one of `entities`. It was built for `entity` before, so what fails now fails for this entity: a
    measure, dimension, modifier or funnel is left out with the reason, then what reads it; anything else is an error."""
    lost: dict[str, str] = {}
    while True:
        try:
            return build(raw, entity, lost)
        except ModelError as e:
            text = str(e)
            m = NAMED.match(text)
            section = SECTION[m[1]] if m else ""
            if m is None or m[2] not in (raw.get(section) or {}):
                raise ModelError(f"entities: {entity}: {text}") from e
            read = next((n for n in lost if n != m[2] and re.search(rf"\b{n}\b", text)), None)
            lost[m[2]] = f"it reads {read}: {lost[read]}" if read else text.removeprefix(m[0]).lstrip(": ")
            raw = {**raw, section: {k: v for k, v in raw[section].items() if k != m[2]}}
