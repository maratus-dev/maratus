"""Columns of time that are each on a clock of their own: a table's `zone` (`flights: {zone: {dep_at: "{origin_zone}", arr_at: "{dest_zone}"}}`),
the zone of a column read off the row or a table it joins (SEMANTICS section 15, docs/design/row-zones.md).

Such a column is a moment: read alone it is the wall clock of its own zone, whatever the model's zone or a request's; the time between two
such columns, and which of them is earlier, are of the moments. The engine adds to the table, as it adds a session, the columns this needs
(row_zones_sql.py): the zone, the wall clock of a column that holds instants, and the wall clock in UTC of every one."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, assert_never

from ..formula import FormulaError, dimensions_of, fill, qualify
from .refs import IDENT

if TYPE_CHECKING:
    from .facts import Hop
    from .objects import Model

Held = Literal["instant", "wall"]        # what the column holds: an instant (`zoned`), or the time the clock of its place showed
IN_UTC = "utc__"          # the columns the engine adds that hold a moment as its wall clock in UTC


@dataclass(frozen=True, slots=True)
class RowZone:
    """A column of a table of the database whose clock is that of a zone of the row's own."""
    column: str
    zone: str                       # SQL over the table's row and the tables of `hops`, each under its own name
    held: Held
    hops: tuple[Hop, ...] = ()      # the joins that reach the tables `zone` reads

    @property
    def zone_name(self) -> str:
        """The column the engine adds that holds the zone."""
        return f"zone__{self.column}"

    @property
    def utc_name(self) -> str:
        """The column the engine adds that holds the moment, as its wall clock in UTC."""
        return f"{IN_UTC}{self.column}"

    @property
    def local_name(self) -> str:
        """The column that holds the wall clock of the zone: the column itself when it holds that."""
        match self.held:
            case "instant":
                return f"local__{self.column}"
            case "wall":
                return self.column
            case _ as never:
                assert_never(never)


def zones_written(table: str, value: Any) -> dict[str, str]:
    """A table's `zone` as written: column -> SQL of its zone."""
    from .objects import ModelError
    from .zones import UTC, ZONE_NAME
    what = f"table {table}: zone"
    if value is None:
        return {}
    if not isinstance(value, dict) or not value:
        raise ModelError(f'{what}: a mapping of columns of time to their zones, e.g. {{sold_at: tz}} (a column of the row) or {{dep_at: "{{origin_zone}}"}} (a dimension it reaches)')
    out = {}
    for column, text in value.items():
        if not isinstance(column, str) or not IDENT.fullmatch(column):
            raise ModelError(f"{what}: expected the name of a column, got {column!r}")
        if not isinstance(text, str) or not text.strip():
            raise ModelError(f"{what}.{column}: a column that holds the name of a zone, a {{dimension}} or SQL over them, got {text!r}")
        if ZONE_NAME.fullmatch(text) and ("/" in text or text == UTC):
            raise ModelError(f"{what}.{column}: {text} is the name of a zone, and SQL is read here: one zone for every row is written in quotes, \"'{text}'\"")
        out[column] = text.strip()
    return out


def row_zones_of(model: Model, tables: Mapping[str, Any]) -> dict[str, tuple[RowZone, ...]]:
    """The `zone` of every table of the model (`tables`: as written), its zones reached and checked."""
    from .objects import ModelError
    out: dict[str, tuple[RowZone, ...]] = {}
    for t, v in tables.items():
        written = zones_written(t, v.get("zone") if isinstance(v, dict) else None)
        if not written:
            continue
        if t in model.sources:
            raise ModelError(f"table {t}: zone: {t} is a role of {model.sources[t]}, whose rows it reads: say the zones on {model.sources[t]}")
        if model.is_derived(t) or t in model.hierarchies:
            raise ModelError(f"table {t}: zone: the engine makes this table from a fact's rows: say the zones on the table of that fact")
        if model.entity is not None and model.entity.table == t:
            raise ModelError(f"table {t}: zone: a life that starts in a zone of its own is not built: keep the local day of the {model.entity.name} in a column of {t}")
        out[t] = tuple(_row_zone(model, t, c, text) for c, text in written.items())
    if out:
        _refused(model, out)
    return out


def _row_zone(model: Model, table: str, column: str, text: str) -> RowZone:
    from .objects import ModelError
    from .tables import _own_table
    what = f"table {table}: zone.{column}"
    hops: dict[Hop, None] = {}
    for d in dimensions_of(text):
        dim = model.dimensions.get(d)
        if dim is None:
            raise ModelError(f"{what}: unknown dimension {{{d}}}")
        if dim.measure or dim.state or dim.take or dim.over or dim.of_facts or dim.pick or dim.bins:
            raise ModelError(f"{what}: {{{d}}} is not a column of a table a row joins; a zone is read off the row or such a table")
        for h in _way(model, table, dim.table, f"{what}: {{{d}}}"):
            hops[h] = None
    try:
        sql = qualify(fill(text, lambda d: f"({model.dimensions[d].sql})"), table)
        _own_table(fill(text, lambda _: "NULL"), table, what, "read its value as a {dimension}")
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    return RowZone(column, sql, "instant" if column in model.zoned.get(table, ()) else "wall", tuple(hops))


def _way(model: Model, table: str, to: str, what: str) -> tuple[Hop, ...]:
    """The joins from a row of the table to `to`: those of the facts on it, which must agree."""
    from .objects import ModelError
    if to == table:
        return ()
    ways = {f.name: w for f in model.facts.values() if f.table == table and not f.of and (w := model.route(f, to)) is not None}
    if not ways:
        raise ModelError(f"{what} is a dimension of {to}, which a row of {table} does not reach: join it (`joins`) on the table or on the fact that reads it")
    way = next(iter(ways.values()))
    if any(w != way for w in ways.values()):
        raise ModelError(f"{what}: the facts {' and '.join(ways)} on {table} reach {to} by other joins, and the column has one zone: join it on the table, by one")
    if own := next((h.to for h in way if model.source(h.to) == table), None):
        raise ModelError(f"{what}: {own} is {table} again, whose rows would need their zones to be read: keep the zone in a column of {table}")
    if b := next((h.to for h in way if h.to in model.bridges), None):
        raise ModelError(f"{what}: {b} is a bridge, several rows for one of {table}: a column has one zone")
    return way


def _refused(model: Model, zones: Mapping[str, tuple[RowZone, ...]]) -> None:
    """What reads a column on a clock of its own and is not built."""
    from .objects import ModelError
    for t, zs in zones.items():
        for z in zs:
            if z.column in model.missing.get(t, {}):
                raise ModelError(f"table {t}: zone.{z.column}: the column has codes of missing answers (`missing`): make them empty upstream")
    for f in model.facts.values():
        own = {z.column for z in zones.get(f.table, ())}
        read = {c for text in (f.date, f.end, f.latest_end) if f.interval and text for c in re.findall(r"[A-Za-z_]\w*", text)} & own
        if read:
            raise ModelError(f"fact {f.name}: {min(read)} is on a clock of its own (`zone` of {f.table}), and rows that hold from a day of one zone are not built: "
                             "date the fact by one moment (`date`) and take the time to the other in a measure's expr (`date_diff('minute', dep_at, arr_at)`)")
        src = model.facts[f.changes.of] if f.changes is not None else None
        if src is not None and src.clock in {z.column for z in zones.get(src.table, ())}:
            raise ModelError(f"fact {f.name}: changes of {src.name}, whose {src.clock} is on a clock of its own (`zone` of {src.table}), are not built")
