"""What a join compares, where the two sides are kept in different types (docs/design/safe-join.md, "Two types").

`stores.id = sales.store` with ids '1' and '01' and a store that is a number: the database reads the ids as numbers, and both rows are store 1, though
as text each is there once. A key is unique only by the comparison the join makes. The catalog tells the types; only where the database converts the
KEY, and may read two of its values as one, is there anything to count: text against anything else, a whole or decimal number against a
floating one (2^53 and 2^53 + 1), a time against an instant, and a text against one that is compared in another way: a DuckDB column declared
`COLLATE NOCASE` ('a' and 'A'), a CHAR on Trino, which has no blanks at its end ('a' and 'a '). Where it converts the other side (a DATE against a TIMESTAMP, text against a number that is
the key) each value finds the one row it equals. PostgreSQL, ClickHouse and Trino refuse to compare text with a number: the answer fails, aloud."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Self, assert_never

from sqlglot import exp

from .data_types import family
from .model import Hop, Model
from .sqltree import duckdb_text

WRITINGS = " ('1' and '01' are one number)"          # said of texts that are one value
READS_TEXT = ("duckdb", "mssql", "oracle")           # they convert text to compare it with another type
COLLATED = re.compile(r"collate\s+([\w.]+)", re.IGNORECASE)                     # a type as this module writes it: VARCHAR COLLATE NOCASE
COLLATIONS = (("NOCASE", "'a'", "'A'"), ("NOACCENT", "'e'", "'\u00e9'"))          # DuckDB's own, each with two texts that are one under it
UNPADDED = "CHAR"                                    # Trino reads a VARCHAR beside a CHAR as one: without the blanks at its end
EXACT_IN_DOUBLE = ("integer", "smallint", "tinyint", "utinyint", "usmallint", "uinteger", "int", "int2", "int4", "int32", "int16")     # below 2^53
# a Converted and how many values fewer the column has once it is (NOT_COUNTED: nobody counted)
NOT_COUNTED = -1
Compared = tuple[str, str, str, bool, str, str, int]
Width = Literal["exact", "single", "double"]


@dataclass(frozen=True, slots=True)
class Converted:
    """A column whose values the database converts where a join compares them. `side`: the join's other side (a table, its column) for a table's key;
    None for a column that names the entity, which every statement compares with the others that do (the entity's key, each fact's column)."""
    table: str
    column: str
    type: str                             # what it is converted to (DuckDB's name)
    text: bool                            # it is text: read in the writing of that type, '01' as '1', a text that does not convert as it is
    side: tuple[str, str] | None = None

    @classmethod
    def read(cls, row: Compared) -> Self:
        """From a row of the data profile (`Profile.compared`)."""
        table, column, to, text, frm, by, _ = row
        return cls(table, column, to, text, (frm, by) if frm else None)

    def row(self, n: int) -> Compared:
        return self.table, self.column, self.type, self.text, *(self.side or ("", "")), n

    @property
    def sql(self) -> str:
        return converted(f"__r.{duckdb_text(exp.column(self.column))}", self.type, self.text)


def key_joins(model: Model) -> list[Hop]:
    """Each join by a table's key on a fact's way to a table, but those by a column that names an entity."""
    named = {c for m in (model, *model.entities.values()) for c in entity_columns(m)}
    return [h for h in dict.fromkeys(h for m in (model, *model.entities.values()) for h in _hops(m)) if (h.to, h.key) not in named]


def _hops(model: Model) -> list[Hop]:
    return [h for routes in model.routes.values() for hops in routes.values() for h in hops if h.to not in model.hierarchies]


def joined_tables(model: Model) -> set[str]:
    """The tables a statement of the model may join by their key: a key that repeats there would multiply rows."""
    return {t for m in (model, *model.entities.values()) for t in (*(h.to for h in _hops(m) if h.to not in m.bridges), *([m.entity.table] if m.entity is not None else []))}


def entity_columns(model: Model) -> list[tuple[str, str]]:
    """The columns that name the model's entity: its table's key, each fact's, and the key of a table (a bridge) one of those joins."""
    ent = model.entity
    if ent is None:
        return []
    own = dict.fromkeys([(ent.table, ent.key), *((f.table, f.entity) for f in model.facts.values() if f.entity)])
    return list(own | dict.fromkeys((h.to, h.key) for h in _hops(model) if (h.frm, h.column) in own))


