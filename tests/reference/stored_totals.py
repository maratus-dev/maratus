"""The rows an instance reads of a fact whose rows are of several kinds: totals beside their parts (`stored_totals`), and columns that
tell kinds apart (`needs_one`) (SEMANTICS section 1, "Rows of several kinds")."""
from __future__ import annotations

import sqlglot
from sqlglot import exp

from maratus.formula import columns_in, dimensions_of
from maratus.model import Fact

from .request_words import JOINS, tree_leaves
from .vocabulary import Inst, Refused


class KindRows:
    def kinds_refused(self, i: Inst) -> None:
        """Refuse an instance that would add rows of several kinds, whether or not it has rows."""
        if self.m.measures[i.measure].fact:
            self.of_kind(i, self.m.facts[self.m.measures[i.measure].fact], [])

    def of_kind(self, i: Inst, fact: Fact, rows: list[dict]) -> list[dict]:
        """The rows of one kind: of each column of stored totals those of a total, the parts, or (each value on a row of its own) all of them."""
        raw = {r["__rid"]: r for r in self.data.table(fact.table)}
        for column in fact.needs_one:
            lists, _, _ = self.said_of(i, fact, column, set())
            if not (lists is not None and len(lists) <= 1) and not any(self.itself(fact, d, column) for d in self.keys_reading(i, fact, column)):
                raise Refused("rows of several kinds added up")
        for x in fact.stored_totals:
            read = self.read_of(i, fact, x)
            totals = {str(v) for v in x.values}
            if read != "each":
                rows = [r for r in rows if (str(raw[r["__rid"]][x.column]) == read[1] if read != "parts" else
                                            raw[r["__rid"]][x.column] is None or str(raw[r["__rid"]][x.column]) not in totals)]
        return rows

    def read_of(self, i: Inst, fact: Fact, x):
        """("total", value), "parts" or "each"."""
        totals = {str(v) for v in x.values}
        lists, reads, named = self.said_of(i, fact, x.column, totals)
        keys = self.keys_reading(i, fact, x.column)
        if lists is not None and len(lists) == 1 and lists <= totals:
            return "total", next(iter(lists))
        if lists & totals if lists is not None else named:
            if any(self.itself(fact, d, x.column) for d in keys):
                return "each"
            raise Refused("a stored total added to its parts")
        if lists is not None or keys or reads or x.default == "parts":
            return "parts"
        return "total", str(x.values[0])

    def reads_column(self, fact: Fact, d: str, column: str) -> bool:
        """Whether a dimension reads the column on a row of the fact: in its expression, or by the join that leads to its table."""
        x = self.m.dimensions.get(d)
        if x is None or x.measure or x.state or x.take:
            return False
        if x.over:
            return any(self.reads_column(fact, y, column) for y in x.over)
        if not x.of_facts and x.table != fact.table:
            route = self.m.route(fact, x.table)
            return bool(route) and route[0].column == column
        text = dict(x.of_facts).get(fact.name) if x.of_facts else x.expr
        return text is not None and column in columns_in(text)

    def itself(self, fact: Fact, d: str, column: str) -> bool:
        """Whether the dimension is the column: its values are the column's."""
        x = self.m.dimensions.get(d)
        if x is None or x.over or x.bins or x.measure or x.state or x.take or (not x.of_facts and x.table != fact.table):
            return False
        return (dict(x.of_facts).get(fact.name) if x.of_facts else x.expr) == column

    def keys_reading(self, i: Inst, fact: Fact, column: str) -> list[str]:
        keys = [self.by[j] for j in self.kept(i)] + ([i.per[2]] if i.per else [])
        return [d for d in keys if self.reads_column(fact, d, column)]

    def said_of(self, i: Inst, fact: Fact, column: str, totals: set[str]) -> tuple[set[str] | None, bool, bool]:
        """(the values every list of the conditions holds, None without a list; whether anything else reads the column; whether a total is named
        in what is no list and does not leave it out)."""
        m = self.m.measures[i.measure]
        lists: set[str] | None = None
        reads = named = False
        filters = [(d, s if isinstance(s, dict) else {"in": s}) for d, s in self.own_filters(i).items()]
        trees = self.own_trees(i.ignore)
        texts = [m.where] if m.where else []
        for f in i.filters:
            mod = self.m.modifiers[f]
            filters += [(d, a.spec() if isinstance(a.spec(), dict) else {"in": a.spec()}) for d, a in mod.filters]
            texts += [mod.where] if mod.where else []
        while trees:                          # `and` at the top: each of its parts is a condition
            tree = trees.pop()
            for k, part in tree.items():
                if k == "and":
                    trees += part
                elif k not in JOINS:
                    filters.append((k, part if isinstance(part, dict) else {"in": part}))
                else:
                    for d, s in (leaf for one in part for leaf in tree_leaves(one)):
                        if self.reads_column(fact, d, column):
                            reads = True
                            values = s.get("in", []) if isinstance(s, dict) else s
                            named |= bool(totals & {str(v) for v in (values if isinstance(values, list) else [values])})
        for d, s in filters:
            if "in" in s and self.itself(fact, d, column):
                these = {str(v) for v in (s["in"] if isinstance(s["in"], list) else [s["in"]])}
                lists = these if lists is None else lists & these
            elif self.reads_column(fact, d, column):
                reads = True
        trimmed = self.m.modifiers[i.trim[0]].per if i.trim else None
        reads |= trimmed is not None and self.reads_column(fact, trimmed, column)
        for text, where in [*((x, True) for t in texts for x in self.parts(t)), *([(m.expr, False)] if m.expr else [])]:
            if column not in columns_in(text) and not any(self.reads_column(fact, d, column) for d in dimensions_of(text)):
                continue
            values, leaves_out, literals = self.shape(fact, text, column)
            if where and values is not None:
                lists = values if lists is None else lists & values
            else:
                reads = True
                named |= bool(totals & literals) and not (where and leaves_out)
        return lists, reads, named

    def shape(self, fact: Fact, text: str, column: str) -> tuple[set[str] | None, bool, set[str]]:
        """Of a condition: the values it lists for the column itself, whether it leaves values out (`<>`, `NOT IN`), and every constant in it."""
        for d in dimensions_of(text):
            text = text.replace("{" + d + "}", column if self.itself(fact, d, column) else f"__other_{d}")
        node = sqlglot.parse_one(text, read="duckdb").unnest()
        constants = {str(v.this) for v in node.find_all(exp.Literal)}
        values: set[str] | None = None
        if isinstance(node, exp.EQ) and {type(node.this), type(node.expression)} == {exp.Column, exp.Literal} and node.find(exp.Column).name == column or isinstance(node, exp.In) and isinstance(node.this, exp.Column) and node.this.name == column and all(isinstance(v, exp.Literal) for v in node.expressions):
            values = constants
        inner = node.this.unnest() if isinstance(node, exp.Not) else None
        return values, isinstance(node, exp.NEQ) or isinstance(inner, (exp.In, exp.EQ)), constants
