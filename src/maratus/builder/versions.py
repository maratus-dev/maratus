"""A fact that holds several publications of a record (`versions`): which rows an instance reads (docs/design/versions.md).

Each instance reads one version of every record. The rank of a row's version within its record is a column of the fact's rows
(`__ver_<hash>`), computed on the fact's own table before any condition but those on the version itself: a filter on the
version picks among fewer versions, any other cuts the versions picked."""
from __future__ import annotations

import hashlib

from sqlglot import exp

from .. import sqltree as t
from ..errors import Conflict
from ..formula import AS_OF, fill, qualify, requalify
from ..model import ENTITY, IDENT, Fact, Hop
from ..model.facts import Versions
from ..model.neighbours import ROW
from ..model.versions import tells_versions
from ..recorded import record
from ..resolve import Inst, _show
from ..sqltree import duckdb_text
from ..version_rows import READ
from .conditions import filled_t
from .core import _Core

DIM = "__d_"                    # a dimension's value in a condition's text, as the fact's rows name it


def _on_own(x: str) -> exp.Expr:
    """A value of `version` or `per` on a row of the fact's own table (aliased ROW): a column, or SQL over the columns."""
    return t.column(x, ROW) if IDENT.fullmatch(x) else t.piece(f"({qualify(x, ROW)})")


def _dimension(c: exp.Column) -> str | None:
    """The dimension whose value a column of a condition stands for, None for a column of the table."""
    return c.name.removeprefix(DIM) if c.name.startswith(DIM) else None