def compared_as(key: str, column: str, dialect: str) -> str | None:
    """The type (DuckDB's name) the database converts a key of the type `key` to where it is compared with a column of the type `column`, when two
    of its values may become one; None: it compares the key as it is, or refuses to compare."""
    a, b = key.strip().lower(), column.strip().lower()
    of, by = family(a), family(b)
    width = width_of(b, dialect)
    if a == b:
        return None
    if of == "number":
        return None if width_of(a, dialect) != "exact" else _rounded(a, width, dialect)
    if of == "date" and by == "zoned" and a != "date":
        return "TIMESTAMP WITH TIME ZONE"
    if of == by == "text" and dialect == "trino":
        return UNPADDED if a.startswith("varchar") and b.startswith("char") else None
    if of != "text" or dialect not in READS_TEXT:
        return None
    if dialect == "duckdb":          # it rounds '1.4' to the column's own type; a list of names (ENUM) is compared as text
        if by == "text":
            return f"VARCHAR COLLATE {theirs}" if (theirs := _collation(b)) is not None and theirs != _collation(a) else None
        return None if b.startswith("enum") else column.strip()
    if width in ("single", "double"):
        return "DOUBLE"
    match by:
        case "number":
            return "BIGINT" if "int" in b else "DECIMAL(38, 10)"
        case "date":
            return "DATE" if b == "date" and dialect != "oracle" else "TIMESTAMP"
        case "zoned":
            return "TIMESTAMP WITH TIME ZONE"
        case "boolean":
            return "BOOLEAN"
        case "text":
            return None
        case "other":
            return "UUID" if b == "uniqueidentifier" else None
        case never:
            assert_never(never)


def _collation(type_: str) -> str | None:
    return m[1].upper() if (m := COLLATED.search(type_)) is not None else None


def _writes(type_: str) -> bool:
    """Whether a text compared as this type is read in the type's own writing ('01' as '1'); else it stays as it is written, and only its comparison changes."""
    return type_ != UNPADDED and _collation(type_) is None


def width_of(t: str, dialect: str) -> Width:
    """How a type holds a number: exactly, or in 24 or 53 bits (Oracle's FLOAT is exact)."""
    if t.startswith(("real", "binary_float", "float32")) or (dialect == "duckdb" and t == "float"):
        return "single"
    return "double" if t.startswith(("double", "binary_double")) or (t.startswith("float") and dialect != "oracle") else "exact"


def _rounded(key: str, to: Width, dialect: str) -> str | None:
    """What an exact number is rounded to beside a number of the width `to`; None where each keeps its own value."""
    match to:
        case "exact":
            return None
        case "single" if dialect not in ("postgres", "pg_duckdb"):       # PostgreSQL compares both as double precision
            return "FLOAT"
        case "single" | "double":
            return None if key in EXACT_IN_DOUBLE else "DOUBLE"
        case never:
            assert_never(never)


def converted(column: str, type_: str, text: bool) -> str:
    """The column as a join compares it. A text is written as the type writes it, so that it is still a text, and one that does not convert stays."""
    if type_ == UNPADDED:
        return f"rtrim({column})"
    if (name := _collation(type_)) is not None:          # by the functions these collations are: a COLLATE of another spelling than the column's is refused
        lowered = f"lower({column})" if "NOCASE" in name else column
        return f"strip_accents({lowered})" if "NOACCENT" in name else lowered
    return f"coalesce(CAST(TRY_CAST({column} AS {type_}) AS VARCHAR), {column})" if text else f"CAST({column} AS {type_})"


def conversions(model: Model, types: Mapping[tuple[str, str], str], dialect: str) -> list[Converted]:
    """The columns whose values the model's joins convert, by the types of both sides (`types`: (table, column) -> its type)."""
    def of(side: tuple[str, str]) -> str | None:
        return types.get((side[0], side[1].lower()))
    out: dict[Converted, None] = {}
    for h in key_joins(model):
        a, b = of((h.to, h.key)), of((h.frm, h.column))
        if a is not None and b is not None and (to := compared_as(a, b, dialect)) is not None:
            out[Converted(h.to, h.key, to, family(a) == "text" and _writes(to), (h.frm, h.column))] = None
    for m in (model, *model.entities.values()):
        held = {c: t for c in entity_columns(m) if (t := of(c)) is not None}
        found = {c: to for c, a in held.items() for b in held.values() if (to := compared_as(a, b, dialect)) is not None}
        if found:                 # one type for all of them, the widest: each is compared with every other
            to = max(found.values(), key=_breadth)
            out.update(dict.fromkeys(Converted(*c, to, family(held[c]) == "text" and _writes(to)) for c in found))
    return list(out)


