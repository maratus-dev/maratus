"""The value of the entities most like an entity (`peers`, docs/design/peers.md): the measure of each peer, put together per entity.

Not every pair of entities is met. The entities with one value of the number stand together; the values are numbered in their order, and the `nearest: N`
entities of a value are among the N values below it and the N above (each has a candidate at least), so 2 N pairs a value are ranked, by distance, by how
many candidates are nearer. Every candidate as near as the N-th is a peer, so equal distances never depend on the order of the keys."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..notes import Note
from ..resolve import Inst
from .core import _Core
from .sql import agg_t, count_to_t


def _c(n: str, table: str) -> exp.Column:
    """An engine's own column, unquoted."""
    return t.col(n, table, quoted=False)


def _as(x: exp.Expr, name: str) -> exp.Alias:
    return t.alias(x, name, quoted=False)


class _Peers(_Core):
    """A dimension from a measure over the peers of each entity."""

    def of_peers_t(self, name: str, each: exp.Expr) -> exp.Select:
        """(__k, __v): for each entity with a value of `alike_in` and of `same`, the values of its peers in `each` (__k, __v) put together; no row for
        one without peers."""
        p = self.m.dimensions[name].peers
        assert p is not None
        entities = self._shared(self._placed_t(name))
        near = self._shared(self._near_t(entities, p.nearest, p.within))
        itself = t.case([(t.compare(_c("__d", "n"), ">", t.lit(0)), _c("__c", "e"))], t.lit(0))       # a candidate stands among those nearer than any other
        conds = [t.compare(_c("__c", "x"), "=", t.lit(1)), t.compare(_c("__k", "x"), "<>", _c("__k", "e"))]
        if p.nearest is not None:
            conds.append(t.compare(t.minus(_c("__b", "n"), itself), "<", t.lit(p.nearest)))
        value = agg_t(p.agg, _c("__v", "y"), self.d)
        if p.agg not in ("count", "min", "max"):
            value = self.d.steady_t(value)
        return t.select([_as(_c("__k", "e"), "__k"), _as(value, "__v")], t.table(entities, "e"), joins=[
            t.join(t.table(near, "n"), t.compare(_c("__i", "n"), "=", _c("__i", "e"))),
            t.join(t.table(entities, "x"), t.compare(_c("__i", "x"), "=", _c("__j", "n"))),
            t.join(t.subquery(each, "y"), t.compare(_c("__k", "y"), "=", _c("__k", "x")), "LEFT")], where=t.and_(*conds), group_by=[_c("__k", "e")])

    def _shared(self, query: exp.Expr) -> str:
        """The name of a CTE of the statement that holds the query (as lookup_t's), read more than once."""
        return self.apart.setdefault(query, f"__l{len(self.apart)}")

    def _placed_t(self, name: str) -> exp.Select:
        """(__k, __a, __c, __g, __i): each entity with its number, whether it may be a peer (1 or 0), the group of its values of `same`, and the number
        of its value within all of them."""
        ent, p = self.m.entity, self.m.dimensions[name].peers
        assert ent is not None and p is not None
        values, joins = self.own_values_t(str(self.m.dimensions[name].measure), dict.fromkeys(p.reads))
        may = t.case([(t.and_(*(a.sql_t(t.paren(values[d]), self.d) for d, a in p.among)), t.lit(1))], t.lit(0)) if p.among else t.lit(1)
        same = [f"__s{n}" for n in range(len(p.same))]
        rows = t.select([_as(_c(ent.key, ent.table), "__k"), _as(self.d.steady_t(t.cast(t.paren(values[p.alike_in]), "DOUBLE")), "__a"), _as(may, "__c"),
                         *(_as(t.paren(values[d]), s) for d, s in zip(p.same, same, strict=True))], self.rel_t(ent.table, ent.table), joins=joins)
        group = t.window(t.func("dense_rank"), order=[t.ordered(_c(s, "v")) for s in same]) if same else t.lit(1)
        number = t.window(t.func("dense_rank"), order=[t.ordered(_c(s, "v")) for s in [*same, "__a"]])
        return t.select([_as(_c("__k", "v"), "__k"), _as(_c("__a", "v"), "__a"), _as(_c("__c", "v"), "__c"), _as(group, "__g"), _as(number, "__i")], t.subquery(rows, "v"),
                        where=t.and_(*(t.not_(t.is_null(_c(x, "v"))) for x in ("__a", *same))))

    def _near_t(self, entities: str, nearest: int | None, within: float | None) -> exp.Select:
        """(__i, __j, __d, __b): each value beside those near it that candidates have: their distance, and how many candidates are nearer."""
        values = t.select([_as(_c("__g", "r"), "__g"), _as(_c("__i", "r"), "__i"), _as(t.agg("min", _c("__a", "r")), "__a"), _as(t.agg("sum", _c("__c", "r")), "__m")],
                          t.table(entities, "r"), group_by=[_c("__g", "r"), _c("__i", "r")])
        place = t.window(t.agg("sum", t.case([(t.compare(_c("__m", "u"), ">", t.lit(0)), t.lit(1))], t.lit(0))), [_c("__g", "u")], [t.ordered(_c("__a", "u"))])
        placed = self._shared(t.select([*(_as(_c(x, "u"), x) for x in ("__g", "__i", "__a", "__m")), _as(place, "__p")], t.subquery(values, "u")))
        same = t.compare(_c("__g", "w"), "=", _c("__g", "v"))
        sides: exp.Expr = t.table(placed, "v")
        if nearest is not None:       # the places from N below to N above, each met by equality: as a range every pair of the group is met (docs/design/peers.md)
            steps = t.select([t.col("n", "s", quoted=False)], t.subquery(count_to_t(len(str(2 * nearest))), "s"), where=t.compare(t.col("n", "s", quoted=False), "<=", t.lit(2 * nearest)))
            at = t.minus(t.plus(_c("__p", "o"), t.col("n", "s", quoted=False)), t.lit(nearest))
            sides = t.subquery(t.select([*(_as(_c(x, "o"), x) for x in ("__g", "__i", "__a")), _as(at, "__at")], t.table(placed, "o"), joins=[t.join(t.subquery(steps, "s"), how="CROSS")]), "v")
            same = t.and_(same, t.compare(_c("__p", "w"), "=", _c("__at", "v")))
        apart = self.d.steady_t(t.func("abs", t.minus(_c("__a", "v"), _c("__a", "w"))))
        pairs = t.select([_as(_c("__i", "v"), "__i"), _as(_c("__i", "w"), "__j"), _as(apart, "__d"), _as(_c("__m", "w"), "__m")], sides,
                         joins=[t.join(t.table(placed, "w"), same)], where=t.compare(_c("__m", "w"), ">", t.lit(0)))
        upto = t.window(t.agg("sum", _c("__m", "q")), [_c("__i", "q")], [t.ordered(_c("__d", "q"))])
        there = t.window(t.agg("sum", _c("__m", "q")), [_c("__i", "q"), _c("__d", "q")])
        return t.select([*(_as(_c(x, "q"), x) for x in ("__i", "__j", "__d")), _as(t.minus(upto, there), "__b")], t.subquery(pairs, "q"),
                        where=t.compare(_c("__d", "q"), "<=", t.lit(round(within, 6))) if within is not None else None)

    def peers_note(self, i: Inst) -> None:
        """The note PEERS of an instance that reads such a dimension: who the peers are."""
        for name in self.dims(i):
            dim = self.m.dimensions[name]
            if dim.peers is None:
                continue
            note = Note("PEERS", f"{name}: {dim.peers.agg} of {dim.measure} over {dim.peers.text()}; " + (
                f"every one as near as the {dim.peers.nearest}th, so there may be more; " if dim.peers.nearest is not None else "")
                + "never the entity itself, whatever the request's filters keep; a peer without rows of the measure adds nothing")
            if note not in self.notes:
                self.notes.append(note)
