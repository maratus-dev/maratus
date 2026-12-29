"""A fact that declares no entity while its table has a column that names one (`entity: member_id` forgotten).

A fact without an entity is read by its rows' own dates in a cohort and a life window (SEMANTICS section 4): right for ad spend, which is nobody's, and a wrong
number with no word for payments. The two are told apart by the table: a column named as the entity's key, or the one by which another fact of the same table
names the entity, or, of a key every table has one of (`id`), the one named after the entity's table and that key (`user_id` for users). `check` asks the database for the column, an answer looks in the data profile's catalog (no query of its own). `entity: null` says that the rows
are nobody's on purpose, and `life: false` says it of one measure: then nothing is told."""
from __future__ import annotations

from collections.abc import Callable, Sequence

from .builder.samples import _bases
from .compared import Walked
from .model import Entity, Fact, Model
from .model.joined import JOINED, as_written
from .model.refs import COHORT, IDENT
from .model.sources import source_of
from .notes import Note
from .request_query import Query
from .resolve import _show

# keys every table may have one of its own by: payments.id is the payment's, not the member's
ANY_TABLES = frozenset({"id", "_id", "key", "pk", "sk", "uuid", "guid", "code", "name", "number"})
LAYERS = ("dim_", "stg_", "raw_", "src_")          # what a warehouse puts before the name of a table


def _named(model: Model, f: Fact, has: Callable[[str], bool]) -> tuple[str, str] | None:
    """(column, why) of the column that looks like the entity's in the table of a fact that declares none and does not say it is meant."""
    ent = model.entity
    if ent is None or f.entity or f.nobodys or f.changes is not None:       # a fact of changes takes its entity from the fact it is made of
        return None
    beside = next((g for g in model.facts.values() if g.entity and model.source(g.table) == model.source(f.table)), None)
    if beside is not None and beside.entity:
        return beside.entity, f"by which the fact {beside.name} of the same table names the entity"
    return next(((c, why) for c, why in _likely(model, ent) if has(c)), None)


def _likely(model: Model, ent: Entity) -> list[tuple[str, str]]:
    """(column, why) of the names that say a row is one entity's: the key's own, and without its `_id`; for a key any table may have, the entity's table and the key."""
    key = ent.key.lower()
    if key not in ANY_TABLES:
        return [(ent.key, f"named as the key of {ent.table}"), *([(key[:-3], f"named as the key of {ent.table}, {ent.key}, without its _id")] if len(key) > 3 and key.endswith("_id") else [])]
    found: dict[str, None] = {}
    for name in (ent.table, source_of(model, ent.table).rsplit(".", 1)[-1].strip('"')):
        name = name.lower()
        for bare in dict.fromkeys((name, next((name.removeprefix(x) for x in LAYERS if name.startswith(x)), name))):
            for one in (*_singular(bare), bare):
                found |= {f"{one}_{key.strip('_')}": None, f"{one}{key.strip('_')}": None}
    return [(c, f"named after {ent.table} and its key {ent.key}") for c in found if IDENT.fullmatch(c)]


def _singular(name: str) -> tuple[str, ...]:
    """The name of one of a table's rows, by the plain rules of English: companies, addresses, users."""
    if name.endswith("ies"):
        return (f"{name[:-3]}y", name[:-1])       # companies; movies
    if name.endswith(("sses", "xes", "ches", "shes")):
        return (name[:-2],)
    return (name[:-1],) if name.endswith("s") and not name.endswith("ss") else ()


def _advice(f: Fact, column: str) -> str:
    line = f'"{as_written(column)}"' if column.startswith(JOINED) else column
    return (f"if {column} says whose a row is, write `entity: {line}` in the fact {f.name}; if its rows are nobody's (as ad spend is), "
            "write `entity: null` there")


def undeclared(model: Model, f: Fact, has: Callable[[str], bool]) -> str | None:
    """What `check` says of a fact; None where nothing is to be said (the entity's table dated by the anchor: its own dates are the cohort's). `has`: whether the
    fact's table has a column."""
    own = [x for x in model.measures.values() if x.base and x.fact == f.name]
    ent = model.entity
    if ent is None or model.is_anchor_fact(f) or own and not any(x.life for x in own) or (found := _named(model, f, has)) is None:
        return None
    column, why = found
    does = (f"a cohort and a life window (@D30) count its rows by their own dates, not from the day a life in {ent.table} starts" if ent.anchor is not None and f.date else
            "no trim ranks its rows and no value per entity counts them")
    return f"fact {f.name}: it declares no entity, and its table has the column {column}, {why}: {does}; {_advice(f, column)}"


def own_dated(model: Model, q: Query, walked: Sequence[Walked]) -> tuple[tuple[str, str], ...]:
    """(fact, measure) of what the statement counts in a cohort or a life window by the rows' own dates, the fact having no entity. Not the entity's own table
    dated by the anchor, whose dates are the cohort's, nor a measure that says so itself (`life: false`); by a step of life such a fact has no value (NO_LINK)."""
    cohorts, steps = q.cohort is not None or any(k.startswith(COHORT) for k in q.by), any(k in model.steps for k in q.by)
    out: dict[tuple[str, str], None] = {}
    for w in walked:
        i = w.inst
        per = i.per is not None and any(k.strip().startswith(COHORT) for k in i.per[2].split(","))
        if not (i.life or w.asked and cohorts or per) or w.asked and steps:
            continue
        for m in _bases(model, i.measure):
            f = model.facts[m.fact] if m.fact else None
            if f is not None and f.date and not f.entity and m.life and not model.is_anchor_fact(f):
                out[f.of or f.name, _show(i)] = None
    return tuple(out)


def undeclared_notes(model: Model, columns: Sequence[tuple[str, str, str]], read: Sequence[tuple[str, str]]) -> list[Note]:
    """ENTITY_NOT_DECLARED of the facts an answer read so (`read`: own_dated), one a fact; `columns`: (table, column, type) by the data profile's catalog."""
    if model.entity is None or model.other is not None:         # an entity the request picked: OTHER_ENTITY says it
        return []
    out, there = [], {(t, c.lower()) for t, c, _ in columns}
    for name in dict.fromkeys(f for f, _ in read):
        f = model.facts[name]
        if (found := _named(model, f, lambda c, t=f.table: (t, c.lower()) in there)) is None:      # type: ignore[misc]
            continue
        column, why = found
        out.append(Note("ENTITY_NOT_DECLARED", f"{', '.join(dict.fromkeys(m for g, m in read if g == name))}: the fact {name} declares no entity, so its rows are counted by "
                        f"their own dates, not from the day a life in {model.entity.table} starts; but its table has the column {column}, {why}: "
                        f"{_advice(f, column)}"))
    return out
