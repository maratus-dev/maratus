"""The families of the types a database's catalog names."""
from __future__ import annotations

from typing import Literal

Family = Literal["text", "number", "date", "zoned", "boolean", "other"]


def bare(type_: str) -> str:
    """A type in lower case, out of what ClickHouse wraps it in (Nullable(Float64) -> float64)."""
    t = type_.strip().lower()
    for wrapper in ("lowcardinality(", "nullable("):
        if t.startswith(wrapper):
            t = t[len(wrapper):-1]
    return t


def family(type_: str) -> Family:
    """The family of a column's type as the catalog writes it (Nullable(String), VARCHAR2, timestamp with time zone)."""
    t = bare(type_)
    if "with time zone" in t or "with local time zone" in t or t.startswith(("timestamptz", "datetimeoffset")):
        return "zoned"
    if t.startswith(("varchar", "char", "nvarchar", "nchar", "text", "ntext", "string", "fixedstring", "character", "clob", "nclob", "long")):
        return "text"
    if t.startswith(("date", "timestamp", "smalldatetime")):
        return "date"
    if t.startswith(("bool", "bit")):
        return "boolean"
    if t.startswith(("int", "uint", "bigint", "smallint", "tinyint", "hugeint", "ubigint", "decimal", "numeric", "double", "float", "real", "number")):
        return "number"
    return "other"