def _breadth(type_: str) -> tuple[int, str]:
    t = type_.lower()
    return (3 if t.startswith(("double", "float", "real")) else 2 if t.startswith(("decimal", "numeric")) else 1 if "int" in t else 0), t


def column_types(model: Model, known: Mapping[tuple[str, str], str], rel: Callable[[str], str], rows: Callable[[str], Sequence[Any]],
                 dialect: str) -> dict[tuple[str, str], str]:
    """(table, column) -> its type, of both sides of the joins: by the catalog (`known`), and on DuckDB and SQL Server by binding a statement over what the
    catalog does not list (a file, a subquery, a table the engine makes). A text of DuckDB with its collation, which no catalog and no DESCRIBE tells."""
    sides = {x for h in key_joins(model) for x in ((h.to, h.key), (h.frm, h.column))} | {c for m in (model, *model.entities.values()) for c in entity_columns(m)}
    out = {(t, c.lower()): known[t, c.lower()] for t, c in sides if (t, c.lower()) in known}
    unlisted: dict[str, list[str]] = {}
    for t, c in sorted(sides) if dialect in ("duckdb", "mssql") else ():
        if (t, c.lower()) not in out:
            unlisted.setdefault(t, []).append(c)
    for t, columns in unlisted.items():
        given = ", ".join(f"__r.{duckdb_text(exp.column(c))}" for c in columns)
        asked = f"SELECT {given} FROM {rel(t)} AS __r"
        try:
            out.update(((t, c.lower()), str(row[1])) for c, row in zip(columns, rows(f"DESCRIBE {asked}" if dialect == "duckdb" else _described(asked)), strict=True))
        except Exception:  # noqa: BLE001, S112 — a table that cannot be read: the answer that reads it says so
            continue
    if dialect == "duckdb":
        for (t, c), names in _collations([x for x, ty in sorted(out.items()) if family(ty) == "text" and _collation(ty) is None], rel, rows).items():
            out[t, c] = f"{out[t, c]} COLLATE {names}"
    return out


def _described(sql: str) -> str:
    """(name, type) of each column of a statement by SQL Server, which binds it and reads no row."""
    text = sql.replace("'", "''")
    return f"SELECT name, system_type_name FROM sys.dm_exec_describe_first_result_set(N'{text}', NULL, 0) ORDER BY column_ordinal"


def _collations(texts: Sequence[tuple[str, str]], rel: Callable[[str], str], rows: Callable[[str], Sequence[Any]]) -> dict[tuple[str, str], str]:
    """The texts that a DuckDB column's collation compares otherwise than as they are written, with its name: asked of the comparison itself, for a view and a query
    too, and only where something in the database is declared with one."""
    try:
        if not texts or not (any(COLLATED.search(rel(t)) for t, _ in texts) or rows("SELECT 1 FROM duckdb_tables() WHERE sql ILIKE '%collate%' LIMIT 1")):
            return {}
    except Exception:  # noqa: BLE001 — a proxy that takes its own statements only
        return {}
    out = {}
    for t, c in texts:
        column = f"(SELECT __r.{duckdb_text(exp.column(c))} FROM {rel(t)} AS __r LIMIT 0)"
        try:
            same = rows(f"SELECT {', '.join(f'coalesce({column}, {a}) = {b}' for _, a, b in COLLATIONS)}")[0]
        except Exception:  # noqa: BLE001, S112 — a table that cannot be read: the answer that reads it says so
            continue
        if any(same):
            out[t, c] = ".".join(name for (name, _, _), yes in zip(COLLATIONS, same, strict=True) if yes)
    return out


def repeats_sql(c: Converted, rel: Callable[[str], str]) -> str:
    """How many more values the column has as it is kept than as a join compares them."""
    return f"SELECT count(DISTINCT __r.{duckdb_text(exp.column(c.column))}) - count(DISTINCT {c.sql}) FROM {rel(c.table)} AS __r"
