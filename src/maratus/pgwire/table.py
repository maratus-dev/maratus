"""The table a BI tool sees: one per model, named after it, whose columns are the model's dimensions, the keys of `by`
(calendar periods, cohorts, steps of life, stages) and its measures. A column's type is the one the database gives the
engine's answer for it, read once when the server starts (DuckDB: DESCRIBE, which binds the statement without running it)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from .. import Engine, QueryError
from .pgtypes import FLOAT8, TEXT, PgType, from_duckdb, pg_type

Kind = Literal["dimension", "calendar", "measure"]
Family = Literal["sum", "count", "count_distinct", "min", "max", "avg", "number"]


@dataclass(frozen=True, slots=True)
class Column:
    """A column of the model's table. `family`: for a measure, which aggregate functions of SQL give it back (Cube's
    rule: a sum takes SUM, a distinct count COUNT(DISTINCT ...), a formula any of them; MEASURE() takes every one).
    `period`: for a calendar key of dates, which key of the request its conditions set (period or cohort) and its unit."""
    name: str
    type: PgType
    kind: Kind
    family: Family = "number"
    period: tuple[Literal["period", "cohort"], str] | None = None
    description: str = ""
    listed: bool = False                # a dimension whose values are listed from its own table (not one computed from a measure)


@dataclass(frozen=True, slots=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    description: str = ""
    reach: dict[str, tuple[str, ...]] = field(default_factory=dict)    # a measure -> the dimensions it is broken down by

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


def model_table(engine: Engine) -> Table:
    """The model's table, its column types read from the database."""
    cat = engine.catalog()
    model = engine.model
    measures = [m["name"] for m in cat["measures"]]
    reach = {m["name"]: set(m["dimensions"]) for m in cat["measures"]}
    columns: list[Column] = []
    for d in cat["dimensions"]:
        probe = next((m for m in measures if d["name"] in reach[m]), None)
        columns.append(Column(d["name"], _key_type(engine, d["name"], [probe] if probe else []), "dimension", description=d.get("description", ""),
                              listed=not d.get("measure")))
    units: set[str] = set(model.calendar.units)
    for key in cat["calendar"]:
        columns.append(Column(key, _key_type(engine, key, measures), "calendar", period=_period(key, units)))
    for m in cat["measures"]:
        columns.append(Column(m["name"], _measure_type(engine, m["name"]), "measure", _family(m), description=m.get("description", "")))
    return Table(model.name, tuple(columns), getattr(model, "description", "") or "", {m: tuple(ds) for m, ds in reach.items()})


def _period(key: str, units: set[str]) -> tuple[Literal["period", "cohort"], str] | None:
    """A calendar key of dates: `month` narrows the period, `cohort_month` the cohort."""
    if key in units:
        return "period", key
    if key.startswith("cohort_") and key[len("cohort_"):] in units:
        return "cohort", key[len("cohort_"):]
    return None


def _family(m: dict[str, Any]) -> Family:
    if m["kind"] != "base":
        return "number"
    match m.get("agg"):
        case "sum":
            return "sum"
        case "count":
            return "count"
        case "count_distinct":
            return "count_distinct"
        case "min":
            return "min"
        case "max":
            return "max"
        case "avg":
            return "avg"
        case _:
            return "number"


def _key_type(engine: Engine, key: str, measures: list[str]) -> PgType:
    """The type of a key of `by`: of the answer of the first measure broken down by it."""
    for m in measures[:8]:
        t = _types(engine, {"measures": [m], "by": [key], "fill": False, "limit": 1})
        if t is not None:
            return t[0]
    return TEXT


def _measure_type(engine: Engine, name: str) -> PgType:
    t = _types(engine, {"measures": [name], "limit": 1}) or _types(engine, {"measures": [name], "limit": 1, "period": "last 1 month"})
    return t[-1] if t else FLOAT8


def _types(engine: Engine, request: dict[str, Any]) -> list[PgType] | None:
    """The types of the answer's columns, or None when the request cannot be answered or breaks nothing down."""
    try:
        c = engine.compile(request)
    except QueryError:
        return None
    if any(getattr(n, "code", "") == "NO_LINK" for n in c.notes):
        return None
    try:
        return described(engine, c.sql)
    except Exception:  # noqa: BLE001 — any driver's error: the type is not known, the column is shown as text
        return None


def described(engine: Engine, sql: str) -> list[PgType]:
    """The types of a statement's columns, without running it: DuckDB's DESCRIBE; elsewhere the statement cut to no rows
    (psycopg gives type OIDs)."""
    con = engine.con
    if engine.dialect.name == "duckdb":
        if con is None:
            import duckdb
            con = duckdb.connect()
        return [from_duckdb(str(r[1])) for r in con.cursor().execute("DESCRIBE " + sql).fetchall()]
    if con is None or not hasattr(con, "cursor"):
        raise ValueError("no connection that describes a statement")
    cur = con.cursor()
    cur.execute(f"SELECT * FROM ({sql}) AS q LIMIT 0")
    from .pgtypes import BY_OID
    return [BY_OID.get(d[1], TEXT) if isinstance(d[1], int) else TEXT for d in cur.description]


def date_key(column: Column) -> bool:
    """A key whose values are the first days of periods: its conditions are dates of `period` or `cohort`."""
    return column.period is not None and column.type == pg_type("date")


__all__ = ["Column", "Table", "date_key", "described", "model_table"]
