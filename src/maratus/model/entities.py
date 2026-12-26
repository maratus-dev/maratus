"""The objects of a model's entity: Entity (whose cohorts are counted) and Axis (a second time axis of it)."""
from __future__ import annotations

from dataclasses import dataclass, field

from .refs import AxisUnit
from .zones import UTC, column_at


@dataclass(frozen=True, slots=True)
class Axis:
    """A second time axis of the entity (Looker's duration dimension group): how far a row lies from a date of its entity,
    in whole units, floored: `course: {since: course_start}` gives `course_day` (0 on that day, -1 the day before) and
    `course_week` (0 for days 0..6, -1 for days -7..-1); `course_hour` counts whole hours from the moment `since` holds."""
    name: str
    since: str                       # SQL over the entity table's columns: a date or a timestamp
    units: tuple[AxisUnit, ...]

    def key(self, unit: AxisUnit) -> str:
        return f"{self.name}_{unit}"


@dataclass(frozen=True, slots=True)
class Entity:
    """Whose cohorts are counted: one row per entity, with the date its life starts (the anchor; None: it has no life,
    and what reads one is refused, model/lives.py).

    `joins` are attributes of the entity kept in other tables (the campaign that brought a customer): every fact with an
    entity reaches them through the entity's row, and on through their own `joins`. `anchors` are other days a life can
    start (sign-up, the first purchase): name -> column of the entity table; a request picks one, and `anchor` is then its column.
    """
    table: str
    key: str
    anchor: str | None
    joins: dict[str, str] = field(default_factory=dict)   # table -> column of the entity table that holds its key
    anchors: dict[str, str] = field(default_factory=dict)  # name -> column of the entity table: a request's `anchor`
    # steps of life of the model's own (life_fortnight: 14 days a step; life_bracket: brackets of days (first, last | None))
    steps: dict[str, int | tuple[tuple[int, int | None], ...]] = field(default_factory=dict)
    axes: dict[str, Axis] = field(default_factory=dict)    # second time axes: days (hours, weeks) since a date of the entity
    present: str | None = None                             # a state fact whose open rows say when an entity is present (entity.present)
    hash: str | None = None                                # the column with the hash of the key a sample reads (8 hex digits of its md5)
    zone: str = UTC                                        # the model's time zone, and the columns of the entity table that
    zoned: frozenset[str] = frozenset()                    # hold instants: an anchor among them is read as its local time
    name: str = ""                                         # what a request's `entity` calls it: its table's name for the model's own
    each: str | None = None                                # under @each(measure) only (each.py): lives start on each row it counts

    def anchor_at(self, alias: str) -> str | None:
        """The anchor's column on the entity's row `alias`, as its wall-clock time in the model's zone when it holds instants; None without one."""
        return None if self.anchor is None else column_at(alias, self.anchor, self.zone, self.zoned)

    @property
    def own_keys(self) -> list[str]:
        """The keys of `by` the entity adds besides the built-in ones: its steps of life and the keys of its axes."""
        return [*self.steps, *(a.key(u) for a in self.axes.values() for u in a.units)]

    @property
    def anchor_name(self) -> str | None:
        """The name of the anchor in use, when `anchors` names its column."""
        return next((n for n, c in self.anchors.items() if c == self.anchor), None)


def no_life(what: str, ent: Entity) -> str:
    """The refusal: `what` reads the day a life starts, and the entity declares none; what to write."""
    return (f"{what} is read from the day each life starts, and the model's entity, {ent.table}, declares none: name a date column of "
            f"{ent.table} in `entity` (anchor: signup_date), or ask without it")
