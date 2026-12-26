"""The queries read, mined across the log: the date of each fact, the joins, dimensions, conditions (slices and rules),
the definitions of each measure name per author, and each query as a control (docs/design/drafts.md)."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlglot import exp

from ..model.refs import Grain
from . import lives
from .controls import Control, controls, fits
from .exprs import Agg, Col, PerKey, equality
from .log import Entry
from .names import Names, agg_name, condition_name, filter_name, ident
from .parse import PLACE, Cond, Edge, Key, Out, Query, filters_of
from .roles import Role
from .roles import assign as assign_roles
from .tables import Tables

Sure = Literal["high", "medium", "low"]


@dataclass(frozen=True, slots=True)
class Source:
    """The queries an entry came from (their numbers in the log) and their authors."""
    queries: tuple[int, ...]
    authors: tuple[str, ...]

    @staticmethod
    def of(queries: list[Query]) -> Source:
        return Source(tuple(sorted({q.entry.n for q in queries})), tuple(sorted({q.entry.author for q in queries if q.entry.author})))


@dataclass(frozen=True, slots=True)
class Fact:
    name: str
    table: str
    date: str
    guessed: bool                    # the table's only date column, the queries cut by none
    source: Source


@dataclass(frozen=True, slots=True)
class Join:
    edge: Edge
    orphans: int
    source: Source


@dataclass(frozen=True, slots=True)
class Dimension:
    name: str
    table: str
    expr: str
    source: Source
    grouped: int                     # queries that group by it (0: drafted for a condition)


@dataclass(frozen=True, slots=True)
class Modifier:
    name: str
    cond: Cond
    where: str
    source: Source
    rule_of: tuple[str, ...]         # the measures it is part of the definition of
    filters: dict[str, Any] | None = field(default=None, compare=False, hash=False)  # a semi-join's: the modifier's `filters`, not `where`

    def entry(self) -> dict[str, Any]:
        return {"filters": self.filters} if self.filters is not None else {"where": self.where}


@dataclass
class Definition:
    """One author's (or several authors') definition of a measure name: its formula over base measures and its rules."""
    alias: str
    formula: str
    aggs: tuple[Agg, ...]
    rules: frozenset[str]
    queries: list[Query] = field(default_factory=list)
    name: str = ""                   # the measure of the model
    lives: tuple[str, ...] = ()      # the life window of each aggregate as modifiers (`@D7`), '' for none; () for none at all


@dataclass
class Plan:
    facts: dict[str, Fact] = field(default_factory=dict)
    joins: list[Join] = field(default_factory=list)
    entity: dict[str, Any] | None = None
    entity_why: str = ""
    dims: dict[tuple[str, str], Dimension] = field(default_factory=dict)
    bases: dict[Agg, str] = field(default_factory=dict)
    defs: dict[str, list[Definition]] = field(default_factory=dict)
    mods: dict[str, Modifier] = field(default_factory=dict)
    controls: list[Control] = field(default_factory=list)
    unread: list[tuple[Entry, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    columns: dict[str, tuple[str, ...]] = field(default_factory=dict)      # the columns of each fact's table
    entity_columns: dict[str, str] = field(default_factory=dict)          # a fact's column of the entity's key, when named otherwise
    roles: dict[str, Role] = field(default_factory=dict)            # the tables that are a role of another (`acq_campaigns`)
    nested: dict[Agg, dict[str, Any]] = field(default_factory=dict)  # a nested measure's entry: agg, of, per
    inner: dict[str, dict[str, Any]] = field(default_factory=dict)   # what a nested measure aggregates, when a formula: its entry

    def is_base(self, d: Definition) -> bool:
        """Is the definition a base measure of the model itself (one aggregate alone, no rules, named after it)?"""
        return d.formula == f"{PLACE}0" and not d.rules and not any(d.lives) and self.bases[d.aggs[0]] == d.name

    def life(self, d: Definition, i: int) -> str:
        return d.lives[i] if d.lives else ""

    def mods_of(self, d: Definition) -> str:
        return "".join(f"@{self.mods[r].name}" for r in sorted(d.rules, key=lambda r: self.mods[r].name))

    def ref(self, d: Definition) -> str:
        """A definition written out as its base and rules, for the difference: sum_amount@status_not_refunded."""
        if self.is_base(d) or d.formula != f"{PLACE}0":
            return d.name
        return self.bases[d.aggs[0]] + self.mods_of(d) + self.life(d, 0)

    def entry(self, d: Definition) -> dict[str, Any]:
        """The model's entry of a definition that is not a base measure itself: a formula over its bases and rules."""
        text = d.formula
        for i in range(len(d.aggs) - 1, -1, -1):
            text = text.replace(f"{PLACE}{i}", self.bases[d.aggs[i]] + self.mods_of(d) + self.life(d, i))
        return {"expr": text}


