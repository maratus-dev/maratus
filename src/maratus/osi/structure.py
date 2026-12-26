"""Tables, keys and joins of an Ossie document read from its core alone: a dataset becomes a model table (and a fact
when it has metrics), a relationship a join; a self-relationship or a second join to one dataset becomes a role of
its table, with a readable name and a note that says it; a composite key is noted and no join onto it is read."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from .ident import ident, primary_key


class Dataset(Protocol):
    name: str
    table: str
    source: str
    source_is_name: bool
    raw: dict[str, Any]

    def plain(self, name: str) -> str | None: ...


class Structure:
    """What the core's datasets and relationships make of a model (`tables`, `facts`), and where its physical sources
    go: `source:` on a table or a fact when the source is a table's name (docs/reference.md), an Engine override
    (`Imported.tables`) for a trusted document whose source is not a table's name."""

    def __init__(self, sets: Mapping[str, Dataset], facts: dict[str, dict[str, Any]], doc: dict[str, Any], notes: list[str]):
        self.sets, self.facts, self.doc, self.notes = sets, facts, doc, notes
        self.composite: dict[str, list[str]] = {}
        self.legacy: dict[str, str] = {}

    def _set(self, name: str) -> Dataset | None:
        return self.sets.get(name.lower())

    def build(self, model: dict[str, Any]) -> dict[str, str]:
        """The tables, keys, roles, joins, facts and sources of a document without this library's extension."""
        tables: dict[str, dict[str, Any]] = {s.table: {} for s in self.sets.values()}
        names = {s.table for s in self.sets.values()}
        for s in self.sets.values():
            pk = primary_key(s.raw)
            if len(pk) == 1 and s.plain(pk[0]):
                tables[s.table]["key"] = s.plain(pk[0])
            elif pk:
                self.composite[s.table] = pk
                self.notes.append(f"dataset {s.name}: the primary key {', '.join(pk)} is composite; the model joins by one column: "
                                  "the dataset is read without a key and no relationship onto it is read")
            if s.raw.get("unique_keys"):
                self.notes.append(f"dataset {s.name}: unique_keys are not read (the model joins by its key only)")
        for r in self.doc.get("relationships") or []:
            if isinstance(r, dict):
                self._relationship(r, tables)
        role_bases: dict[str, str] = {}
        for s in self.sets.values():
            if s.source != s.table and s.source in names and tables[s.table].get("key") and s.table not in self.facts \
                    and not tables[s.source].get("table"):
                role_bases[s.table] = s.source                   # a role of another dataset's table
        by_source: dict[str, list[Dataset]] = {}
        for s in self.sets.values():
            if s.source_is_name and s.table not in role_bases:
                by_source.setdefault(s.source, []).append(s)
        for src, group in by_source.items():
            if len(group) < 2:
                continue
            base = next((x for x in group if src.split(".")[-1].lower() == x.table.lower()), group[0])
            for x in group:
                if x is not base and x.table not in self.facts and tables[x.table].get("key") and not tables[x.table].get("table"):
                    role_bases[x.table] = base.table              # the same physical table under another name
        for s in self.sets.values():
            if s.source == s.table:
                continue
            if s.table in role_bases:
                tables[s.table]["table"] = role_bases[s.table]
            elif s.source_is_name:
                tables[s.table]["source"] = s.source
            else:
                self.legacy[s.table] = s.source
        model["tables"] = {t: v for t, v in tables.items() if v or t not in self.facts}
        if self.facts:
            model["facts"] = dict(self.facts)
        return dict(self.legacy)

    def sources(self, model: dict[str, Any]) -> dict[str, str]:
        """The physical sources with this library's extension: its model as the library wrote it, with each dataset's
        `source` made to agree with the document's core (a tool that edited it wins), or an override when trusted."""
        tables = model.get("tables")
        if not isinstance(tables, dict):
            tables = {}
        roles = {t: v.get("table") for t, v in tables.items() if isinstance(v, dict)}
        for s in self.sets.values():
            if s.source == s.table or s.table in roles:
                continue
            if not s.source_is_name:
                self.legacy[s.table] = s.source
                continue
            t_entry = tables.get(s.table)
            if isinstance(t_entry, dict) and "source" in t_entry:
                t_entry["source"] = s.source
                continue
            if isinstance(t_entry, dict):
                t_entry["source"] = s.source
            else:
                tables[s.table] = {"source": s.source}
        if tables:
            model["tables"] = tables
        return dict(self.legacy)

    # relationships

    def _relationship(self, r: dict[str, Any], tables: dict[str, dict[str, Any]]) -> None:
        what = f"relationship {r.get('name')}"
        frm_name, to_name = str(r.get("from", "")), str(r.get("to", ""))
        frm, to = self._set(frm_name), self._set(to_name)
        if frm is None or to is None:
            self.notes.append(f"{what}: unknown dataset {frm_name if frm is None else to_name}; not read")
            return
        fc, tc = list(r.get("from_columns") or []), list(r.get("to_columns") or [])
        if len(fc) != 1 or len(tc) != 1:
            self.notes.append(f"{what}: joins by {max(len(fc), len(tc))} fields; the model joins by one column; not read")
            return
        a, b = frm.plain(str(fc[0])), to.plain(str(tc[0]))
        if a is None or b is None:
            self.notes.append(f"{what}: joins by a field that is not a plain column; not read")
            return
        card = r.get("cardinality", "ManyToOne")
        if card == "OneToMany":
            if to.table in self.facts:                  # the rows of a fact, many per row of `from`: the fact joins it
                frm, to, a, b = to, frm, b, a
            else:                                       # several rows per value: a bridge (a customer's segments)
                if to.table in self.composite:
                    self.notes.append(f"{what}: {to.name}'s key is composite ({', '.join(self.composite[to.table])}); not read")
                    return
                if tables[to.table].pop("key", None) is not None:
                    self.notes.append(f"{what}: {to.name} has several rows per value of {b} (one to many); read as a bridge, not by its key")
                tables[to.table]["bridge"] = b
                self._join(tables, frm, to, a, what, r, key=None)
                return
        if to.table in self.composite:
            self.notes.append(f"{what}: {to.name}'s key is composite ({', '.join(self.composite[to.table])}); the model joins by one column; not read")
            return
        key = tables[to.table].get("key") or tables[to.table].get("bridge")
        if key is None:
            tables[to.table]["key"] = b
            key = b
        elif key != b:
            self.notes.append(f"{what}: joins {to.name} by {b}, not by its key {key}; not read (a role of the table would)")
            return
        self._join(tables, frm, to, a, what, r, key=tables[to.table].get("key"))

    def _join(self, tables: dict[str, dict[str, Any]], frm: Dataset, to: Dataset, col: str, what: str, r: dict[str, Any],
              key: str | None) -> None:
        joins = tables[frm.table].setdefault("joins", {})
        def base_of(t: str) -> str:
            v = tables.get(t)
            return str(v.get("table", t)) if isinstance(v, dict) else t
        same = [t for t in joins if base_of(t) == to.table]
        self_join = frm.table == to.table
        if same and (not self_join or len(same) > 0) and len(same) == 1 and joins[same[0]] == col:
            self.notes.append(f"{what}: {'joins ' + frm.name + ' to itself' if self_join else frm.name + ' already joins ' + to.name} "
                              f"by {col}; the join is read already, not read again")
            return
        if self_join or same:
            if key is None:
                self.notes.append(f"{what}: a second join of {frm.name} to {to.name} needs {to.name}'s single-column key to make a role; "
                                  "not read")
                return
            role = self._role_name(r, to, col, tables)
            tables[role] = {"table": to.table, "key": key}
            joins[role] = col
            why = f"joins {frm.name} to itself" if self_join else f"is a second join from {frm.name} to {to.name}"
            self.notes.append(f"{what}: {why}; read as the role {role} of {to.name} ({frm.table}.{col} -> {role}.{key})")
            return
        joins[to.table] = col

    @staticmethod
    def _role_name(r: dict[str, Any], to: Dataset, col: str, tables: dict[str, dict[str, Any]]) -> str:
        taken = set(tables)
        raw = str(r.get("name") or "").strip()
        stem = ident(raw) if raw else ident(f"{to.table}_{col}")
        if stem in taken or not stem:
            fallback = ident(f"{to.table}_{col}")
            stem = fallback if fallback not in taken else stem
        name, n = stem, 2
        while name in taken or not name:
            name = f"{stem}_{n}"
            n += 1
        return name
