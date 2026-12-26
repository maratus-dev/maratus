"""Physical tables named by a model (`source:` on a table or a fact): validated names and the relation SQL reads.

A source is a table's name of one to three parts (`orders`, `sales.orders`, `lake.sales.orders`), each part an
identifier (letters of any alphabet, digits, underscore, dollar sign after the first character) or, in double quotes as
in SQL, a name with any other sign but those of a path (`main."Sales 2024"`); never a query, a function or a path
(docs/design/security.md). The engine's own names stay in requests, notes and errors; this module turns a source into
the quoted relation SQL uses."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from .objects import Model, ModelError
from .plain_names import quoted_source

PART = r'(?:[^\W\d][\w$]*|"[^"./\\\x00-\x1f]{1,128}")'         # DuckDB reads a file where a quoted name is a path: "sales.csv"
NAME = re.compile(rf"{PART}(?:\.{PART}){{0,2}}")


def table_name(value: Any, what: str) -> str:
    """A source as written after checking each of its one to three parts is an identifier."""
    if not isinstance(value, str) or not is_table_name(value):
        raise ModelError(f"{what}: expected a table name of one to three parts (orders, sales.orders, lake.sales.orders), "
                         f"each an identifier: no query, function or path; got {value!r}"
                         + (quoted_source(value) if isinstance(value, str) else ""))
    return value


def is_table_name(text: str) -> bool:
    """Whether the text is a table's name as `source` takes it."""
    return NAME.fullmatch(text) is not None


def quote_table(name: str) -> str:
    """The physical table name in the DuckDB SQL the compiler writes, each part quoted (finish() writes the database's
    own quoting)."""
    return ".".join(part if part.startswith('"') else f'"{part}"' for part in re.findall(PART, name))


def relation(model: Model, table: str, tables: Mapping[str, str] | None = None,
             quote: Callable[[str], str] = quote_table) -> str:
    """What stands in FROM for a model table: an override given to the engine (`tables`, for a file or a subquery), else
    the physical source of the model table, quoted; a role reads the source of its table."""
    base = model.source(table)
    overrides = tables or {}
    if table in overrides:
        return overrides[table]
    if base in overrides:
        return overrides[base]
    physical = model.physical.get(base)
    return quote(physical) if physical is not None else base


def source_of(model: Model, table: str) -> str:
    """The physical table name a model table reads, without quoting (for a snapshot's check, a note that names the
    data, or a profile's catalog name)."""
    return model.physical.get(model.source(table), model.source(table))


def physical_sources(raw: dict[str, Any], sources: dict[str, str]) -> dict[str, str]:
    """Model table -> the physical table its `source` names: from the table entries, a role's checked against its table's
    (a role or a second fact on one table cannot read two names)."""
    explicit: dict[str, str] = {}
    claims: dict[str, set[str]] = {}
    tables = raw.get("tables")
    for t, v in (tables.items() if isinstance(tables, dict) else ()):
        if not isinstance(v, dict) or v.get("source") is None:
            continue
        name = table_name(v["source"], f"table {t}: source")
        if t in sources:
            claims.setdefault(sources[t], set()).add(name)
        else:
            explicit[str(t)] = name
    for base, names in claims.items():
        if len(names) > 1:
            raise ModelError(f"table {base}: its roles give different sources: {', '.join(sorted(names))}")
        name = next(iter(names))
        if base in explicit and explicit[base] != name:
            raise ModelError(f"table {base}: source {explicit[base]} differs from the source {name} its role gives")
        explicit.setdefault(base, name)
    return explicit
