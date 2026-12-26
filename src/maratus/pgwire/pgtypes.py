"""PostgreSQL's types as the endpoint shows them: their numbers (OIDs), how a value is written in the text and the binary
format of the wire protocol, and how a parameter a client binds is read back."""
from __future__ import annotations

import datetime as dt
import math
import struct
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

Category = Literal["B", "N", "S", "D", "T", "U", "A", "P", "C", "X"]


@dataclass(frozen=True, slots=True)
class PgType:
    """A type of pg_type: its name, OID, length in bytes (-1: variable), the OID of its array, its category and the name
    information_schema and format_type() show."""
    name: str
    oid: int
    length: int
    array: int
    category: Category
    shown: str
    kind: Literal["b", "p", "c"] = "b"


TYPES: tuple[PgType, ...] = (
    PgType("bool", 16, 1, 1000, "B", "boolean"),
    PgType("bytea", 17, -1, 1001, "U", "bytea"),
    PgType("char", 18, 1, 1002, "S", '"char"'),
    PgType("name", 19, 64, 1003, "S", "name"),
    PgType("int8", 20, 8, 1016, "N", "bigint"),
    PgType("int2", 21, 2, 1005, "N", "smallint"),
    PgType("int2vector", 22, -1, 1006, "A", "int2vector"),
    PgType("int4", 23, 4, 1007, "N", "integer"),
    PgType("regproc", 24, 4, 1008, "N", "regproc"),
    PgType("text", 25, -1, 1009, "S", "text"),
    PgType("oid", 26, 4, 1028, "N", "oid"),
    PgType("oidvector", 30, -1, 1013, "A", "oidvector"),
    PgType("json", 114, -1, 199, "U", "json"),
    PgType("float4", 700, 4, 1021, "N", "real"),
    PgType("float8", 701, 8, 1022, "N", "double precision"),
    PgType("unknown", 705, -2, 0, "X", "unknown", "p"),
    PgType("bpchar", 1042, -1, 1014, "S", "character"),
    PgType("varchar", 1043, -1, 1015, "S", "character varying"),
    PgType("date", 1082, 4, 1182, "D", "date"),
    PgType("time", 1083, 8, 1183, "D", "time without time zone"),
    PgType("timestamp", 1114, 8, 1115, "D", "timestamp without time zone"),
    PgType("timestamptz", 1184, 8, 1185, "D", "timestamp with time zone"),
    PgType("interval", 1186, 16, 1187, "T", "interval"),
    PgType("numeric", 1700, -1, 1231, "N", "numeric"),
    PgType("regclass", 2205, 4, 2210, "N", "regclass"),
    PgType("regtype", 2206, 4, 2211, "N", "regtype"),
    PgType("record", 2249, -1, 2287, "P", "record", "p"),
    PgType("void", 2278, 4, 0, "P", "void", "p"),
    PgType("uuid", 2950, 16, 2951, "U", "uuid"),
    PgType("jsonb", 3802, -1, 3807, "U", "jsonb"),
)
BY_NAME = {t.name: t for t in TYPES}
BY_OID = {t.oid: t for t in TYPES}
ARRAYS = {t.array: t for t in TYPES if t.array}          # an array type's OID -> its element type
TEXT, INT8, FLOAT8, BOOL, DATE = BY_NAME["text"], BY_NAME["int8"], BY_NAME["float8"], BY_NAME["bool"], BY_NAME["date"]

EPOCH = dt.date(2000, 1, 1)             # day 0 of PostgreSQL's dates and timestamps
EPOCH_TS = dt.datetime(2000, 1, 1)
NUMERIC_NEG, NUMERIC_NAN = 0x4000, 0xC000


def pg_type(name: str) -> PgType:
    return BY_NAME[name]


def shown(oid: int) -> str:
    """The name format_type() and information_schema give a type (`double precision`); an array's with []."""
    if oid in ARRAYS:
        return ARRAYS[oid].shown + "[]"
    t = BY_OID.get(oid)
    return t.shown if t else "unknown"