class _Versions(_Core):
    """The version of each record an instance reads."""

    def version_keys(self, i: Inst) -> list[str]:
        """The keys of the instance whose values tell versions apart: each row of the answer reads versions of its own."""
        if self.nest(i) or (f := self.fact(i)).versions is None:
            return []
        keys = [self.by[j].name for j in self.kept(i) if self.by[j].kind == "dimension"]
        keys += [i.per[2]] if i.per and i.per[2] != ENTITY else []
        return [d for d in dict.fromkeys([*keys, *sorted(self.rank_per.get(i, ()))]) if tells_versions(self.m, f, d)]

    def version_filters(self, i: Inst) -> list[str]:
        """The dimensions of the version that conditions of the instance read, or its column where a condition in SQL does (for its note)."""
        if self.nest(i) or (f := self.fact(i)).versions is None:
            return []
        named = [d for d in self.dims(i, keys=False) if tells_versions(self.m, f, d) and d not in self.version_keys(i)]
        return named or ([*f.versions.version] if self._version_conds_t(i, f) and not self.version_keys(i) else [])

    def version_column(self, i: Inst) -> list[str]:
        """The column of the fact's rows that ranks the versions of a record as the instance reads them; none for a fact
        without `versions`."""
        f = self.fact(i)
        if f.versions is None or i in self.rolled:
            return []
        keys = self.version_keys(i)
        if i.version is not None and keys:
            raise Conflict(f"{_show(i)}: by {', '.join(keys)} each row is of versions of its own, so there is no {i.version} one to choose in it; "
                           f"add @total({', '.join(keys)}) to compare each version with the {i.version} one of its records, or leave the key out of `by`")
        return [self._ranked(self._version_rank_t(f, f.versions, i.version or f.versions.default, keys, self._version_conds_t(i, f)), self._version_hops(i, f))]

    def _ranked(self, rank: exp.Expr, hops: tuple[Hop, ...] = ()) -> str:
        """The name of the column of the fact's rows that holds a rank (or a value of a record, record_columns)."""
        name = "__ver_" + hashlib.sha256(duckdb_text(rank).encode()).hexdigest()[:10]
        self.version_ranks[name] = rank, hops
        return name

    def _version_hops(self, i: Inst, f: Fact) -> tuple[Hop, ...]:
        """The joins from the fact's own rows to the tables of the dimensions read to choose the instance's versions (the month a statement closes,
        on the table of statements): its keys that tell versions apart, and all that the conditions on the version read. Each to one row by its key."""
        def of(d: str) -> list[Hop]:
            dim = self.m.dimensions[d]
            if dim.over:
                return [h for x in dim.over if x != AS_OF for h in of(x)]
            return [] if dim.of_facts or dim.measure or dim.state or dim.take else list(self.m.route(f, dim.table) or ())
        mods = [self.m.modifiers[name] for name in i.filters]
        read = [*self.version_keys(i), *(d for d, _ in (*self.filters(i), *(x for mod in mods for x in mod.filters)) if tells_versions(self.m, f, d)),
                *(d for _, w in self.filter_trees(i) if any(tells_versions(self.m, f, x) for x in w.dims()) for d in w.dims()),
                *(c.name.removeprefix(DIM) for text in (self.m.measures[i.measure].where, *(mod.where for mod in mods)) if text
                  for part in self._version_parts(f, text) for c in part.find_all(exp.Column) if c.name.startswith(DIM))]
        return tuple(dict.fromkeys(h for d in read for h in of(d)))

    def record_columns(self, v: Versions) -> list[str]:
        """The columns of the fact's rows that tell its records apart: those `per` names, and one made for each SQL in it."""
        return [c if IDENT.fullmatch(c) else self._ranked(_on_own(c)) for c in v.per]

    def version_alone(self, i: Inst) -> str | None:
        """For an instance that reads the version before the last: the column that ranks the versions from the other end, 1 on a row of
        the last one where its record has no other; None for any other instance."""
        f = self.fact(i)
        if i.version != "previous" or f.versions is None or i in self.rolled:
            return None
        rank = self._version_rank_t(f, f.versions, "last", [], self._version_conds_t(i, f))
        rank.set("order", exp.Order(expressions=[t.ordered(o.this, None if o.args.get("desc") else True) for o in rank.args["order"].expressions]))
        return self._ranked(rank, self._version_hops(i, f))

    def version_read(self, i: Inst) -> list[str]:
        """The columns of the fact's rows the instance reads for its version: the rank; for the version before the last what counts the records
        without one (statement_warned.py)."""
        alone, v = self.version_alone(i), self.fact(i).versions
        return self.version_column(i) + ([alone, *self.record_columns(v)] if alone is not None and v is not None else [])

    def version_conds_t(self, i: Inst) -> list[exp.Expr]:
        """The condition that keeps the rows of the version read: the first by the rank (the second: the previous one)."""
        out: list[exp.Expr] = []
        for c in self.version_column(i):
            read: exp.Expr = t.compare(t.column(c), "=", t.lit(2 if i.version == "previous" else 1))
            if self.dormant_markers(self.fact(i)):         # a row made for a dormant entity is no version of a record
                read = t.paren(t.or_(read, t.is_null(t.column(c))))
            out.append(read)
        return out

    def versioned_t(self, f: Fact, columns: list[str]) -> exp.Expr | None:
        """The fact's rows known as of the request with the ranks of their versions among `columns`; None when none is read."""
        if not (ranks := [c for c in columns if c in self.version_ranks]):
            return None
        record(READ + (f.of or f.name))
        rows = self.fact_rel_t(f, ROW) if f.ahead else self.known_rows_t(f, ROW)       # a version dated after as_of is not known yet
        hops = tuple(dict.fromkeys(h for c in ranks for h in self.version_ranks[c][1]))
        cols = [t.star(ROW), *(t.aliased(self.version_ranks[c][0].copy(), c) for c in ranks)]
        return t.subquery(t.select(cols, rows, joins=self.joined_t(hops, {f.table: ROW})), f.table)

    def _version_rank_t(self, f: Fact, v: Versions, word: str, keys: list[str], conds: list[exp.Expr]) -> exp.Expr:
        """dense_rank() of the row's version within its record (and the keys that tell versions apart), among the versions
        that pass the conditions on the version: from the last one, or from the first. A version `values` does not name comes
        after those it does, and an empty one after every other, either way."""
        down = word != "first"
        n = len(v.values)
        order: list[exp.Ordered] = []
        for c in v.version:                     # compared one by one
            places = [(t.compare(_on_own(c), "=", t.lit(x)), t.lit(n - k if down else k + 1)) for k, x in enumerate(v.values)]
            order += [t.ordered(t.case([(t.is_null(_on_own(c)), t.lit(n + 2)), *places], t.lit(n + 1))),
                      t.ordered(_on_own(c), True if down else None)]
        partition = [*(_on_own(c) for c in v.per), *(self._on_row_t(f, d) for d in keys)]
        if conds:
            partition.append(t.case([(t.and_(*conds), t.lit(1))], t.lit(0)))
        return t.window(t.func("dense_rank"), partition, order)

    def _on_row_t(self, f: Fact, d: str) -> exp.Expr:
        """A dimension's value on a row of the fact's own table (aliased ROW), or of a table it joins (_version_hops)."""
        return t.piece(f"({self._on_row(f, d)})")

    def _on_row(self, f: Fact, d: str) -> str:
        dim = self.m.dimensions[d]
        if dim.over:
            return fill(dim.expr, lambda x: duckdb_text(self.d.date_t(self.as_of)) if x == AS_OF else f"({self._on_row(f, x)})")
        route = () if dim.of_facts else self.m.route(f, dim.table)
        if dim.measure or dim.state or dim.take or route is None or self.m.many(f, dim):
            raise Conflict(f"{d}: {f.name} holds several versions of a record, told apart by {', '.join(f.versions.version) if f.versions else ''}, and {d} is read "
                           f"with it through a measure, a state or a bridge: which version it means is chosen before those are read; declare a "
                           f"dimension on its own columns ({{table: {f.table}, expr: ...}}) or on a table it joins by its key")
        return dim.sql if route else requalify(dim.sql_on(f), f.table, ROW)

    def _version_conds_t(self, i: Inst, f: Fact) -> list[exp.Expr]:
        """The conditions of the instance that read the version, on the rows of the fact's own table: they say among which
        versions the last (the first) one is found. Of a condition in SQL, its parts joined by AND."""
        out = [a.sql_t(self._on_row_t(f, d), self.d) for d, a in self.filters(i) if tells_versions(self.m, f, d)]
        out += [w.sql_t(lambda d: self._on_row_t(f, d), self.d) for _, w in self.filter_trees(i) if any(tells_versions(self.m, f, d) for d in w.dims())]
        texts = [self.m.measures[i.measure].where]
        for name in i.filters:
            mod = self.m.modifiers[name]
            out += [a.sql_t(self._on_row_t(f, d), self.d) for d, a in mod.filters if tells_versions(self.m, f, d)]
            texts.append(mod.where)
        return out + [c for text in texts if text for c in self._version_parts_t(f, text)]

    def _version_parts_t(self, f: Fact, text: str) -> list[exp.Expr]:
        """The parts of a condition in SQL (joined by AND) that read the version, on the rows of the fact's own table."""

        def on_row(node: exp.Expr) -> exp.Expr:
            if not isinstance(node, exp.Column) or node.table not in ("", f.table):
                return node
            return self._on_row_t(f, d) if (d := _dimension(node)) else t.column(node.name, ROW)
        return [t.paren(part.copy().transform(on_row)) for part in self._version_parts(f, text)]

    def _version_parts(self, f: Fact, text: str) -> list[exp.Expr]:
        """The parts of a condition in SQL (joined by AND) that read the version, a dimension's value a column __d_<name>."""
        assert f.versions is not None
        by = f.versions.telling
        tree = filled_t(text, lambda d: self.known_t(f) if d == AS_OF else t.col(DIM + d))
        return [part for part in (list(tree.flatten()) if isinstance(tree, exp.And) else [tree])
                if any((tells_versions(self.m, f, d) if (d := _dimension(c)) else c.name.lower() in by) for c in part.find_all(exp.Column))]
