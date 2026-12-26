"""An entity without a life (SEMANTICS section 2): `entity` without `anchor`. Its table counts, trims, nests and labels as any entity's; what
reads the day a life starts is refused, by the model when it is loaded (here) and by a request (builder/cohorts.py, lifeless)."""
from __future__ import annotations

from ..formula import parse_reference
from .calendars import Calendar
from .checks import refs_under
from .entities import no_life
from .objects import Model, ModelError
from .refs import LIFECYCLE, STATES, each_of, life_grain, life_window, named_mods


def has_events(model: Model) -> bool:
    """Whether some count measure counts rows of the entity on their dates: @each may name it, and lives start on those rows."""
    return any(x.base and x.agg == "count" and not x.funnel and x.on not in (*STATES, "ended") and (f := model.facts[str(x.fact)]).entity and f.date
               for x in model.measures.values())


def reads_lives(model: Model) -> bool:
    """Whether a request may read a life of the entity at all: from its anchor, or from events of it."""
    return model.entity is not None and (model.entity.anchor is not None or has_events(model))


def of_a_life(calendar: Calendar, key: str) -> bool:
    """Whether a key of `per` or `by` is read from a life: a step of life, a cohort's date, a stage."""
    return bool(life_grain(key)) or key.startswith(LIFECYCLE) or any(key.startswith(p) and calendar.unit(key[len(p):]) is not None for p in ("cohort_", "stage_"))


def check_lives(model: Model) -> None:
    """A model whose entity has no anchor says nothing that reads one: a life window on a fact of the entity (but around events,
    @each), and a nested measure per a step of life, a cohort key or a stage. In its measures and its dimensions from measures."""
    ent = model.entity
    if ent is None or ent.anchor is not None:
        return
    names = frozenset(model.measures)
    asked: list[tuple[str, str, tuple[str, ...]]] = [(f"measure {n}", n, ()) for n in model.measures]
    for d in model.dimensions.values():
        if d.measure and (r := parse_reference(d.measure, names)):
            asked.append((f"dimension {d.name}", r.name, tuple(r.mods)))
    for what, name, mods in asked:
        for n, ms in refs_under(model, name, mods):
            x = model.measures[n]
            if key := next((k for k in x.pers if of_a_life(model.calendar, k)), None) if x.nested else None:
                raise ModelError(f"{what}: {no_life(f'per {key}', ent)}")
            said = named_mods(ms, model.modifiers)
            life = next((m for m in said if life_window(m)), None)
            if life and not any(each_of(m) for m in said) and any(_lives(model, b) for b, _ in refs_under(model, n)):
                raise ModelError(f"{what}: {no_life(f'the life window @{life}', ent)}")


def _lives(model: Model, name: str) -> bool:
    """Whether a base measure's rows lie on days of their entity's life."""
    x = model.measures[name]
    return x.base and x.life and bool(model.facts[str(x.fact)].entity)