def from_duckdb(name: str) -> PgType:
    """The type a column of a DuckDB answer is shown as: DECIMAL and HUGEINT as numeric, the other integers as bigint
    (integer for INTEGER and SMALLINT), floats as double precision; anything without a PostgreSQL counterpart as text."""
    n = name.upper()
    if n.startswith("DECIMAL") or n in ("HUGEINT", "UHUGEINT", "UBIGINT"):
        return BY_NAME["numeric"]
    if n.startswith("TIMESTAMP WITH TIME ZONE") or n == "TIMESTAMPTZ":
        return BY_NAME["timestamptz"]
    if n.startswith("TIMESTAMP"):
        return BY_NAME["timestamp"]
    simple = {"BOOLEAN": "bool", "TINYINT": "int2", "SMALLINT": "int2", "UTINYINT": "int2", "INTEGER": "int4", "USMALLINT": "int4",
              "BIGINT": "int8", "UINTEGER": "int8", "FLOAT": "float4", "DOUBLE": "float8", "DATE": "date", "TIME": "time",
              "INTERVAL": "interval", "VARCHAR": "text", "UUID": "uuid", "BLOB": "bytea", "JSON": "json"}
    return BY_NAME[simple.get(n, "text")]


def from_value(values: list[Any]) -> PgType:
    """The type of a column known only by its values (a catalog query's expression): the first that is not empty decides."""
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool):
            return BOOL
        if isinstance(v, int):
            return INT8
        if isinstance(v, float):
            return FLOAT8
        return TEXT
    return TEXT


# ---------------------------------------------------------------------------------------------------- values out

def text_out(t: PgType, v: Any) -> bytes:
    """A value in the text format of its type."""
    match t.name:
        case "bool":
            return b"t" if _truth(v) else b"f"
        case "float4" | "float8":
            return _float_text(float(v)).encode()
        case "int2" | "int4" | "int8" | "oid":
            return str(_whole(v)).encode()
        case "numeric":
            return _float_text(v).encode() if isinstance(v, float) else str(_decimal(v)).encode()
        case "date":
            return _date(v).isoformat().encode()
        case "timestamp" | "timestamptz":
            return _stamp(v).isoformat(sep=" ").encode()
        case "bytea":
            return b"\\x" + bytes(v).hex().encode()
        case _:
            return _text(v).encode()


def binary_out(t: PgType, v: Any) -> bytes:
    """A value in the binary format of its type (Npgsql reads every column in it)."""
    match t.name:
        case "bool":
            return b"\x01" if _truth(v) else b"\x00"
        case "int2":
            return struct.pack("!h", _whole(v))
        case "int4":
            return struct.pack("!i", _whole(v))
        case "int8":
            return struct.pack("!q", _whole(v))
        case "oid" | "regclass" | "regtype" | "regproc":
            return struct.pack("!I", _whole(v))
        case "float4":
            return struct.pack("!f", float(v))
        case "float8":
            return struct.pack("!d", float(v))
        case "numeric":
            return _numeric_binary(v)
        case "date":
            return struct.pack("!i", (_date(v) - EPOCH).days)
        case "timestamp" | "timestamptz":
            s = _stamp(v)
            if s.tzinfo is not None:
                s = s.astimezone(dt.UTC).replace(tzinfo=None)
            delta = s - EPOCH_TS
            return struct.pack("!q", (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds)
        case "bytea":
            return bytes(v)
        case "char":
            return _text(v).encode()[:1]
        case _:
            return _text(v).encode()


def _truth(v: Any) -> bool:
    return v not in (0, "0", "f", "false", False)


def _whole(v: Any) -> int:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, (float, Decimal)) and v == int(v):
        return int(v)
    return int(str(v))


def _float_text(f: float) -> str:
    if math.isnan(f):
        return "NaN"
    if math.isinf(f):
        return "Infinity" if f > 0 else "-Infinity"
    return repr(f)


