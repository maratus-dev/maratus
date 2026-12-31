"""The rows of the version an instance reads, of a fact that holds several versions of a record (SEMANTICS section 1,
"Versions of a record")."""
from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp

from maratus.formula import columns_in, dimensions_of, qualify
from maratus.model import Fact

from .instants import ordering
from .request_words import passes, tree_dims, tree_holds
from .vocabulary import Inst, Refused


class VersionRows:
    def tells(self, fact: Fact, d: str) -> bool:
        """Whether a dimension's value is that of a row's version: its expression reads the column of the versions."""
        x, by = self.m.dimensions.get(d), self.version_columns(fact)
        if x is None or x.measure or x.state or x.take:
            return False
        if x.over:
            return any(self.tells(fact, y) for y in x.over)
        if not x.of_facts and x.table != fact.table:           # on a table the row reaches: by the column that leads there
            route = self.m.route(fact, x.table)
            return bool(route) and route[0].column.lower() in by
        text = dict(x.of_facts).get(fact.name) if x.of_facts else x.expr
        return text is not None and bool(by & {c.lower() for c in columns_in(text)})

    @staticmethod
    def version_columns(fact: Fact) -> set[str]:
        """The columns that tell versions apart: those `version` names or its SQL reads, but one that is itself a value of `per`."""
        return {c.lower() for x in fact.versions.version for c in columns_in(x)} - {x.lower() for x in fact.versions.per}

    def of_version(self, i: Inst, fact: Fact, rows: list[dict]) -> list[dict]:
        """Of each record (within each value of the keys that tell versions apart) the rows of one version: the last, the
        first or the one before the last of the versions of its rows known by as_of that pass the conditions on the version."""
        v, t = fact.versions, fact.table
        value = {x: self.data.column(t, t, qualify(x, t)) for x in (*v.version, *v.per)}         # rowid -> each column's or SQL's value
        value |= {x: {rid: ordering(y) for rid, y in value[x].items()} for x in v.version}
        keys = [self.by[j] for j in self.kept(i) if self.tells(fact, self.by[j])]
        if i.per and self.tells(fact, i.per[2]):
            keys.append(i.per[2])
        if i.version is not None and i.version != v.default and keys:
            raise Refused("the first or the previous version by a key of the version")
        word, asof = i.version or v.default, self.known(i)
        ok = self.version_conditions(i, fact, rows)
        records: dict[tuple, dict[Any, list[dict]]] = {}
        for r, passed in zip(rows, ok, strict=True):
            if passed and (r["date"] is None or r["date"] <= asof or fact.ahead):
                rid = r["__rid"]
                record = (*(value[c][rid] for c in v.per), *(r["dims"][d] for d in keys))
                records.setdefault(record, {}).setdefault(tuple(value[c][rid] for c in v.version), []).append(r)
        out = []
        for versions in records.values():
            line = list(versions)
            for k in reversed(range(len(v.version))):         # column by column: the first decides, the next among its equals
                line = self.in_order(line, k, v.values, word == "first")
            place = 1 if word == "previous" else 0
            if place < len(line):
                out += versions[line[place]]
        return sorted(out, key=lambda r: r["__rid"])

    @staticmethod
    def in_order(versions: list[tuple], k: int, order: tuple, first: bool) -> list[tuple]:
        """The versions by their k-th value, from the first or from the last, those equal in it left as they stand. Either way the values
        `values` does not name come after those it does, and an empty one after every other."""
        named = sorted((x for x in versions if x[k] is not None and x[k] in order), key=lambda x: order.index(x[k]), reverse=not first)
        others = sorted((x for x in versions if x[k] is not None and x[k] not in order), key=lambda x: x[k], reverse=not first)
        return [*named, *others, *(x for x in versions if x[k] is None)]

    def version_conditions(self, i: Inst, fact: Fact, rows: list[dict]) -> list[bool]:
        """Per row, whether it passes the conditions of the instance that read the version: the request's filters and the parts
        of its `where`, those of the filter modifiers, and of the measure's and the modifiers' SQL the parts joined by AND."""
        x = self.m.measures[i.measure]
        specs = [(d, spec) for d, spec in self.own_filters(i).items() if self.tells(fact, d)]
        texts = [x.where]
        for f in sorted(i.filters):
            mod = self.m.modifiers[f]
            specs += [(d, a.spec() if isinstance(a.spec(), dict) else {"in": a.spec()}) for d, a in mod.filters if self.tells(fact, d)]
            texts.append(mod.where)
        wheres = [w for w in self.own_trees(i.ignore) if any(self.tells(fact, d) for d in tree_dims(w))]
        keep = [all(passes(s, r["dims"].get(d)) for d, s in specs) and all(tree_holds(w, r["dims"]) for w in wheres) for r in rows]
        for text in texts:
            for part in self.parts(text) if text else ():
                if self.version_columns(fact) & {c.lower() for c in columns_in(part)} or any(self.tells(fact, d) for d in dimensions_of(part)):
                    keep = [k and y for k, y in zip(keep, self._where(fact.name, part, rows), strict=True)]
        return keep

    @staticmethod
    def parts(text: str) -> list[str]:
        """The conditions a text joins by AND at its top (`BETWEEN a AND b` is one)."""
        held = text.replace("{", "__open_").replace("}", "_close__")
        tree = sqlglot.parse_one(held, read="duckdb")
        parts = [tree]
        while any(isinstance(p, exp.And) for p in parts):
            parts = [q for p in parts for q in ((p.this, p.expression) if isinstance(p, exp.And) else (p,))]
        return [p.sql(dialect="duckdb").replace("__open_", "{").replace("_close__", "}") for p in parts]