def mine(queries: list[Query], tables: Tables, dialect: str = "duckdb") -> Plan:
    return _Miner(queries, tables, dialect).run()


class _Miner:
    def __init__(self, queries: list[Query], tables: Tables, dialect: str):
        self.qs, self.db, self.dialect = queries, tables, dialect
        self.plan = Plan()
        self.names = Names()
        self.fact_names = Names()
        self.dates: dict[str, str] = {}
        self.adopted: dict[tuple[str | None, str, tuple[Agg, ...], tuple[str, ...]], str] = {}

    def run(self) -> Plan:
        self._facts()
        self._fits()
        assign_roles(self)
        self._joins()
        self._entity()
        lives.check(self)
        self._dimensions()
        self._definitions()
        self._modifiers()
        self._controls()
        return self.plan

    # facts and their dates

    def _facts(self) -> None:
        used: dict[str, Counter[str]] = defaultdict(Counter)
        for q in self.qs:
            for c in q.conds:
                if c.bound is not None and c.bound.col.table == q.fact:
                    used[q.fact][c.bound.col.name] += 1
            dated: list[Key | PerKey] = [*q.keys, *(p for o in q.outs for a in o.aggs if a.of is not None for p in a.of.per)]
            for k in dated:
                if k.grain is not None and k.table == q.fact and k.column:
                    used[q.fact][k.column] += 1
            if (x := lives.life(q)) is not None:
                used[q.fact][x.date.name] += 1
        kept: list[Query] = []
        for table in dict.fromkeys(q.fact for q in self.qs):
            its = [q for q in self.qs if q.fact == table]
            if used[table]:
                date, guessed = self._most(table, used[table]), False
            elif len(full := [c for c in self.db.dates(table) if self.db.full(table, c)]) == 1:
                date, guessed = full[0], True
            else:
                why = (f"its table {table} has no date column without empty values" if not full else
                       f"its table {table} has the date columns {', '.join(full)} and the queries cut or group by none of them")
                self.plan.unread += [(q.entry, f"no date for the rows it counts: {why}") for q in its]
                continue
            self.dates[table] = date
            self.plan.columns[table] = tuple(self.db.columns(table) or {})
            name = self.fact_names.give(ident(table.split(".")[-1], "fact"))
            self.plan.facts[table] = Fact(name, table, date, guessed, Source.of(its))
            kept += its
        self.qs = kept

    def _fits(self) -> None:
        """Queries whose window functions the request's calculations do not compute the same way are not read."""
        kept = []
        for q in self.qs:
            if (why := fits(self, q)) is not None:
                self.plan.unread.append((q.entry, why))
            else:
                kept.append(q)
        self.qs = kept

    def _most(self, table: str, used: Counter[str]) -> str:
        """The date column the queries use most; of two used as often, one without empty values (a row without its date
        is in no period), then the first by name."""
        return min(used, key=lambda c: (-used[c], not self.db.full(table, c), c))

    def _date(self, q: Query) -> str:
        return self.dates[q.fact]

    def _is_period(self, q: Query, c: Cond) -> bool:
        """A condition the request holds otherwise than by a filter: its period, or its cohort (a query with a life window)."""
        return (c.bound is not None and c.bound.col == Col(q.fact, self._date(q))) or lives.is_cohort(self, q, c)

    # joins and the entity

    def _joins(self) -> None:
        seen: dict[tuple[Col, Col], list[Query]] = defaultdict(list)
        lefts: dict[tuple[Col, Col], bool] = {}
        bridges: set[tuple[Col, Col]] = set()
        for q in self.qs:
            for e in q.edges:
                seen[(e.many, e.one)].append(q)
                lefts[(e.many, e.one)] = lefts.get((e.many, e.one), True) and e.left
                if e.bridge:
                    bridges.add((e.many, e.one))
        keys: dict[str, set[str]] = defaultdict(set)
        for many, one in seen:
            keys[one.table].add(one.name)
        for (many, one), qs in seen.items():
            if len(keys[one.table]) > 1:
                self.plan.notes.append(f"{one.table} is joined by {', '.join(sorted(keys[one.table]))}: a table has one key; the joins by "
                                       f"{one.name} are left out (queries {', '.join(str(n) for n in Source.of(qs).queries)})")
                continue
            orphans = 0 if lefts[(many, one)] else self.db.orphans(many.table, many.name, one.table, one.name)
            self.plan.joins.append(Join(Edge(many, one, lefts[(many, one)], (many, one) in bridges), orphans, Source.of(qs)))

    def _entity(self) -> None:
        """The column counted distinct most often, when it is the unique key of a table the queries read and that table
        has a date column the queries read (its anchor); first, the entity the queries' life windows count from."""
        if lives.entity(self):
            return
        counted: Counter[str] = Counter()
        for q in self.qs:
            for o in q.outs:
                counted.update(a.expr for a in o.aggs if a.agg == "count_distinct" and a.expr and a.expr.isidentifier())
        if not counted:
            self.plan.entity_why = "no query counts distinct values of a column"
            return
        key = min(counted.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        read = sorted({t for q in self.qs for t in q.tables if t not in self.plan.roles and key in (self.db.columns(t) or {}) and self.db.unique(t, key)})
        if not read:
            self.plan.entity_why = f"{key}, the column counted distinct most often, is the unique key of no table the queries read"
            return
        table = read[0]
        dates = Counter[str]()
        for q in self.qs:
            for c in q.conds:
                dates.update(col.name for col in c.columns if col.table == table and self.db.is_date(table, col.name))
            for k in q.keys:
                if k.table == table and k.column and self.db.is_date(table, k.column):
                    dates[k.column] += 1
        if table in self.dates:
            dates[self.dates[table]] += 1
        if not dates:
            self.plan.entity_why = f"{table} ({key}) could be the entity, but the queries read none of its dates to start a life from"
            return
        anchor = self._most(table, dates)
        self.plan.entity = {"table": table, "key": key, "anchor": anchor}
        self.plan.entity_why = f"{key} is counted distinct in {counted[key]} queries and is the key of {table}; its lives start on {anchor}, the date of it the queries read most"

    # dimensions

    def _dimensions(self) -> None:
        uses: dict[tuple[str, str], list[tuple[Query, str | None]]] = defaultdict(list)
        grains: dict[tuple[str, str], str] = {}
        for q in self.qs:
            for k in q.keys:
                if not self._calendar(q, k.grain, k.table, k.column) and not lives.cohort(self, q, k):
                    uses[(k.table, k.expr)].append((q, k.alias))
                    if k.grain and k.column and k.expr != k.column:
                        grains[(k.table, k.expr)] = f"{k.column}_{k.grain}"     # date_trunc('month', first_seen): first_seen_month
        for q in self.qs:                           # the keys a nested measure goes over (`per`), but a date's grain and the entity
            for p in (p for o in q.outs for a in o.aggs if a.of is not None for p in a.of.per):
                if not self._calendar(q, p.grain, p.table, p.column) and not self.entity_per(q.fact, p):  # type: ignore[arg-type]
                    uses[(p.table, p.expr)].append((q, None))
                    if p.grain and p.column and p.expr != p.column:
                        grains[(p.table, p.expr)] = f"{p.column}_{p.grain}"
        for_conditions: dict[tuple[str, str], list[Query]] = defaultdict(list)
        for q in self.qs:
            for c in q.conds:
                if not self._is_period(q, c):
                    for col in c.columns:
                        for_conditions[(col.table, col.name)].append(q)
        for key in for_conditions:
            uses.setdefault(key, [])
        for (table, expr), found in uses.items():
            aliases = {(a or "").lower() for _, a in found}
            wish = ident(aliases.pop(), "dimension") if len(aliases) == 1 and "" not in aliases else ""
            plain = ident(expr, "") if expr.isidentifier() else ""
            if (role := self.plan.roles.get(table)) is not None:          # acq_channel: the role's word first, the plain name is the table's
                wish = "" if wish == plain else wish
                plain = ident(f"{role.word}_{expr}", "") if plain else ""
            name = self.names.give(*(w for w in (wish, plain, grains.get((table, expr), ""), ident(f"{table.split('.')[-1]}_{expr}", "dimension")) if w))
            qs = [q for q, _ in found] or for_conditions[(table, expr)]
            self.plan.dims[(table, expr)] = Dimension(name, table, expr, Source.of(qs), len({q.entry.n for q, _ in found}))

    def _calendar(self, q: Query, g: Grain | None, table: str, column: str | None) -> bool:
        return g is not None and table == q.fact and column == self._date(q)

    def dim_of(self, col: Col) -> Dimension:
        return self.plan.dims[(col.table, col.name)]

    # measures

    def _definitions(self) -> None:
        slices = self._slices()
        named: dict[tuple[str | None, str, tuple[Agg, ...], tuple[str, ...]], set[str]] = defaultdict(set)
        for q in self.qs:
            for o in q.outs:
                if o.shown:
                    named[(q.entry.author, o.formula, o.aggs, self._lives(o))].add(self._alias(q, o.position))
        self.adopted = {k: next(iter(v)) for k, v in named.items() if len(v) == 1}
        groups: dict[tuple[str, str | None, str, tuple[Agg, ...], tuple[str, ...]], list[Query]] = defaultdict(list)
        for q in self.qs:
            for o in q.outs:
                groups[(self._alias(q, o.position), q.entry.author, o.formula, o.aggs, self._lives(o))].append(q)
        defs: dict[str, dict[tuple[str, tuple[Agg, ...], frozenset[str], tuple[str, ...]], Definition]] = defaultdict(dict)
        for (alias, _, formula, aggs, life), qs in groups.items():
            conds = [{c.sql for c in q.conds if not self._is_period(q, c) and c.sql not in slices} for q in qs]
            rules = frozenset(set.intersection(*conds)) if conds else frozenset()
            d = defs[alias].setdefault((formula, aggs, rules, life), Definition(alias, formula, aggs, rules, lives=life))
            d.queries += qs
        self._name_bases(defs)
        for alias, found in defs.items():
            versions = sorted(found.values(), key=lambda d: (-len({q.entry.n for q in d.queries}), min(q.entry.n for q in d.queries)))
            self.plan.defs[alias] = versions
            self._name_versions(alias, versions)
        self._nested()

    def _lives(self, o: Out) -> tuple[str, ...]:
        """The life window of each aggregate of a measure item, as modifiers; () for none."""
        return tuple(lives.modifier(self, lives.normal(x)) for x in o.lives)

    def _alias(self, q: Query, position: int) -> str:
        """The measure name a measure item says: its alias; for one the query does not select, the alias its author gives
        the same aggregate elsewhere (HAVING count(*) of an author whose count(*) is `orders`)."""
        o = next(o for o in q.outs if o.position == position)
        if not o.shown and (found := self.adopted.get((q.entry.author, o.formula, o.aggs, self._lives(o)))):
            return found
        if o.alias:
            return ident(o.alias, "measure")
        if o.formula == f"{PLACE}0":
            return agg_name(o.aggs[0])
        return f"q{q.entry.n}_column_{position + 1}" if o.shown else f"q{q.entry.n}_measure_{position + 1}"

    def _slices(self) -> set[str]:
        """Conditions that are slices of the question wherever they are: an equality (`=`, IN) that picks members of a
        column grouped by somewhere, or of one compared by equality with other values in other queries."""
        grouped = {Col(k.table, c) for q in self.qs for k in q.keys for c in ([k.column] if k.column else [])}
        grouped |= {Col(k.table, k.expr) for q in self.qs for k in q.keys}
        picked: dict[Col, set[frozenset[Any]]] = defaultdict(set)
        for q in self.qs:
            for c in q.conds:
                if (eq := equality(c.tree)) is not None:
                    picked[eq[0]].add(eq[1])
        out = set()
        for q in self.qs:
            for c in q.conds:
                eq = equality(c.tree)
                if eq is not None and (eq[0] in grouped or len(picked[eq[0]]) > 1):
                    out.add(c.sql)
        return out

    def _name_bases(self, defs: dict[str, dict[Any, Definition]]) -> None:
        """A base measure takes the name of the one measure that is it alone, without rules, in one version; else its parts'."""
        alone: dict[Agg, set[str]] = defaultdict(set)
        users: dict[Agg, set[str]] = defaultdict(set)
        for alias, found in defs.items():
            for d in found.values():
                for a in d.aggs:
                    users[a].add(alias)
                    for inner in a.of.aggs if a.of is not None else ():
                        users[inner].add(alias)
                if d.formula == f"{PLACE}0" and not d.rules and not any(d.lives) and len(found) == 1:
                    alone[d.aggs[0]].add(alias)
        for a in sorted(users, key=Agg.key):
            wish = min(alone[a]) if len(alone[a]) == 1 else ""
            self.plan.bases[a] = self.names.give(*(w for w in (wish, agg_name(a)) if w))

    def _name_versions(self, alias: str, versions: list[Definition]) -> None:
        if len(versions) == 1:
            d = versions[0]
            alone = d.formula == f"{PLACE}0" and not d.rules and not any(d.lives) and self.plan.bases[d.aggs[0]] == alias
            d.name = alias if alone else self.names.give(alias)
            return
        authors = [{q.entry.author for q in d.queries} for d in versions]
        by_author = all(len(a) == 1 and None not in a for a in authors) and len({next(iter(a)) for a in authors}) == len(versions)
        for i, d in enumerate(versions):
            suffix = ident(str(next(iter(authors[i]))), "author") if by_author else chr(ord("a") + i) if i < 26 else str(i + 1)
            d.name = self.names.give(f"{alias}_{suffix}")


    def _nested(self) -> None:
        """The entry of each nested measure: its aggregate, what it aggregates (a base measure, or a formula of them
        named after the view's column), and per what."""
        for a, name in self.plan.bases.items():
            if a.of is None:
                continue
            if a.of.formula == f"{PLACE}0":
                of = self.plan.bases[a.of.aggs[0]]
            else:
                text = a.of.formula
                for i in range(len(a.of.aggs) - 1, -1, -1):
                    text = text.replace(f"{PLACE}{i}", self.plan.bases[a.of.aggs[i]])
                of = next((n for n, e in self.plan.inner.items() if e == {"expr": text}), "")
                if not of:
                    of = self.names.give(*(w for w in (ident(a.of.alias, "measure") if a.of.alias else "", f"{name}_of") if w))
                    self.plan.inner[of] = {"expr": text}
            per = [self.per_name(a.fact, p) for p in a.of.per]
            self.plan.nested[a] = {"agg": a.agg, "of": of, "per": per[0] if len(per) == 1 else per}

    def per_name(self, fact: str, p: PerKey) -> str:
        """A key of a nested measure's `per`: a calendar grain of its fact's date, the entity, or a dimension."""
        if p.grain is not None and p.table == fact and p.column == self.dates.get(fact):
            return p.grain
        if self.entity_per(fact, p):
            return "entity"
        return self.plan.dims[(p.table, p.expr)].name

    def entity_per(self, fact: str, p: PerKey) -> bool:
        """Is the key the entity's own (its key on the fact or on the entity's table)?"""
        e = self.plan.entity
        if e is None or p.grain is not None or p.column is None:
            return False
        own = self.plan.entity_columns.get(fact, e["key"])
        return (p.table == fact and p.column == own and own in (self.db.columns(fact) or {})) or (p.table == e["table"] and p.column == e["key"])

    def definition(self, q: Query, position: int) -> Definition:
        o = next(o for o in q.outs if o.position == position)
        alias = self._alias(q, position)
        life = self._lives(o)
        return next(d for d in self.plan.defs[alias] if d.formula == o.formula and d.aggs == o.aggs and d.lives == life and q in d.queries)

    # conditions as modifiers

    def _modifiers(self) -> None:
        uses: dict[str, list[Query]] = defaultdict(list)
        conds: dict[str, Cond] = {}
        for q in self.qs:
            for c in q.conds:
                if not self._is_period(q, c):
                    uses[c.sql].append(q)
                    conds[c.sql] = c
        rule_of: dict[str, list[str]] = defaultdict(list)
        for versions in self.plan.defs.values():
            for d in versions:
                for r in d.rules:
                    rule_of[r].append(d.name)
        filterable = {s for s, c in conds.items() if filters_of(c)}
        for q in self.qs:                         # a second filter of one column in a query goes through a modifier
            first: set[Col] = set()
            for c in q.conds:
                fs = filters_of(c) if not self._is_period(q, c) else []
                if any(f[0] in first for f in fs):
                    filterable.discard(c.sql)
                else:
                    first |= {f[0] for f in fs}
        for sql, qs in sorted(uses.items(), key=lambda kv: min(q.entry.n for q in kv[1])):
            if len({q.entry.n for q in qs}) < 2 and sql not in rule_of and sql in filterable:
                continue
            c = conds[sql]
            name = self.names.give(filter_name(c) if c.filter else condition_name(c.tree, c.columns))
            if c.filter:
                self.plan.mods[sql] = Modifier(name, c, "", Source.of(qs), tuple(sorted(set(rule_of[sql]))), {self.dim_of(col).name: v for col, v in c.filter})
            else:
                self.plan.mods[sql] = Modifier(name, c, self._placeholders(c.tree), Source.of(qs), tuple(sorted(set(rule_of[sql]))))

    def _placeholders(self, tree: exp.Expr) -> str:
        """The condition over `{dimension}` placeholders, as a modifier's `where` takes it."""
        marks: dict[str, str] = {}

        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column):
                mark = f"__dim{len(marks)}"
                marks[mark] = self.dim_of(Col(node.table, node.name)).name
                return exp.column(mark)
            return node
        text = tree.copy().transform(put).sql(dialect="duckdb")
        for mark, name in sorted(marks.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(mark, "{" + name + "}")
        return text

    # controls

    def _controls(self) -> None:
        controls(self)