def _decimal(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(repr(v) if isinstance(v, float) else str(v))


def _numeric_binary(v: Any) -> bytes:
    """numeric's binary format: digits of base 10 000 with the weight of the first one, a sign and the scale shown."""
    if isinstance(v, float) and math.isnan(v):
        return struct.pack("!hhHh", 0, 0, NUMERIC_NAN, 0)
    d = _decimal(v)
    if not d.is_finite():
        return struct.pack("!hhHh", 0, 0, NUMERIC_NAN, 0)
    sign, digits, exponent = d.as_tuple()
    assert isinstance(exponent, int)
    scale = max(0, -exponent)
    text = "".join(map(str, digits)).zfill(scale)
    whole, frac = (text[:len(text) - scale] if scale else text + "0" * exponent), (text[len(text) - scale:] if scale else "")
    whole = whole.lstrip("0")
    whole = "0" * (-len(whole) % 4) + whole
    frac = frac + "0" * (-len(frac) % 4)
    groups = [int(whole[i:i + 4]) for i in range(0, len(whole), 4)] + [int(frac[i:i + 4]) for i in range(0, len(frac), 4)]
    weight = len(whole) // 4 - 1
    while groups and groups[0] == 0:
        groups.pop(0)
        weight -= 1
    while groups and groups[-1] == 0:
        groups.pop()
    if not groups:
        weight = 0
    return struct.pack(f"!hhHh{len(groups)}h", len(groups), weight, NUMERIC_NEG if sign else 0, scale, *groups)


def _date(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def _stamp(v: Any) -> dt.datetime:
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    return dt.datetime.fromisoformat(str(v))


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return _float_text(v)
    if isinstance(v, dt.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    return str(v)


# ---------------------------------------------------------------------------------------------------- parameters in

class BadParameter(ValueError):
    """A bound value that its type cannot read."""


class BadEncoding(ValueError):
    """Text that is not UTF-8, the server's only encoding: PostgreSQL answers it with an error (22021), not by closing
    the connection."""


def utf8(data: bytes) -> str:
    """The text of a client's bytes; BadEncoding, with PostgreSQL's message, when they are not UTF-8."""
    try:
        return data.decode()
    except UnicodeDecodeError as e:
        bad = " ".join(f"0x{b:02x}" for b in e.object[e.start:e.end])
        raise BadEncoding(f'invalid byte sequence for encoding "UTF8": {bad}') from None


def read_parameter(oid: int, binary: bool, data: bytes | None) -> Any:
    """A parameter's value as Python data: text for text and unknown types, numbers, dates and booleans as such."""
    if data is None:
        return None
    t = BY_OID.get(oid)
    name = t.name if t else "unknown"
    try:
        return _binary_in(name, data) if binary else _text_in(name, utf8(data))
    except BadEncoding:
        raise
    except (struct.error, ValueError, InvalidOperation, UnicodeDecodeError) as e:
        raise BadParameter(f"a parameter of type {name} that cannot be read: {e}") from e


def _text_in(name: str, s: str) -> Any:
    match name:
        case "int2" | "int4" | "int8" | "oid":
            return int(s)
        case "float4" | "float8":
            return float(s)
        case "numeric":
            d = Decimal(s)
            return int(d) if d == d.to_integral_value() and "." not in s else float(d)
        case "bool":
            return s.lower() in ("t", "true", "1", "y", "yes", "on")
        case "date":
            return dt.date.fromisoformat(s)
        case "timestamp" | "timestamptz":
            return dt.datetime.fromisoformat(s)
        case _:
            return s


def _binary_in(name: str, b: bytes) -> Any:
    match name:
        case "int2":
            return struct.unpack("!h", b)[0]
        case "int4":
            return struct.unpack("!i", b)[0]
        case "int8":
            return struct.unpack("!q", b)[0]
        case "oid":
            return struct.unpack("!I", b)[0]
        case "float4":
            return struct.unpack("!f", b)[0]
        case "float8":
            return struct.unpack("!d", b)[0]
        case "bool":
            return b != b"\x00"
        case "date":
            return EPOCH + dt.timedelta(days=struct.unpack("!i", b)[0])
        case "timestamp" | "timestamptz":
            return EPOCH_TS + dt.timedelta(microseconds=struct.unpack("!q", b)[0])
        case "numeric":
            return _numeric_in(b)
        case _:
            return utf8(b)


def _numeric_in(b: bytes) -> Any:
    n, weight, sign, scale = struct.unpack("!hhHh", b[:8])
    if sign == NUMERIC_NAN:
        return float("nan")
    groups = struct.unpack(f"!{n}h", b[8:8 + 2 * n])
    d = sum((Decimal(g) * Decimal(10_000) ** (weight - i) for i, g in enumerate(groups)), Decimal(0))
    d = -d if sign == NUMERIC_NEG else d
    return int(d) if scale == 0 else float(d)
