"""What an answer says of the entity its request picks (`entity: users`, SEMANTICS section 2, docs/design/entities.md): the names
whose values are per entity, which in a request without `entity` are another entity's, and the facts whose rows name none of the
chosen ones. The rows of a fact that names them and leaves the column empty are the data profile's (profile_notes.py)."""
from __future__ import annotations

from .compared import Walked, dims_read
from .model import ENTITY, Model
from .notes import Note
from .request import Query


def entity_notes(model: Model, q: Query, walked: list[Walked], reads: tuple[tuple[str, bool], ...]) -> list[Note]:
    """The notes OTHER_ENTITY of a request answered by the model of one of `entities` (none for the model's own `entity`)."""
    ent = model.entity
    if ent is None or not model.other:
        return []
    out = []
    if names := _per_entity(model, q, walked):
        out.append(Note("OTHER_ENTITY", f"{', '.join(names)}: a value of each of {ent.name}, the entity the request picks; without `entity` the same "
                        f"{'name is a value' if len(names) == 1 else 'names are values'} of each of {model.other}"))
    if facts := [f for f, by_entity in reads if by_entity and f in model.unnamed]:
        out.append(Note("OTHER_ENTITY", f"{', '.join(facts)}: no column names {ent.name} (the fact's `entities`), so the rows belong to none of them: in a "
                        "cohort, a step of life or a life window they are read by their own date, and no trim ranks them"))
    return out


def _per_entity(model: Model, q: Query, walked: list[Walked]) -> list[str]:
    """The model's own names the answer reads whose value is one per entity: dimensions from a measure, of a state, first and
    last values, nested measures per entity, trims and caps."""
    found = dict.fromkeys(m for w in walked for m in _of(model, w))
    for d in dims_read(model, q, walked):
        x = model.dimensions[d]
        if (x.measure or x.state or x.take) and not x.per:
            found[d] = None
    return list(found)


def _of(model: Model, w: Walked) -> list[str]:
    i = w.inst
    ranked = i.trim[0] if i.trim and model.modifiers[i.trim[0]].per in (None, ENTITY) else None
    return [*([i.per[0]] if i.per and ENTITY in model.measures[i.per[0]].pers else []), *([ranked] if ranked else [])]
