"""What a dbt project says of its tables (`target/manifest.json`, read as data): the relations, their keys by the `unique` tests and the constraints, the
joins by the `relationships` tests and foreign keys, the columns with a closed list of values. Nothing is guessed: a join onto a column nobody tests is told, not read."""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..model import IDENT
from ..osi.ident import ident

TAKEN = ("model", "snapshot", "seed")
REF = re.compile(r"\bref\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*['\"]([^'\"]+)['\"])?")
SOURCE = re.compile(r"\bsource\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]")
DATES = re.compile(r"\s*(date|datetime|timestamp\w*)\b", re.IGNORECASE)


@dataclass(slots=True)
class Relation:
    """A model, snapshot or seed of the project as a table of the model."""
    id: str
    table: str                                     # its name in the model
    source: str
    raw: dict[str, Any]
    primary: list[str] = field(default_factory=list)         # columns said to be the primary key: a constraint, a semantic model's entity
    unique: list[str] = field(default_factory=list)          # columns with a `unique` test or constraint, in order
    not_null: set[str] = field(default_factory=set)
    together: list[tuple[str, ...]] = field(default_factory=list)      # columns unique only together
    values: dict[str, tuple[list[Any], bool]] = field(default_factory=dict)      # column -> its accepted values, and whether the list is closed
    key: str | None = None

    @property
    def dates(self) -> list[str]:
        """The columns whose documented type is a date or a time."""
        return [str(c.get("name")) for c in mappings(self.raw.get("columns")) if DATES.match(str(c.get("data_type") or "")) and plain(c.get("name"))]


@dataclass(frozen=True, slots=True)
class Link:
    """A join the project says: the column of a table that holds the key of another."""
    frm: str                                       # relation ids
    column: str
    to: str
    key: str
    said: str                                      # by what, in words


def plain(name: object) -> bool:
    return isinstance(name, str) and IDENT.fullmatch(name) is not None


def mappings(value: Any) -> list[dict[str, Any]]:
    """The mappings of a list, or of the values of a mapping; anything else has none."""
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return [x for x in items if isinstance(x, dict)]


def sub(value: Any, key: str) -> dict[str, Any]:
    """value[key] when it is a mapping, else an empty one."""
    found = value.get(key) if isinstance(value, dict) else None
    return found if isinstance(found, dict) else {}


