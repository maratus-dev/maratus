"""A rollup grouped by the key of a table: every dimension of that table and of the tables it joins to is read by a
join to it, in `by`, `filters` (Pedersen 1999; Hurtado and Mendelzon 2002)."""
from __future__ import annotations

from dataclasses import dataclass

from sqlglot import exp

from .. import sqltree as t
from ..formula import dimensions_of
from ..model import Hop, Rollup, value_dims
from ..model.over import inputs
from ..orphans import joined, rolled_not_counted
from ..resolve import Inst
from .conditions import filled_t
from .core import _Core
from .sql import dim_col_t


def hop_orphan_t(h: Hop) -> exp.Expr:
    """1 where the join's key on the row before it is not empty and finds no row of its table, else 0."""
    return t.case([(t.and_(t.not_(t.is_null(t.col(h.column, h.frm, quoted=False))), t.is_null(t.col(h.key, h.to, quoted=False))), t.lit(1))],
                  t.lit(0))


@dataclass(frozen=True, slots=True)
class KeyJoin:
    """A dimension read through a rollup's key dimension K of table T: the joins from the fact to T and from T to the
    dimension's table, both in the model's routes."""
    key: str
    table: str
    up: tuple[Hop, ...]
    down: tuple[Hop, ...]


class _RollupKeys(_Core):
    """The key of a table a rollup is grouped by, and the dimensions it answers through it."""

    def key_dim_of(self, name: str) -> tuple[str, str] | None:
        """(table, its key) when the model dimension `name` is the key column of its table, else None (a dimension from a
        measure, a state, a taken or derived value, or one through a bridge is read from the rows)."""
        dim = self.m.dimensions.get(name)
        if dim is None or dim.measure or dim.state or dim.take or dim.over or dim.of_facts or dim.pick or dim.held or dim.bins:
            return None
        key = self.m.tables.get(dim.table)
        if key is None or dim.table in self.m.bridges:
            return None
        expr = dim.expr.strip()
        if len(expr) > 1 and expr[0] == expr[-1] == '"':
            expr = expr[1:-1]
        return (dim.table, key) if expr.rsplit(".", 1)[-1] == key else None

    def table_route(self, frm: str, to: str) -> tuple[Hop, ...] | None:
        """The joins of `tables` from table `frm` to table `to`, in order; None when no path keeps one value (a bridge)."""
        if frm == to:
            return ()
        queue: list[tuple[str, tuple[Hop, ...]]] = [(frm, ())]
        seen = {frm}
        while queue:
            table, path = queue.pop(0)
            for other, column in self.m.joins.get(table, {}).items():
                if other in seen or other in self.m.bridges:
                    continue
                key = self.m.tables.get(other)
                if key is None:
                    continue
                hop = Hop(table, column, other, key)
                step = (*path, hop)
                if other == to:
                    return step
                seen.add(other)
                queue.append((other, step))
        return None

    def key_dims(self, r: Rollup) -> dict[str, tuple[str, str, tuple[Hop, ...]]]:
        """The key dimensions a rollup holds: its dimension -> (table, the table's key, the joins from the fact)."""
        out: dict[str, tuple[str, str, tuple[Hop, ...]]] = {}
        fact = self.m.facts[r.fact]
        for d in r.dimensions:
            info = self.key_dim_of(d)
            if info is None:
                continue
            table, key = info
            route = self.m.route(fact, table)
            if route is None or not route:        # the fact's own table: its rows are already there (and may have no key)
                continue
            out[d] = (table, key, route)
        return out

    def key_join(self, i: Inst, r: Rollup, d: str) -> KeyJoin | None:
        """How the rollup answers dimension `d` through one of its key dimensions, None when it cannot."""
        dim = self.m.dimensions.get(d)
        if dim is None or dim.measure or dim.state or dim.take or dim.over or dim.of_facts or dim.pick or dim.held:
            return None
        fact = self.fact(i)
        for k, (table, _key, up) in self.key_dims(r).items():
            if d == k:
                return KeyJoin(k, table, up, ())
            if d in r.dimensions:
                continue
            if dim.table == table:
                down: tuple[Hop, ...] = ()
            else:
                route = self.table_route(table, dim.table)
                if route is None:
                    continue
                down = route
            if self.m.route(fact, dim.table) != (*up, *down):
                continue
            return KeyJoin(k, table, up, down)
        return None

    def key_derived(self, i: Inst, r: Rollup) -> dict[str, KeyJoin]:
        """The dimensions the instance needs that the rollup reads by joining the table of a key it holds: the key
        dimension itself (when its table is not the fact's) and the dimensions of that table and of the tables it joins to."""
        out: dict[str, KeyJoin] = {}
        keys = self.key_dims(r)
        for d in self.needs(i):
            if d in r.dimensions and d not in keys:
                continue
            if (join := self.key_join(i, r, d)) is not None:
                out[d] = join
        return out

    def orphan_routes(self, r: Rollup) -> dict[str, tuple[Hop, ...]]:
        """The plain dimensions the rollup's build reads (its own, its measures' value and where dimensions, and the `per`
        dimensions of dimensions from measures) whose joins it counts orphan rows of, each with its hops."""
        fact = self.m.facts[r.fact]
        if fact.interval:
            return {}
        out: dict[str, tuple[Hop, ...]] = {k: up for k, (_table, _key, up) in self.key_dims(r).items()}
        dims = [*r.dimensions]
        for m in r.measures:
            x = self.m.measures[m]
            dims += [*(dimensions_of(x.where) if x.where else ()), *value_dims(x.expr)]
        dims = list(dict.fromkeys([*dims, *inputs(self.m.dimensions, [d for d in dims if d in self.m.dimensions])]))
        for d in dims:
            dim = self.m.dimensions.get(d)
            while dim is not None and d not in out:
                if not (dim.measure or dim.state or dim.take or dim.over or dim.of_facts or dim.pick or dim.held):
                    route = self.m.route(fact, dim.table) or ()
                    n = self.m.bridge(fact, dim.table)
                    route = route[:n] if n is not None else route
                    if route:
                        out[d] = route
                    break
                d = str(dim.per) if dim.per and str(dim.per) in self.m.dimensions else ""
                dim = self.m.dimensions.get(d) if d else None
        return out

    def orphan_hops(self, r: Rollup) -> dict[Hop, int]:
        """The joins of the fact whose orphans the rollup holds counts of, each with an index for its flag."""
        out: dict[Hop, int] = {}
        for hops in self.orphan_routes(r).values():
            for h in hops:
                if h not in out:
                    out[h] = len(out)
        return out

    def orphan_extra(self, r: Rollup) -> list[tuple[str, exp.Expr]]:
        """The flag columns a rollup build reads on the fact's rows: 1 where a join's key is not empty and finds no row."""
        if self.m.facts[r.fact].interval:
            return []
        return [(f'"__ru_or{n}"', hop_orphan_t(h)) for h, n in self.orphan_hops(r).items()]

    def orphan_columns(self, r: Rollup) -> list[tuple[str, str, int, str | None, Hop]]:
        """The hidden columns of a rollup that count orphan rows of the joins its dimensions read: (column, dimension,
        the hop's index, a measure whose `where` filters them or None, the hop)."""
        if self.m.facts[r.fact].interval:
            return []
        hops = self.orphan_hops(r)
        out: list[tuple[str, str, int, str | None, Hop]] = []
        for k, up in self.orphan_routes(r).items():
            for h in up:
                n = hops[h]
                out.append((f"__orphan_{k}_{n}", k, n, None, h))
                out += [(f"__orphan_{k}_{n}_{m}", k, n, m, h) for m in r.measures if self.m.measures[m].where]
        return out

    def orphan_aggs(self, r: Rollup) -> list[tuple[exp.Expr, str]]:
        """The aggregates of a rollup build that fill its hidden orphan count columns."""
        out: list[tuple[exp.Expr, str]] = []
        for col, _k, n, m, _h in self.orphan_columns(r):
            flag = t.col(f"__ru_or{n}")
            if m is None:
                out.append((t.agg("sum", flag), col))
            else:
                cond = t.paren(filled_t(self.m.measures[m].where or "", dim_col_t))
                out.append((t.agg("sum", t.case([(cond, flag)], t.lit(0))), col))
        return out

    def key_dims_used(self, i: Inst, r: Rollup) -> set[str]:
        """The key dimensions of the rollup whose tables the instance joins (the rows after a stale rollup's day are
        grouped by them too)."""
        return {j.key for j in self.key_derived(i, r).values()}

    def source_names(self, i: Inst, r: Rollup) -> list[tuple[str, str]]:
        """The columns the rows of the instance's rollup expose: those of the table and the dimensions read through its
        key."""
        derived = self.key_derived(i, r)
        keys = {j.key for j in derived.values()}
        out: list[tuple[str, str]] = []
        have: set[str] = set()
        for c, n in self.rollup_names(r):
            if any(n == f'"__d_{k}"' and k not in derived for k in keys):
                continue
            if n not in have:
                have.add(n)
                out.append((c, n))
        for d in derived:
            col = f'"__d_{d}"'
            if col not in have:
                have.add(col)
                out.append((col, col))
        return out

    def key_unique_why(self, table: str) -> str | None:
        """Why the key of a table may not be trusted as unique, None when the engine checked it and it is."""
        if (x := self.m.repeats.get(table)) is not None and x.compared:       # built by a plain join, before that was known
            return (f"it groups by the key of {table}, which a join compares converted to another type and then finds repeated: a rollup built before that was "
                    "known counts the rows joined to it more than once")
        if self.key_checks is None:
            return f"it groups by the key of {table}, and its key was not checked as unique (the engine has no data profile, or check_keys=False)"
        n = self.key_checks.get(table)
        if n is None:
            return f"it groups by the key of {table}, and its key was not checked as unique by the data profile"
        if n > 0 and table not in self.m.repeats:       # else it is joined one row per key
            return f"it groups by the key of {table}, whose key repeats in the data ({n:,} row{'s' if n != 1 else ''}): a join to it would count its rows more than once"
        return None

    def orphan_plan(self, r: Rollup) -> tuple[set[str], list[Hop], list[Hop]]:
        """(the keys whose tables are joined for the orphan joins of the answer, the joins after those tables, the
        orphan joins after a key table): the joins of `fact_orphans` that the rollup's keys can reach."""
        fact = self.m.facts[r.fact]
        hops = self.fact_orphans.get(fact.name, ())
        keys = self.key_dims(r)
        if not hops or not keys or fact.interval:
            return set(), [], []
        ups = {h for _table, _key, up in keys.values() for h in up}
        need: set[str] = set()
        edges: list[Hop] = []
        down: list[Hop] = []
        for h in hops:
            if h in ups or h in down:
                continue
            route = self.m.route(fact, h.to) or ()
            if h not in route:
                continue
            at = route.index(h)
            best: tuple[str, tuple[Hop, ...]] | None = None
            for k, (_table, _key, up) in keys.items():
                if at < len(up) or route[:len(up)] != up:
                    continue
                if best is None or len(up) > len(best[1]):
                    best = (k, up)
            if best is None:
                continue
            k, up = best
            need.add(k)
            for e in route[len(up):at + 1]:
                if e not in edges:
                    edges.append(e)
            down.append(h)
        return need, edges, down

    def down_hops(self, i: Inst, r: Rollup) -> dict[Hop, int]:
        """The joins from a key table to the tables the instance reads its dimensions through and those the answer's
        orphan joins make after a key table, each with an index for its flag in the rows of its source."""
        out: dict[Hop, int] = {}
        for j in self.key_derived(i, r).values():
            for h in j.down:
                if h not in out:
                    out[h] = len(out)
        for h in self.orphan_plan(r)[2]:
            if h not in out:
                out[h] = len(out)
        return out

    def key_source(self, base: exp.Expr, i: Inst, r: Rollup) -> exp.Expr:
        """`base` (the rollup's rows under the names of its table) with the joins to the tables of the keys it holds, so
        that the dimensions read through them are columns as a fact's CTE has them (`__d_<dimension>`), and those
        needed to count the orphan rows of the answer's joins after those tables."""
        derived = self.key_derived(i, r)
        extra_keys, extra_edges, _down = self.orphan_plan(r)
        if not derived and not extra_keys and not extra_edges:
            return base
        joined(self.fact(i).name, [h for h in dict.fromkeys([*(h for j in derived.values() for h in (*j.up, *j.down)), *extra_edges])
                                   if self.m.orphans.get(h.to, "warn") != "accept"])
        keys = {j.key for j in derived.values()}
        names = self.rollup_names(r)
        cols: list[exp.Expr] = []
        for c, n in names:
            key = next((k for k in keys if n == f'"__d_{k}"'), None)
            cols.append(t.aliased(t.column(n, "b"), f'"__ru_key_{key}"' if key else n))
        wrapped = t.select(cols, t.subquery(base, "b"))
        out: list[exp.Expr] = [t.star("k")]
        joins: list[exp.Join] = []
        tables: set[str] = set()

        def key_of(key: str) -> str:
            return f"__ru_key_{key}" if key in keys else f"__d_{key}"

        key_info = self.key_dims(r)
        for d, j in derived.items():
            if j.table not in tables:
                tables.add(j.table)
                joins.append(t.join(self.one_rel_t(j.table, j.table),
                                    t.compare(t.col(self.m.tables[j.table] or "", j.table, quoted=False), "=", t.col(key_of(j.key), "k")), "LEFT"))
            for h in j.down:
                if h.to not in tables:
                    tables.add(h.to)
                    joins.append(t.join(self.one_rel_t(h.to, h.to, h),
                                        t.compare(t.col(h.key, h.to, quoted=False), "=", t.col(h.column, h.frm, quoted=False)), "LEFT"))
            out.append(t.aliased(t.piece(self.m.dimensions[d].sql), f'"__d_{d}"'))
        for k in key_info:
            if k not in extra_keys or k in keys:
                continue
            table, _key, _up = key_info[k]
            if table in tables:
                continue
            tables.add(table)
            joins.append(t.join(self.one_rel_t(table, table),
                                t.compare(t.col(self.m.tables[table] or "", table, quoted=False), "=", t.col(key_of(k), "k")), "LEFT"))
        for h in extra_edges:
            if h.to not in tables and h.frm in tables:
                tables.add(h.to)
                joins.append(t.join(self.one_rel_t(h.to, h.to, h),
                                    t.compare(t.col(h.key, h.to, quoted=False), "=", t.col(h.column, h.frm, quoted=False)), "LEFT"))
        for h, idx in self.down_hops(i, r).items():
            out.append(t.aliased(hop_orphan_t(h), f'"__ru_dn_{idx}"'))
        return t.select(out, t.subquery(wrapped, "k"), joins=joins)

    def rolled_orphans(self, members: list[Inst], table: str) -> tuple[list[exp.Expr], list[tuple[str, Hop]], list[Hop]]:
        """The part's rows and columns that count the orphan rows of the joins the rollup's key dimensions make, as the
        fact's rows would: (expressions selected from the source, (column of the part, hop) of each count, joins the
        rollup part reads but cannot count)."""
        i = next((m for m in members if m in self.rolled), None)
        if i is None:
            return [], [], []
        fact, r = self.fact(i), self.rolled[i]
        if self.m.facts[r.fact].interval:                 # a state counts no orphans in the statement
            return [], [], []
        hops = self.fact_orphans.get(fact.name, ())
        ups = self.orphan_hops(r)
        downs = self.down_hops(i, r)
        possible = [h for h in hops if h in ups or h in downs]
        joined(fact.name, possible)
        if not self.d.counts_orphans or i.shift:          # a shift's copy of the rows counts no orphans in the statement
            return [], [], []
        wm = next((m.measure for m in members if m in self.rolled and self.m.measures[m.measure].where), None)
        hidden = self.orphan_columns(r)
        rows: list[exp.Expr] = []
        out: list[tuple[str, Hop]] = []
        unknown: list[Hop] = []
        weight = f'"__rows_{wm}"' if wm else '"__rows"'
        for h in hops:
            if self.m.orphans.get(h.to, "warn") == "accept":
                continue
            if h in ups:
                col = next((c for c, _k, _n, m, hh in hidden if hh == h and m == wm), None)
                if col is None:
                    unknown.append(h)
                    rolled_not_counted(fact.name, h)
                    continue
                name = f"__ru_o{len(out)}"
                rows.append(t.alias(t.col(col, table), name))
                out.append((name, h))
            elif h in downs:
                name = f"__ru_o{len(out)}"
                rows.append(t.alias(t.times(t.col(f"__ru_dn_{downs[h]}", table), t.column(weight, table)), name))
                out.append((name, h))
            else:
                unknown.append(h)
                rolled_not_counted(fact.name, h)
        return rows, out, unknown
