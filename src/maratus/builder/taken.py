"""The first or the last value per entity as a dimension (`take: first`): the lookup a fact's rows are joined to by
their entity (docs/design/first-last-value.md)."""
from __future__ import annotations

import re

from sqlglot import exp

from .. import sqltree as t
from ..formula import AS_OF, dimensions_of, fill, qualify
from ..row_order import stands_t, ties_t
from .conditions import filled_t
from .core import _Core


class _Taken(_Core):
    """The entity's earliest (latest) row of a fact up to as_of, and its value there."""

    def taken_t(self, name: str) -> exp.Select:
        """(__k, __v): for each entity with a row of the fact up to as_of (in the days of its `period`, and up to the fact's last day of data) whose
        value is not empty, the value of its earliest such row (`take: last`: its latest): by the row's date, then its
        `time` (row_order.py), then its own `ties` (without them the fact's, which are the order of time: `last` from their end), then the smallest value (the largest for last). An entity without one has no
        row here: its value is empty."""
        dim, d = self.m.dimensions[name], self.d
        f = self.m.facts[dim.take_fact]
        alias = f.table
        down = dim.take == "last"
        lo, hi = self.counted(name) or (None, None)
        moments = stands_t(f, alias)
        within = [] if dim.ties else ties_t(f, alias, last=down)
        value = qualify(dim.expr, dim.table) if dim.table == alias else dim.found(qualify(dim.expr, dim.table))

        def start() -> exp.Expr:
            return t.piece(f.start(alias))

        def val() -> exp.Expr:
            return t.piece(value)

        def entity() -> exp.Expr:
            return t.piece(f"{alias}.{f.entity}")

        cols: list[exp.Expr] = [t.alias(entity(), "__k", quoted=False), t.alias(t.paren(val()), "__v", quoted=False),
                                *(t.aliased(x, f"__o{n}") for n, x in enumerate(moments)),
                                *(t.aliased(o.this, f"__f{n}") for n, o in enumerate(within)),
                                *(t.alias(t.paren(t.piece(qualify(x, alias))), f"__t{n}", quoted=False) for n, (x, _) in enumerate(dim.ties))]
        known = min(self.mark_day(f) or self.as_of, self.as_of)
        conds: list[exp.Expr] = [t.not_(t.is_null(entity())), t.not_(t.is_null(start())), t.not_(t.is_null(t.paren(val()))),
                                 *self.span_of_t(f, alias, (lo, min(hi, known) if hi else known))]
        hops = list(self.m.route(f, dim.table) or ())
        for read in dimensions_of(dim.take_where):
            hops.extend(h for h in self.m.route(f, self.m.dimensions[read].table) or () if h not in hops)
        joins = self.joined_t(hops)
        if dim.take_where:
            def column(d2: str) -> exp.Expr:
                if d2 == AS_OF:
                    return self.d.as_date_t(self.known_t(f)) if self.mark_t(f) is not None else self.known_t(f)
                return t.piece(self.m.dimensions[d2].sql_at(alias))
            # the fact's own columns are named with its table: a joined table may have a column of the same name (customer_id)
            own = qualify(fill(dim.take_where, lambda x: f'"__read"."{x}"'), alias)
            conds.append(t.paren(filled_t(re.sub(r'"__read"\."(\w+)"', r"{\1}", own), column)))
        if self.mark_t(f) is not None and self.mark_day(f) is None:      # nothing is known after the fact's last day of data
            joins.append(t.join(t.table(f"wm_{f.name}", "__w"), how="CROSS"))
            conds.append(t.compare(d.as_date_t(start()), "<=", t.column("__wm", "__w")))
        # an empty tie last, either way: DuckDB's order of NULLs, which the dialects write as their own (whether a row has a time is a key of its own)
        order = [*(t.ordered(t.column(f"__o{n}"), True if down else None) for n in range(len(moments))),
                 *(t.ordered(t.column(f"__f{n}"), o.args["desc"]) for n, o in enumerate(within)),
                 *(t.ordered(t.column(f"__t{n}"), True if desc else None) for n, (_, desc) in enumerate(dim.ties)),
                 t.ordered(t.column("__v"), True if down else None)]
        rows = t.select(cols, self.valued_rel_t(f, alias), where=t.and_(*conds), joins=joins)
        ranked = t.select([t.column("__k", "__a"), t.column("__v", "__a"),
                           t.alias(t.window(t.func("row_number"), partition=[t.column("__k", "__a")], order=order), "__n", quoted=False)],
                          t.subquery(rows, "__a"))
        return t.select([t.alias(t.column("__k", "__b"), "__k", quoted=False), t.alias(t.column("__v", "__b"), "__v", quoted=False)],
                        t.subquery(ranked, "__b"), where=t.compare(t.column("__n", "__b"), "=", t.lit(1)))
