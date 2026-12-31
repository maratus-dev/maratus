"""A state read as running totals: the sums of its rows' starts less their ends, read on the day of each piece, and the
rows as events at their ends (states.py says when)."""
from __future__ import annotations

from functools import partial

from sqlglot import exp

from .. import sqltree as t
from ..formula import columns_in, fill
from ..model import (
    Fact,
)
from ..model.refs import IDENT
from ..resolve import Inst
from ..savings import saves
from ..sqltree import Piece
from .core import _Core
from .moments import _alias, _col
from .state_floats import Held, blocks_t, fixed_t, held_as, rest_t


class _Running(_Core):
    """Running totals of a state's starts and ends, its rows numbered and summed, and its rows as ends."""

    def numbered_t(self, i: Inst, sql: Piece, names: list[str]) -> exp.CTE:
        """The CTE of a state's rows read on days (`sql`, with the columns `names`); for a state that meets the bridges
        after (late()), each row read numbered (__rid), so that it is counted once in each value met through them."""
        if not self.late(i):
            self.names[self.origin(i)] = names
            return t.cte(self.origin(i), sql)
        self.names[self.origin(i)] = [*names, *(["__rid"] if "__rid" not in names else [])]
        if "__rid" in names:      # numbered before the rows were cut into parts (once.py)
            self.names[self.origin(i)].append("__a")
            return t.cte(self.origin(i), sql)
        cols = [*(_alias(_col(c, "q"), c) for c in names), t.alias(t.window(t.func("row_number")), "__rid", quoted=False)]
        return t.cte(self.origin(i), t.select(cols, t.subquery(t.piece(sql), "q")))

    def read_by(self, insts: list[Inst], dims: list[str], columns: list[str]) -> tuple[list[str], list[str]]:
        """The columns and the dimensions of the fact's rows that the instances' keys and conditions read (not their values)."""
        read = {c.name for x in insts for e in [*(e for _, e in self.keys_t(x)), *self.conds_t(x)] for c in t.columns_in(e)}
        cols = list(dict.fromkeys(c for x in insts for c in self.used_columns(x, value=False) if c in columns))
        return cols, [x for x in dims if f"__d_{x}" in read]

    def slot(self, insts: list[Inst]) -> list[tuple[str, str | None, str]]:
        """For each value the instances read from the CTE of their state (once per aggregate and expression): its number, the
        SQL of the value on a row of the fact (r), and its aggregate."""
        name, out = self.origin(insts[0]), []
        for x in insts:
            m = self.m.measures[x.measure]
            if (name, m.agg, m.expr) in self.slots:
                continue
            n = self.slots[(name, m.agg, m.expr)] = len(self.slots)
            out.append((str(n), m.expr and fill(m.expr, lambda d: f'r."__d_{d}"'), str(m.agg)))      # a {dimension}: its value on the row
        return out

    def summed_rows_t(self, insts: list[Inst], dims: list[str], columns: list[str]) -> tuple[exp.Select, list[str], list[str]]:
        """For summed(): the fact's rows summed up (__v<n>) per value of what the instances' keys and conditions read and
        per the first and the last day they hold (__f, __l), as a subquery; the dimensions and columns it has."""
        i = insts[0]
        cols, group = self.read_by(insts, dims, columns)
        keys = [*cols, *(f'"__d_{x}"' for x in group)]
        first, last, _ = self.bounds_t(i)
        vals: list[tuple[str, str]] = []
        for n, expr, _ in self.slot(insts):
            assert expr is not None
            vals.append((f"__v{n}", expr))
        inner = [*(_alias(_col(c, "r"), c) for c in keys), t.alias(first, "__f", quoted=False), t.alias(last, "__l", quoted=False),
                 *(_alias(t.piece(e), c) for c, e in vals)]
        outer = [*(_alias(_col(c, "r"), c) for c in [*keys, "__f", "__l"]),
                 *(_alias(t.agg("sum", _col(c, "r")), c) for c, _ in vals)]
        outer += [t.alias(t.lit(None), "__entity", quoted=False), t.alias(t.cast(exp.Null(), "DATE"), "__anchor", quoted=False)]
        body = t.select(outer, t.subquery(t.select(inner, t.table(self.state_rows(i), "r")), "r"),
                        group_by=[_col(c, "r") for c in [*keys, "__f", "__l"]])
        return body, group, [*cols, *(c for c, _ in vals)]

    def state_key_t(self, x: str) -> exp.Expr:
        """What a row of state_cte looks a dimension of a state up by: its entity, or its value of the dimension's `per`."""
        per = self.m.dimensions[x].per
        return self.state_by_t(x, t.col(f"__d_{per}", "q", quoted=True) if per else t.col("__entity", "q", quoted=False))

    def split_days_t(self, sql: Piece, looked: list[str], names: list[str], on: str, at: int | None = None) -> exp.Expr:
        """The rows of a state read on several days (`sql`, with the days touched __a .. __b of the piece __ps .. __pe), cut
        where a dimension of a state changes its value for the entity: each part labelled by the value in force at the
        end of its days (as `last` reads it on a day; at the time `at`), its weight counted over its own days."""
        d = self.d
        for x in looked:
            narrow: list[exp.Expr] = []
            for c in [*names[:-1], "__ps", "__pe"]:
                if c == f'"__d_{x}"':
                    narrow.append(t.alias(self.held_value_t(x, "__s", self.state_key_t(x)), f"__d_{x}", quoted=True))
                else:
                    narrow.append(_alias(_col(c, "q"), c))

            def df() -> exp.Expr:
                return t.col("__df", "__s", quoted=False)

            def dt_() -> exp.Expr:
                return t.col("__dt", "__s", quoted=False)

            narrow.append(t.alias(t.case([(t.and_(t.not_(t.is_null(df())), t.compare(df(), ">", t.col("__a", "q", quoted=False))), df())],
                                          t.col("__a", "q", quoted=False)), "__a", quoted=False))
            narrow.append(t.alias(t.case([(t.and_(t.not_(t.is_null(dt_())), t.compare(dt_(), "<", t.col("__b", "q", quoted=False))), dt_())],
                                          t.col("__b", "q", quoted=False)), "__b", quoted=False))
            on_cond = t.and_(t.compare(t.col("__k", "__s", quoted=False), "=", self.state_key_t(x)),
                             t.paren(t.or_(t.is_null(df()), t.compare(df(), "<=", t.col("__b", "q", quoted=False)))),
                             t.paren(t.or_(t.is_null(dt_()), t.compare(dt_(), ">=", t.col("__a", "q", quoted=False)))))
            joins = [t.join(self.lookup_t(self.day_spans_t(x, at), "__s"), on_cond, "LEFT")]
            sql = t.select(narrow, t.subquery(t.piece(sql), "q"), joins=joins)
        held = t.plus(d.days_t(t.col("__b", "q", quoted=False), t.col("__a", "q", quoted=False)), t.lit(1))
        weight = held if on == "each_day" else t.div(t.cast(held, "DOUBLE"), t.paren(t.plus(
            d.days_t(t.col("__pe", "q", quoted=False), t.col("__ps", "q", quoted=False)), t.lit(1)))) if on == "average" else t.lit(1)
        cols = [*(_alias(_col(c, "q"), c) for c in names[:-1]), t.alias(weight, "__w", quoted=False),
                t.alias(t.col("__a", "q", quoted=False), "__a", quoted=False), t.alias(t.col("__b", "q", quoted=False), "__b", quoted=False)]
        return t.select(cols, t.subquery(t.piece(sql), "q"))

    def running_ctes_t(self, insts: list[Inst], dims: list[str], columns: list[str]) -> list[exp.CTE]:
        """A sum or count read at the end of one day as running totals: each row adds its value on the day it starts and
        takes it away on the day it ends (the day after the last day it holds at the end of), per group of what the
        instances' keys and conditions read; the totals on the day each piece is read. As the hand-written running sum,
        it reads each row twice instead of on every day it holds."""
        d, i = self.d, insts[0]
        name = self.origin(i)
        cols, read = self.read_by(insts, dims, columns)
        group = [*cols, *(f'"__d_{x}"' for x in read)]
        vals: list[tuple[str, exp.Expr]] = []                 # for each value: the rows with a value (__c), and the sum of the values (__v)
        rest: list[tuple[str, exp.Expr]] = []                 # the values that are not added and taken away (__r)
        sums: list[str] = []
        for n, expr, agg in self.slot(insts):
            if expr:
                vals.append((f"__c{n}", t.case([(t.not_(t.is_null(t.paren(expr))), t.lit(1))], t.lit(0))))
            else:
                vals.append((f"__c{n}", t.lit(1)))
            if agg == "sum":
                assert expr is not None
                sums.append(f"__v{n}")
                kind = held_as(self.m, self.fact(i), expr)
                value = partial(lambda e: t.paren(t.piece(e)), expr)
                if kind == "exact":
                    vals.append((f"__v{n}", t.case([(t.not_(t.is_null(t.paren(expr))), value())], t.lit(0))))
                elif kind == "double":
                    vals.append((f"__v{n}", fixed_t(value)))
                if kind != "exact":        # what starts less ends would not give back: in blocks of days (state_floats.py)
                    rest.append((f"__r{n}", value() if kind is None else rest_t(value)))
        names = [alias for alias, _ in vals]
        start0, _, eve0 = self.bounds_t(i)

        def start() -> exp.Expr:
            return t.fresh(start0)

        def eve() -> exp.Expr:
            return t.fresh(eve0)

        def held() -> exp.Expr:     # held at the end (the time) of some day
            return t.and_(t.not_(t.is_null(start())), t.paren(t.or_(t.is_null(eve()), t.compare(eve(), ">=", start()))))

        def g() -> list[exp.Expr]:
            return [_alias(_col(c, "r"), c) for c in group]

        rows, ctes = self.state_rows(i), list[exp.CTE]()
        one: exp.Expr = t.lit(1)
        if self.spans_told(self.fact(i)):        # few spans, whatever the rows: the rows of each are counted once, and not one by one at its start and again at its end
            both = [*vals, *rest]
            whole = [t.duckdb_text(e) for e in (*g(), start(), eve(), *(e for _, e in both))]         # a model's own expression is text sqlglot alone does not print
            summed = [f"__x{n}" for n in range(len(both))]
            if (spans := self.span_ctes.get(key := (rows, *whole))) is None:
                spans = self.span_ctes[key] = f"{rows}_spans{len(self.span_ctes)}"
                body = t.select([*g(), t.alias(start(), "__s", quoted=False), t.alias(eve(), "__e", quoted=False), t.alias(t.agg("count"), "__n", quoted=False),
                                 *(t.alias(t.agg("sum", t.fresh(e)), c, quoted=False) for (_, e), c in zip(both, summed, strict=True))],
                                t.table(rows, "r"), group_by=[*(_col(c, "r") for c in group), start(), eve()])
                ctes.append(t.cte(spans, body))
            rows, one = spans, t.col("__n", "r", quoted=False)
            start0, eve0 = t.col("__s", "r", quoted=False), t.col("__e", "r", quoted=False)
            read_: list[tuple[str, exp.Expr]] = [(alias, t.col(c, "r", quoted=False)) for (alias, _), c in zip(both, summed, strict=True)]
            vals, rest = read_[:len(vals)], read_[len(vals):]
        starts = t.select([*g(), t.alias(start(), "__t", quoted=False), t.alias(one, "__n", quoted=False),
                           *(t.alias(t.fresh(expr), alias, quoted=False) for alias, expr in vals)],
                          t.table(rows, "r"), where=held())
        gone = [t.alias(d.shift_t(eve(), 1, "day"), "__t", quoted=False), t.alias(t.neg(t.fresh(one)), "__n", quoted=False),
                *(t.alias(t.neg(t.paren(t.fresh(expr))), alias, quoted=False) for alias, expr in vals)]
        ends = t.select([*g(), *gone], t.table(rows, "r"), where=t.and_(held(), t.not_(t.is_null(eve()))))
        keys = [_col(c, "u") for c in group]
        daily_cols = [*(_alias(fresh, c) for fresh, c in zip(keys, group)), t.alias(t.col("__t", "u", quoted=False), "__t", quoted=False),
                      t.alias(t.agg("sum", t.col("__n", "u", quoted=False)), "__n", quoted=False),
                      *(t.alias(t.agg("sum", t.col(c, "u", quoted=False)), c, quoted=False) for c in names)]
        daily = t.cte(f"{name}_d", t.select(daily_cols, t.subquery(t.union_all([starts, ends]), "u"),
                                             group_by=[*[_col(c, "u") for c in group], t.col("__t", "u", quoted=False)]))
        # the day each piece is read on, for every group: after the changes of that day, the totals of the piece
        pieces = self.pieces[self.piece_key(i)]

        def at() -> exp.Expr:
            return self.read_day_t(i, t.col("s", "sg", quoted=False), t.col("e", "sg", quoted=False))

        def day() -> exp.Expr:
            return t.col("s" if self.on(i) == "opening" else "e", "sg", quoted=False)

        if group:
            distinct = t.select([_col(c, f"{name}_d") for c in group], t.table(f"{name}_d"), distinct=True)
            groups_from: exp.Expr = t.subquery(distinct, "x")
            groups_joins = [t.join(t.table(pieces, "sg"), how="CROSS")]
        else:
            groups_from, groups_joins = t.table(pieces, "sg"), []
        reads = t.select([*(_alias(_col(c, "x"), c) for c in group), t.alias(at(), "__t", quoted=False),
                          t.alias(t.lit(1), "__k", quoted=False),
                          t.alias(day(), "__date", quoted=False),
                          t.alias(t.lit(None), "__n", quoted=False), *(t.alias(t.lit(None), c, quoted=False) for c in names)],
                         groups_from, joins=groups_joins)
        changes = t.select([*(_col(c, f"{name}_d") for c in group), t.col("__t", quoted=False), t.alias(t.lit(0), "__k", quoted=False),
                             t.alias(t.cast(exp.Null(), "DATE"), "__date", quoted=False), t.col("__n", quoted=False),
                             *(t.col(c, quoted=False) for c in names)],
                            t.table(f"{name}_d"))

        def upto(expr: exp.Expr) -> exp.Expr:
            return t.window(expr, partition=[_col(c, "y") for c in group],
                            order=[t.ordered(t.col("__t", "y", quoted=False)), t.ordered(t.col("__k", "y", quoted=False))], frame="running")

        total_cols = [*(_alias(_col(c, "y"), c) for c in group), t.alias(t.col("__k", "y", quoted=False), "__k", quoted=False),
                      t.alias(t.col("__date", "y", quoted=False), "__date", quoted=False),
                      t.alias(upto(t.agg("sum", t.col("__n", "y", quoted=False))), "__n", quoted=False),
                      *(t.alias(upto(t.agg("sum", t.col(c, "y", quoted=False))), c, quoted=False) for c in names)]
        totals = t.select(total_cols, t.subquery(t.union_all([changes, reads]), "y"))
        where = t.and_(t.compare(t.col("__k", "w", quoted=False), "=", t.lit(1)), t.compare(t.col("__n", "w", quoted=False), ">", t.lit(0)))
        plain = [t.alias(t.cast(exp.Null(), "DATE"), "__anchor", quoted=False), t.alias(t.lit(None), "__entity", quoted=False)]
        if not rest:
            keep = [*(_alias(_col(c, "w"), c) for c in group), *plain, t.alias(t.col("__date", "w", quoted=False), "__date", quoted=False), *(_alias(_col(c, "w"), c) for c in names)]
            return [*ctes, daily, t.cte(name, t.select(keep, t.subquery(totals, "w"), where=where))]
        blocks = blocks_t(d, Held(name, rows, group, start, eve, held, pieces, at, day), rest)
        others = [c for c, _ in rest]
        by = [*group, "__date"]
        one_day = t.select([*(_alias(_col(c, "w"), c) for c in [*by, "__n", *names]), *(t.alias(t.lit(None), c, quoted=False) for c in others)], t.subquery(totals, "w"), where=where)
        beside = t.select([*(_alias(_col(c, "h"), c) for c in by), *(t.alias(t.lit(None), c, quoted=False) for c in ["__n", *names]), *(_alias(_col(c, "h"), c) for c in others)],
                          t.table(f"{name}_h", "h"))

        def total(c: str) -> exp.Expr:
            more = t.func("coalesce", t.agg("sum", _col(f"__r{c[3:]}", "z")), t.lit(0))
            if f"__r{c[3:]}" not in others or c not in sums:
                return t.agg("sum", _col(c, "z"))
            return t.plus(t.cast(t.agg("sum", _col(c, "z")), "DOUBLE"), more) if c in names else more
        keep = [*(_alias(_col(c, "z"), c) for c in group), *plain, _alias(_col("__date", "z"), "__date"),
                *(t.alias(total(c), c, quoted=False) for c in dict.fromkeys([*names, *sums]))]
        return [*ctes, daily, *blocks, t.cte(name, t.select(keep, t.subquery(t.union_all([one_day, beside]), "z"), group_by=[_col(c, "z") for c in by],
                                                            having=t.compare(t.agg("sum", _col("__n", "z")), ">", t.lit(0))))]

    def spans_told(self, f: Fact) -> bool:
        """Whether a row of the fact starts and ends on days made of one and the same column (a snapshot taken as a state: `from: day`, `to: day + 7`): there are
        as many spans then as days in it. For DuckDB; not measured on the others."""
        if not saves("spans_first") or self.d.name != "duckdb" or f.end is None or f.latest_end or f.until == "until_next" or not f.date or f.open:
            return False
        read = {c for x in (f.date, f.end) for c in columns_in(x)}
        return len(read) == 1 and IDENT.fullmatch(f.end) is None

    def end_cte_t(self, f: Fact, dims: list[str], columns: list[str]) -> exp.CTE:
        """The rows of an interval fact that end, on the first day at whose end they no longer hold (the day of `to`; the
        day after its `latest_end`), not before they start; an open row, or one that never started, never ends. So the rows
        held at the end of a day are those held at the end of the day before, plus those that start, minus those that end."""
        def gone() -> exp.Expr:
            return self.d.shift_t(self.capped_t(f, "__eve"), 1, "day")

        at_end = f.name in self.ended         # a dimension of a state read at the moment the row ends: what ended it
        have = self.names[f"f_{f.name}"]       # dimensions through a bridge are met after (source): the row's number and keys
        dims = [x for x in dims if f'"__d_{x}"' in have]

        def date() -> exp.Expr:
            return t.case([(t.compare(gone(), "<", t.col("__date", "r", quoted=False)), t.col("__date", "r", quoted=False))], gone())

        ends = self.axis_ends_t(f) if "__tend" in have else []
        keep: list[exp.Expr] = [*(_alias(_col(c, "r"), c) for c in columns),
                                t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False),
                                *(t.alias(t.col(f'__{"e" if at_end and self.m.dimensions[x].state else "d"}_{x}', "r"),
                                          f"__d_{x}", quoted=True) for x in dims),
                                t.alias(t.col("__anchor", "r", quoted=False), "__anchor", quoted=False),
                                *(_alias(_col(c, "r"), c) for c in have if c.startswith('"__ax_')),
                                *ends,
                                t.alias(date(), "__date", quoted=False),
                                *(_alias(_col(c, "r"), c) for c in have if c in ("__rid", "__own") or c.startswith('"__b_'))]
        self.names[f"f_{f.name}_end"] = [_alias_text(k) for k in keep]
        cond = t.and_(t.not_(t.is_null(self.capped_t(f, "__eve"))), t.not_(t.is_null(t.col("__date", "r", quoted=False))))
        return t.cte(f"f_{f.name}_end", t.select(keep, t.table(f"f_{f.name}", "r"), where=cond))

def _alias_text(node: exp.Expr) -> str:
    """The name of an aliased column as SQL writes it: quoted when it was quoted."""
    assert isinstance(node, exp.Alias)
    name = node.args["alias"]
    assert isinstance(name, exp.Identifier)
    return f'"{name.name}"' if name.quoted else name.name