class Project:
    """The relations of a manifest and what is said of them."""

    def __init__(self, raw: Mapping[str, Any]):
        self.raw = raw
        self.notes: list[str] = []
        self.dialect = str(sub(raw, "metadata").get("adapter_type") or "duckdb")
        self.relations: dict[str, Relation] = {}
        self.links: list[Link] = []
        self._relations()
        for r in self.relations.values():
            self._constraints(r)
        for t in mappings(raw.get("nodes")):
            if t.get("resource_type") == "test":
                self._test(t)

    # the tables

    def _relations(self) -> None:
        nodes = [n for n in mappings(self.raw.get("nodes")) if n.get("resource_type") in TAKEN and not n.get("time_spine")]
        old = [n for n in nodes if n.get("version") is not None and n.get("latest_version") is not None and n["version"] != n["latest_version"]]
        if old:
            self.notes.append(f"{_names(old)}: an older version of a model; the latest is read")
        inside = [n for n in nodes if sub(n, "config").get("materialized") == "ephemeral"]
        if inside:
            self.notes.append(f"{_names(inside)}: ephemeral, no table of the database")
        nodes = [n for n in nodes if n not in old and n not in inside]
        databases = {n.get("database") for n in nodes}
        taken: set[str] = set()
        for n in nodes:
            name = ident(str(n.get("name")))
            if name in taken:
                name = ident(f"{n.get('package_name')}_{name}")
            taken.add(name)
            parts = [n.get("database") if len(databases) > 1 else None, n.get("schema"), n.get("alias") or n.get("name")]      # one database: the connection's
            source = ".".join(str(p) if plain(p) else f'"{p}"' for p in parts if p)
            self.relations[str(n.get("unique_id"))] = Relation(str(n.get("unique_id")), name, source, n)

    def _constraints(self, r: Relation) -> None:
        for c in mappings(r.raw.get("columns")):
            for x in mappings(c.get("constraints")):
                self._constraint(r, x, [str(c.get("name"))])
        for x in mappings(r.raw.get("constraints")):
            self._constraint(r, x, [str(c) for c in x.get("columns") or []])

    def _constraint(self, r: Relation, x: dict[str, Any], columns: list[str]) -> None:
        match x.get("type"):
            case "primary_key" if len(columns) == 1:
                r.primary.append(columns[0])
            case "unique" if len(columns) == 1:
                r.unique.append(columns[0])
            case "primary_key" | "unique" if columns:
                r.together.append(tuple(columns))
            case "not_null":
                r.not_null.update(columns)
            case "foreign_key" if len(columns) == 1 and x.get("to") and len(x.get("to_columns") or []) == 1:
                self._link(r, columns[0], str(x["to"]), str(x["to_columns"][0]), "a foreign key")
            case "foreign_key":
                self.notes.append(f"table {r.table}: a foreign key of {', '.join(columns) or 'no column'} is not read: a join goes by one column and names the other table's (`to`, `to_columns`)")
            case _:
                pass

    # the tests

    def _test(self, t: dict[str, Any]) -> None:
        meta = sub(t, "test_metadata")
        kind, given = meta.get("name"), sub(meta, "kwargs")
        given = {**given, **sub(given, "arguments")}
        r = self._tested(t, given)
        if r is None or sub(t, "config").get("enabled") is False:
            return
        column, some = t.get("column_name") or given.get("column_name"), sub(t, "config").get("where")
        match kind:
            case "unique" | "not_null" if not plain(column) or some:
                if kind == "unique":
                    self.notes.append(f"table {r.table}: the test unique of {column}{f' where {some}' if some else ''} makes no key: a key is one column, unique in every row")
            case "unique":
                r.unique.append(str(column))
            case "not_null":
                r.not_null.add(str(column))
            case "unique_combination_of_columns":
                r.together.append(tuple(map(str, given.get("combination_of_columns") or ())))
            case "relationships" if plain(column) and plain(given.get("field")):
                self._link(r, str(column), str(given.get("to")), str(given["field"]), "a relationships test")
            case "accepted_values" if plain(column) and isinstance(given.get("values"), list):
                r.values[str(column)] = (given["values"], not some and str(sub(t, "config").get("severity") or "error").lower() == "error")
            case _:
                pass

    def _tested(self, t: dict[str, Any], given: dict[str, Any]) -> Relation | None:
        """The relation a test is on: `attached_node`, else the one its `model` names (a manifest before 1.4)."""
        if (r := self.relations.get(str(t.get("attached_node")))) is not None:
            return r
        return self.named(str(given.get("model"))) if t.get("attached_node") is None else None

    def named(self, text: str) -> Relation | None:
        """The relation of `ref('orders')`, or of a name of the database (`"shop"."main"."orders"`)."""
        if (m := REF.search(text)) is not None:
            package, name = (m[1], m[2]) if m[2] else (None, m[1])
            return next((r for r in self.relations.values() if r.raw.get("name") == name and package in (None, r.raw.get("package_name"))), None)
        return next((r for r in self.relations.values() if r.raw.get("relation_name") and _bare(str(r.raw["relation_name"])) == _bare(text)), None)

    def _link(self, r: Relation, column: str, to: str, key: str, said: str) -> None:
        other = self.named(to)
        if other is None:
            source = SOURCE.search(to)
            self.notes.append(f"join {r.table}.{column}: {said} points to {'the source ' + '.'.join(source.groups()) if source else to}, which is no model of the project: not read")
        else:
            self.links.append(Link(r.id, column, other.id, key, said))

    # what is settled of them

    def settle(self) -> None:
        """The key of each table: the primary key, else the column others point to, else one never empty, else the first."""
        pointed = {(x.to, x.key) for x in self.links}
        for r in self.relations.values():
            unique = list(dict.fromkeys(c for c in (*r.primary, *r.unique) if plain(c)))
            if unique:
                r.key = min(unique, key=lambda c: (c not in r.primary, (r.id, c) not in pointed, c not in r.not_null, unique.index(c)))
                if others := [c for c in unique if c != r.key]:
                    self.notes.append(f"table {r.table}: {', '.join(others)} {'is' if len(others) == 1 else 'are'} unique too; the key is {r.key}")
            elif r.together:
                self.notes.append(f"table {r.table}: unique by {' and '.join(r.together[0])} together: a key is one column, made of them in `columns` where something joins to it")

    def unread(self, taken: set[str]) -> None:
        """What of the project is no part of the draft."""
        if left := [r.table for r in self.relations.values() if r.id not in taken]:
            self.notes.append(f"{_listed(left)}: nothing said of {'it' if len(left) == 1 else 'them'} that a model holds (a key, a join, a list of values, a semantic model); not read")
        if saved := [str(q.get("name")) for q in mappings(self.raw.get("saved_queries"))]:
            self.notes.append(f"saved queries {_listed(saved)}: not read; a request of the model says each (`saved`)")


def _names(nodes: list[dict[str, Any]]) -> str:
    return _listed([str(n.get("name")) for n in nodes])


def _listed(names: list[str], most: int = 12) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def _bare(relation: str) -> str:
    return re.sub(r'["`\[\]]', "", relation).lower()


def columns_of(r: Relation) -> Iterator[dict[str, Any]]:
    yield from mappings(r.raw.get("columns"))
