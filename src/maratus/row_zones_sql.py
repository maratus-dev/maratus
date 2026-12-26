"""The SQL of a table with columns on clocks of their own (model/row_zones.py): its rows with what the engine reads of each such column beside
them: `zone__c`, the zone; `local__c`, the wall clock there, of a column that holds instants; `utc__c`, the moment as the wall clock in UTC.
It stands in FROM wherever the table is read (derived.py), as the sessions of a fact's rows do; a database leaves out the columns a statement
does not read. The conversions are written in DuckDB's SQL, as every reading of an instant is, with a column where the model's zone stands
as a text; each database writes them its own way (Dialect.local_time, utc_of_local)."""
from __future__ import annotations

from collections.abc import Callable, Sequence

from .formula import requalify
from .model import Hop
from .model.own_columns import rows_alias
from .model.row_zones import RowZone
from .model.zones import UTC, local_time, utc_time

ROW = "__o"


def zoned_rows_sql(table: str, rows: str, zones: Sequence[RowZone], rel: Callable[[Hop], str]) -> str:
    """`rows`, what stands in FROM for `table`, with the columns its `zones` add; `rel`: what stands there for the table of a join they are read through."""
    own, hops = rows_alias(table), dict.fromkeys(h for z in zones for h in z.hops)
    joins = "".join(f" LEFT JOIN {rel(h)} AS {h.to} ON {h.to}.{h.key} = {own if h.frm == table else h.frm}.{h.column}" for h in hops)
    names = ", ".join(f"({requalify(z.zone, table, own)}) AS {z.zone_name}" for z in zones)
    return (f"(SELECT {', '.join(x for z in zones for x in _read(z))}, {ROW}.* FROM (SELECT {names}, {own}.* FROM {rows} AS {own}{joins}) AS {ROW})")


def has_zones(source: str, zones: Sequence[RowZone]) -> bool:
    """Whether what stands in FROM has the columns already (some rows of the table cut out of it, a contract's)."""
    return all(f" AS {z.zone_name}" in source for z in zones)


def _read(z: RowZone) -> list[str]:
    at, zone = f"{ROW}.{z.column}", f"{ROW}.{z.zone_name}"
    if z.held == "wall":
        return [f"{utc_time(at, zone)} AS {z.utc_name}"]
    return [f"{local_time(at, zone, of_row=True)} AS {z.local_name}", f"{local_time(at, UTC)} AS {z.utc_name}"]
