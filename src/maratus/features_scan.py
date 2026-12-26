"""The dates of a feature table as a key of one scan (docs/design/features.md, "One scan for every date").

A feature table stacks one answer per date, each reading the facts up to its date again. For a sum, a count, an average, a
minimum, a maximum or a distinct count of plain rows the answers of all the dates come from one scan of each fact:

1. a row belongs to every date from the first one it is known on: its own date, the main date of its fact when the measure
   follows another one (a refund is known once the order and the refund are), the day its cohort has lived the life
   window (the seventh day of life under @D7). The first such date is the row's number `__i`;
2. the rows are aggregated by the key and `__i`, and added up along the dates of each key (a running sum, a running minimum;
   a distinct value is counted on the first date it is seen on), so a date holds what every date before it held;
3. a window over dates (last(28, day), to_date(month)) also loses rows as the dates go on: its rows, summed up by day, are
   joined to the dates whose windows hold them. No difference of two running sums, which leaves a remainder of floats
   where a ratio divides by 0. A key only a window of a date has rows for is a row of that date (SEMANTICS section 5).

A row dated after a date is in no number of it: the statement of the last date cuts the facts, `__i` the dates before it.
Every rule on which rows count is the builder's, for the last date (its conditions, its joins, its filters): the ones that
depend on as_of only say from which day on a row is known. What the conditions of an instance cannot say so (trims, states,
nested measures, shifts, `period`, dimensions from measures, ...) keeps the stacked form, the whole request.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.lookups import _lived_by
from .builder.sql import DAILY, agg_t
from .calc_words import _calc
from .calcs import _numbers
from .compiler import _prepared
from .dialect import DuckDB
from .formula import parse_reference, reads_as_of
from .model import Fact, Model
from .model.refs import IDENT, lived_day
from .request import Query, is_flag, key_of
from .resolve import Inst, Resolver
from .rounding import as_shown
from .statement_ctes import _entity_left_out, never
from .statement_facts import fact_ctes, rows_read
from .statement_parts import scans
from .statement_types import Scan

AGGS = ("sum", "count", "avg", "min", "max", "count_distinct")       # what a date can take over from the dates before it
DATES, KEYS, ROWS = "__dates", "__keys", "__g"         # CTEs: the dates (__i, __day), a spine's keys (k0, __i), the rows of the table
AT = "__at"                                            # ... each date's keys, where a window may have rows for one the scans have none of


@dataclass(frozen=True, slots=True)
class SpineRows:
    """The rows of a feature table over a spine: `keys`, a SELECT of k0 and __i (the number of the date) that may read the CTE
    `__dates`, whose `__spine` are `days`; `fill`: a key no measure has rows of has its values over no rows, else empty."""
    keys: exp.Expr
    days: tuple[dt.date, ...]
    fill: bool


class _ScanBuilder(_Builder):
    """The builder, whose rows of a fact dated by another of its dates carry the main one too (`__main`)."""

    def fact_select(self, f: Fact, dims: list[str], columns: list[str], anchor_needed: bool,
                    dates: tuple[dt.date | None, dt.date | None] = (None, None), held: dt.date | None = None, undated: bool = False,
                    extra_cols: list[tuple[str, exp.Expr]] | tuple[tuple[str, exp.Expr], ...] = (), orphan_reads: Collection[str] = (),
                    times: tuple[dt.date | None, dt.date | None] = (None, None), starts: tuple[dt.date, dt.date, int] | None = None,
                    pieces: Sequence[tuple[dt.date | None, dt.date | None]] = ()) -> exp.Select:
        if (main := self.m.redated(f)) is not None:
            extra_cols = [*extra_cols, ("__main", self.d.as_date_t(t.piece(main.start(f.table))))]
        return super().fact_select(f, dims, columns, anchor_needed, dates, held, undated, extra_cols, orphan_reads, times, starts, pieces)


def scanned(model: Model, queries: Sequence[Query], front: Sequence[str], tables: dict[str, str], dialect: DuckDB,
            spine: SpineRows | None = None) -> exp.Expr | None:
    """The feature table of the dates (the as_of of each query, oldest first) from one scan of each fact: `front` the names of
    its date columns, then the keys and the measures; None when the request is not of the kinds above."""
    q = queries[-1]
    if len(queries) < 2 or any(replace(x, as_of=q.as_of, spine_keys=None) != replace(q, spine_keys=None) for x in queries):
        return None                    # a relative `period` or `cohort` is another one for each date
    q = replace(q, spine_keys=None)
    if not _plain_request(model, q):
        return None
    first, _, _, _, _ = _prepared(model, replace(q, as_of=queries[0].as_of), dialect)
    model, q, _, _, d = _prepared(model, q, dialect)
    r = Resolver(model, q.guards, q.period, q.reads())
    exprs = [(name, r.ref(name)) for name in q.measures]
    b = _ScanBuilder(model, q, tables, d)
    insts = dict(r.insts)
    if any(_calc(n) is not None for _, e in exprs for n in e.walk()) or not insts or not all(_plain_instance(b, i, first) for i in insts):
        return None
    live = list(insts)
    reads = rows_read(model, q, b, live, None)
    ctes = fact_ctes(model, b, insts, live, live, reads)
    groups, windowed = scans(b, q, model, live, "", {})
    days = [x.as_of for x in queries if x.as_of is not None]
    one = _OneScan(b, q, insts, days, spine, ctes)
    one.build(groups, windowed)
    return one.table(exprs if q.exact else as_shown(model, exprs, [], [])[0], front)


def _plain_request(model: Model, q: Query) -> bool:
    """Whether the request has nothing but measures, plain keys of tables and conditions on such dimensions."""
    plain = Query(q.measures, by=q.by, filters=q.filters, filter_trees=q.filter_trees, as_of=q.as_of, guards=q.guards, min_group=q.min_group, fill=q.fill,
                  formulas=q.formulas, entity=q.entity, anchor=q.anchor, params=q.params, timezone=q.timezone, define=q.define, entity_rows=q.entity_rows, ranges=q.ranges)
    return q == plain and bool(q.by) and all(key_of(model, n).kind == "dimension" for n in q.by)


def _gathered(m: Model, f: Fact, dims: Iterable[str]) -> bool:
    """Whether a table the instance may read (its fact's, those it joins for the dimensions, the entity's) is made of the groups of a fact's
    rows, by itself or through a union or a SELECT: such a table is another one as of each date."""
    if not m.groups:
        return False
    names = {f.table, *(m.entity.table for _ in "e" if m.entity)}
    for table in (m.dimensions[d].table for d in dims):
        names |= {table, *(h.to for h in m.route(f, table) or ())} if table else set()
    seen: set[str] = set()
    while names - seen:
        table = (names - seen).pop()
        seen.add(table)
        source = m.source(table)
        if source in m.groups:
            return True
        names |= set(m.joined_to(table))           # a date or an owner read through a join
        names |= {p.table for p in m.unions[source].parts} if source in m.unions else set(m.queries[source].reads) if source in m.queries else set()
    return False


def _plain_instance(b: _Builder, i: Inst, first: Model) -> bool:
    """Whether as_of only says from which day on each row of the instance is known (and, of a window, until which). `first`: the model
    as the first date's statement has it, where a condition that reads {as_of} holds another day."""
    m, x = b.m, b.m.measures[i.measure]
    if i != Inst(i.measure, i.filters, i.life, window=i.window) or not x.base or x.agg not in AGGS or x.funnel or x.on or (m.entity and m.entity.each):
        return False
    f = b.fact(i)
    main = m.redated(f) or f
    if _gathered(m, f, b.dims(i)) or not IDENT.fullmatch(f.date) or not IDENT.fullmatch(main.date) or f.interval or f.changes or f.ahead or f.grain or f.gaps == "empty" or f.looks_ahead or f.versions or f.stored_totals or f.needs_one or f.uncut or b.missing(i)[1]:
        return False
    if i.life and (i.window or i.life.hours):
        return False
    if first.measures[i.measure] != x or any(first.modifiers[n] != m.modifiers[n] for n in i.filters):
        return False
    if any(reads_as_of(text) for text in (x.expr, x.where, *(m.modifiers[n].where for n in i.filters))):      # ... or, under a watermark, still names it
        return False
    dims = [m.dimensions[n] for n in b.dims(i)]
    return not any(y.measure or y.state or y.take or y.of_facts or y.over or m.many(f, y) for y in dims)


@dataclass(slots=True)
class _OneScan:
    """The statement as it is built: the CTEs so far, and where each instance's value is read in a row of the table."""
    b: _Builder
    q: Query
    insts: dict[Inst, str]
    days: list[dt.date]                  # the as_of of each date, oldest first; __i counts them from 1
    spine: SpineRows | None
    ctes: list[exp.CTE]

    @property
    def keys(self) -> list[str]:
        return [f"k{j}" for j in range(len(self.q.by))]

    def agg(self, i: Inst) -> str:
        return str(self.b.m.measures[i.measure].agg)

    def build(self, groups: dict[Scan, list[Inst]], windowed: list[list[Inst]]) -> None:
        """The parts of the instances, then the rows of the table with each instance's value (`__g`)."""
        days = [t.select([t.alias(t.lit(n), "__i", quoted=False), t.alias(self.b.d.date_t(day), "__day", quoted=False),
                          *([t.alias(self.b.d.date_t(self.spine.days[n - 1]), "__spine", quoted=False)] if self.spine else [])])
                for n, day in enumerate(self.days, 1)]
        self.ctes.append(t.cte(DATES, t.union_all(days)))
        if self.spine is not None:
            self.ctes.append(t.cte(KEYS, self.spine.keys))
        values: dict[Inst, exp.Expr] = {}
        parts: list[tuple[str, list[str]]] = []            # a part's CTE and its columns
        rows_of: dict[Inst, str] = {}                      # an instance -> the column that counts its scan's rows
        for n, (scan, members) in enumerate(groups.items()):
            parts += self._scan(n, scan, members)
            rows_of.update(dict.fromkeys(members, f"__h{n}"))
        if parts:
            self._running(parts)
        for i, rows in rows_of.items():
            values[i] = self._value(i, _c(rows, "r"), "r")
        joins: list[exp.Join] = []
        windows = self._windows(windowed)
        apart = [f"__w{n}" for n, i, _ in windows if not self._covered(i, groups)]      # the windows with rows of keys the scans may have none of
        keys, dated = ("r", "d") if self.spine is None and not apart else ("x", "x")
        for n, i, members in windows:
            w = f"__w{n}"
            self._window(w, i, members)
            joins.append(t.join(t.table(w, f"w{n}"), t.and_(self._same(keys, f"w{n}"), t.compare(_c("__i", dated), "=", _c("__i", f"w{n}"))), "LEFT"))
            values.update({m: self._value(m, _c("__h", f"w{n}"), f"w{n}") for m in members})
        cols: list[exp.Expr] = [t.alias(v, self.insts[i]) for i, v in values.items()]
        there = t.and_(t.compare(_c("__i", "d"), ">=", _c("__i", "r")), t.compare(_c("__i", "d"), "<", _c("__n", "r")))
        run = [t.join(t.table("__run", "r"), t.and_(self._same("r", "x"), t.compare(_c("__i", "r"), "<=", _c("__i", "x")),
                                                    t.compare(_c("__n", "r"), ">", _c("__i", "x"))), "LEFT")] if parts else []
        if self.spine is None and apart:                   # ... and of each date a window of whose holds rows of its key
            by = [*self.keys, "__i"]
            known = [t.select([*_kept(self.keys, "r"), _c("__i", "d")], t.table("__run", "r"), joins=[t.join(t.table(DATES, "d"), how="CROSS")], where=there)]
            self.ctes.append(t.cte(AT, t.union([*(known if parts else []), *(t.select([_c(k) for k in by], t.table(w)) for w in apart)])))
            table_ = t.select([t.alias(_c("__day", "d"), "__day", quoted=False), *_kept(self.keys, "x"), *cols], t.table(AT, "x"),
                              joins=[t.join(t.table(DATES, "d"), t.compare(_c("__i", "d"), "=", _c("__i", "x"))), *run, *joins])
        elif self.spine is None:                           # a row of each date from the first one its key has rows of
            table_ = t.select([t.alias(_c("__day", "d"), "__day", quoted=False), *(t.alias(_c(k, "r"), k, quoted=False) for k in self.keys), *cols],
                              t.table("__run", "r"), joins=[t.join(t.table(DATES, "d"), how="CROSS"), *joins], where=there)
        else:
            if not self.spine.fill:                        # no row of the key's in the answer: empty, not the value over no rows
                has = [t.not_(t.is_null(_c("__i", x))) for x in [*(["r"] if parts else []), *(w[2:] for w in apart)]]
                cols = [t.alias(t.case([(t.or_(*(x.copy() for x in has)), v)]), self.insts[i]) for i, v in values.items()]
            table_ = t.select([t.alias(_c("__day", "d"), "__day", quoted=False), t.alias(_c("__spine", "d"), "__spine", quoted=False),
                               t.alias(_c("k0", "x"), "k0", quoted=False), *cols], t.table(KEYS, "x"),
                              joins=[t.join(t.table(DATES, "d"), t.compare(_c("__i", "d"), "=", _c("__i", "x"))),
                                     *run, *joins])
        self.ctes.append(t.cte(ROWS, table_))

    # ---- the rows of a scan by the first date each is known on

    def _known(self, i: Inst) -> list[tuple[exp.Expr, str]]:
        """(date, column): the days a row of the instance waits for, each on or before the last date (the conditions say so)."""
        out: list[tuple[exp.Expr, str]] = [(_c("__date"), "__d0")]
        if self.b.m.redated(self.b.fact(i)) is not None:
            out.append((_c("__main"), "__d1"))
        if i.life:                     # the day its cohort has lived the window
            back = lived_day(i.life)
            out.append((self.b.d.shift_t(self.b.coh_t(i), back, "day") if back else self.b.coh_t(i), "__d2"))
        return out

    def _number(self, x: str) -> exp.Expr:
        """The number of the first date on or after the day in column x: comparisons halved, seven deep for 120 dates. A row
        without that day is after no date: 1."""
        def tree(lo: int, hi: int) -> exp.Expr:
            if lo == hi:
                return t.lit(lo)
            mid = (lo + hi) // 2
            return t.case([(t.compare(_c(x, "x"), "<=", self.b.d.date_t(self.days[mid - 1])), tree(lo, mid))], tree(mid + 1, hi))
        return t.case([(t.is_null(_c(x, "x")), t.lit(1))], tree(1, len(self.days)))

    def _scan(self, n: int, scan: Scan, members: list[Inst]) -> list[tuple[str, list[str]]]:
        """The parts of one scan: its rows aggregated by the key and the first date each is known on, and for each distinct count
        the values by the first date each is seen on."""
        b, keys = self.b, self.keys
        known = self._known(members[0])
        inner = t.select([*(t.alias(e, f"k{j}", quoted=False) for j, e in scan.keys), *(t.alias(b.value_t(i), f"v{self.insts[i]}") for i in members),
                          *(t.alias(e, c, quoted=False) for e, c in known)], scan.source, where=t.and_(*scan.conds) if scan.conds else None)
        numbers = [self._number(c) for _, c in known]
        rows = t.select([*_kept(keys, "x"), *(t.alias(t.col(f"v{self.insts[i]}", "x"), f"v{self.insts[i]}") for i in members),
                         t.alias(numbers[0] if len(numbers) == 1 else t.func("greatest", *numbers), "__i", quoted=False)], t.subquery(inner, "x"))
        distinct = [i for i in members if self.agg(i) == "count_distinct"]
        source: exp.Expr = t.subquery(rows, "r")
        if distinct:                   # read again by each distinct count
            self.ctes.append(t.cte(f"__r{n}", rows))
            source = t.table(f"__r{n}", "r")
        by = [*keys, "__i"]
        parts, aggs, names = [], list[exp.Expr](), list[str]()
        for i in members:
            v, name = t.col(f"v{self.insts[i]}", "r"), self.insts[i]
            match self.agg(i):
                case "count_distinct":
                    continue
                case "avg":
                    aggs += [t.alias(t.agg("sum", v), name), t.alias(t.agg("count", t.fresh(v)), f"n{name}")]
                    names += [name, f"n{name}"]
                case agg:
                    aggs.append(t.alias(agg_t(agg, v, b.d), name))
                    names.append(name)
        aggs.append(t.alias(t.agg("count"), f"__h{n}", quoted=False))
        self.ctes.append(t.cte(f"__p{n}", t.select([*_kept(by, "r"), *aggs], source, group_by=[_c(k, "r") for k in by])))
        parts.append((f"__p{n}", [*names, f"__h{n}"]))
        for i in distinct:
            v, name = t.col(f"v{self.insts[i]}", "r"), self.insts[i]
            first = t.select([*_kept(keys, "r"), t.alias(t.agg("min", _c("__i", "r")), "__i", quoted=False)], t.table(f"__r{n}", "r"),
                             where=t.not_(t.is_null(v)), group_by=[*(_c(k, "r") for k in keys), t.fresh(v)])
            self.ctes.append(t.cte(f"__p{n}_{name}", t.select([*_kept(by, "r"), t.alias(t.agg("count"), name)], t.subquery(first, "r"),
                                                             group_by=[_c(k, "r") for k in by])))
            parts.append((f"__p{n}_{name}", [name]))
        return parts

    def _running(self, parts: list[tuple[str, list[str]]]) -> None:
        """`__run`: per key and date some of its rows are first known on, each value over the rows known by then, and `__n`, the next such
        date: the row holds from __i until __n."""
        by, table_ = [*self.keys, "__i"], parts[0][0]
        if len(parts) > 1:             # stacked and grouped, not joined: every part read once
            every = [c for _, cs in parts for c in cs]
            stack = [t.select([*(_c(k, table_) for k in by), *(t.aliased(_named(c, p), _written(c)) for p, cs in parts for c in cs)], t.table(table_),
                              joins=[t.join(t.table(p), how="CROSS") for p, _ in parts[1:]], where=never())]      # no rows: the types of the columns
            stack += [t.select([*(_c(k, p) for k in by), *(t.aliased(_named(c, p) if c in cs else t.lit(None), _written(c)) for c in every)], t.table(p))
                      for p, cs in parts]
            self.ctes.append(t.cte("__ev", t.select([*_kept(by, "e"), *(t.aliased(t.agg("max", _named(c, "e")), _written(c)) for c in every)],
                                                    t.subquery(t.union_all(stack), "e"), group_by=[_c(k, "e") for k in by])))
            table_ = "__ev"
        kinds = {self.insts[i]: self.agg(i) for i in self.insts}

        def along(x: exp.Expr) -> exp.Expr:
            return t.window(x, [_c(k, "e") for k in self.keys], [t.ordered(_c("__i", "e"))], "running")

        def running(c: str) -> exp.Expr:
            v = _named(c, "e")
            match kinds.get(c):
                case "min":
                    return along(t.agg("min", v))
                case "max" if type(self.b.d).maximum_t is not DuckDB.maximum_t:      # a max that passes over a NaN: one of them first
                    return t.func("coalesce", along(t.agg("max", t.case([(t.compare(v, "<>", t.fresh(v)), t.fresh(v))]))), along(t.agg("max", t.fresh(v))))
                case "max":
                    return along(t.agg("max", v))
                case _:
                    return along(t.agg("sum", v))
        following = t.window(t.func("lead", _c("__i", "e")), [_c(k, "e") for k in self.keys], [t.ordered(_c("__i", "e"))])
        after = t.func("coalesce", following, t.lit(len(self.days) + 1))
        self.ctes.append(t.cte("__run", t.select([*_kept(by, "e"), t.alias(after, "__n", quoted=False),
                                                  *(t.aliased(running(c), _written(c)) for _, cs in parts for c in cs)], t.table(table_, "e"))))

    def _value(self, i: Inst, rows: exp.Expr, table_: str) -> exp.Expr:
        """An instance's value in a row of the table: as in an answer (statement_tail.part_value), a sum is 0 over no rows and empty over
        only empty values, a count 0, anything else empty."""
        v = t.col(self.insts[i], table_)
        match self.agg(i):
            case "sum":
                return t.case([(t.compare(rows, ">", t.lit(0)), v)], t.lit(0))
            case "count" | "count_distinct":
                return t.cast(t.func("coalesce", v, t.lit(0)), "BIGINT")
            case "avg":
                return t.div(t.cast(v, "DOUBLE"), t.func("nullif", t.col(f"n{self.insts[i]}", table_), t.lit(0)))
            case _:
                return v

    # ---- windows over dates

    def _windows(self, windowed: list[list[Inst]]) -> list[tuple[int, Inst, list[Inst]]]:
        """The windowed instances by part: those of the same rows and window together, each distinct count alone (its values stay in the
        key of the days)."""
        parts: list[list[Inst]] = []
        for members in windowed:
            alone = [i for i in members if self.agg(i) == "count_distinct"]
            parts += [x for x in ([i for i in members if i not in alone], *([i] for i in alone)) if x]
        return [(n, members[0], members) for n, members in enumerate(parts)]

    def _covered(self, i: Inst, scans_: Iterable[Scan]) -> bool:
        """Whether a scan reads every row of the window, whenever it is dated: the window has rows for no key the scan has none of."""
        b = self.b
        read = (b.fact(i).name, b.source_t(i, b.fact(i).table), tuple(b.keys_t(i)), tuple(b.conds_t(i)))
        return any((s.fact, s.source, s.keys, s.conds) == read for s in scans_)

    def _window(self, name: str, i: Inst, members: list[Inst]) -> None:
        """The part of a window: the rows summed up by day, each day in the windows of the dates that hold it."""
        b, d, keys = self.b, self.b.d, self.keys
        main = b.m.redated(b.fact(i)) is not None
        assert i.window is not None
        kind, n, unit = i.window
        rows = t.select([*(t.alias(e, f"k{j}", quoted=False) for j, e in b.keys_t(i)), t.alias(_c("__date"), "__t", quoted=False),
                         *([t.alias(_c("__main"), "__m", quoted=False)] if main else []), *(t.alias(b.value_t(m), f"v{self.insts[m]}") for m in members)],
                        b.source_t(i, b.fact(i).table), where=t.and_(*conds) if (conds := b.conds_t(i)) else None)
        day = [*keys, "__t", *(["__m"] if main else [])]
        distinct = [m for m in members if self.agg(m) == "count_distinct"]
        daily: list[exp.Expr] = []
        out: list[exp.Expr] = []
        for m in members:
            c = self.insts[m]
            v, x = t.col(f"v{c}", "r"), t.col(f"v{c}", "r")
            match self.agg(m):
                case "count_distinct":
                    daily.append(t.alias(v, f"v{c}"))
                    out.append(t.alias(agg_t("count_distinct", x, d), c))
                case "avg":
                    daily += [t.alias(t.agg("sum", v), f"v{c}"), t.alias(t.agg("count", t.fresh(v)), f"n{c}")]
                    out += [t.alias(t.agg("sum", x), c), t.alias(t.agg("sum", t.col(f"n{c}", "r")), f"n{c}")]
                case agg:
                    daily.append(t.alias(agg_t(agg, v, d), f"v{c}"))
                    out.append(t.alias(agg_t(DAILY[agg], x, d), c))
        by_day = t.subquery(t.select([*_kept(day, "r"), *daily], t.subquery(rows, "r"),
                                     group_by=[*(_c(k, "r") for k in day), *(t.col(f"v{self.insts[m]}", "r") for m in distinct)]), "r")
        end: exp.Expr = _c("__day")
        if (mark := b.mark_t(b.fact(i))) is not None:      # it ends on the fact's last day of data, where that comes first
            end = t.func("least", end, t.func("coalesce", mark, _c("__day")))
        first = None if unit is None else b.last_start_t(t.fresh(end), int(n or 0), unit) if kind == "last" else d.trunc_t(unit, t.fresh(end))
        dates = t.subquery(t.select([_c("__i"), t.alias(end, "__e", quoted=False),
                                     *([t.alias(first, "__s", quoted=False)] if first is not None else [])], t.table(DATES)), "d")
        inside = [t.compare(_c("__t", "r"), "<=", _c("__e", "d")), *([t.compare(_c("__t", "r"), ">=", _c("__s", "d"))] if first is not None else []),
                  *([t.paren(t.or_(t.is_null(_c("__m", "r")), t.compare(_c("__m", "r"), "<=", _c("__e", "d"))))] if main else [])]
        cols = [*_kept(keys, "r"), t.alias(_c("__i", "d"), "__i", quoted=False), *out, t.alias(t.agg("count"), "__h", quoted=False)]
        group = [*(_c(k, "r") for k in keys), _c("__i", "d")]
        if self.spine is None:
            part = t.select(cols, by_day, joins=[t.join(dates, how="CROSS")], where=t.and_(*inside), group_by=group)
        else:                          # the spine's keys only, each on its own dates
            part = t.select(cols, t.table(KEYS, "x"), group_by=group, joins=[
                t.join(dates, t.compare(_c("__i", "d"), "=", _c("__i", "x"))), t.join(by_day, t.and_(t.compare(_c("k0", "r"), "=", _c("k0", "x")), *inside))])
        self.ctes.append(t.cte(name, part))

    def _same(self, a: str, b: str) -> exp.Expr:
        return t.and_(*(self.b.d.same_t(_c(k, a), _c(k, b)) for k in self.keys))

    # ---- the table

    def table(self, exprs: list[tuple[str, exp.Expr]], front: Sequence[str]) -> exp.Expr:
        """The statement: the dates, the keys, each measure's formula over its instances; by the entity's key, empty for an entity its
        conditions leave out and before the day it has lived for the measure (SEMANTICS section 13)."""
        b, q, m, final = self.b, self.q, self.b.m, ROWS
        dated = ["__day", *(["__spine"] if self.spine else [])]
        if q.entity_rows is not None and (blank := _entity_left_out(b, dict(self.insts), {}, final, "k0", [*dated, *self.keys])):
            self.ctes.append(blank)
            final = "sl"
        firsts: list[exp.Expr] = []

        def lives_from(name: str) -> str:
            """The column of the entity's row with the first day it has a value of the measure."""
            day = self._lives_from(name)
            if day not in firsts:
                firsts.append(day)
            return f"__a{firsts.index(day)}"
        living = m.entity is not None and m.entity.anchor is not None       # no life: every entity its table holds is one on any day
        refs = frozenset(m.measures)
        out: list[exp.Expr] = []
        for name, e in exprs:
            e = e.transform(_numbers).transform(lambda n: t.col(n.name, "s") if isinstance(n, exp.Column) and not n.table else n)
            ref = parse_reference(name, refs)
            e = t.cast(e, "BOOLEAN") if ref and is_flag(m, ref.name) else e
            if q.entity_rows is not None:
                known = t.compare(_c(lives_from(name), "e"), "<=", _c("__day", "s")) if living else t.not_(t.is_null(_c("__k", "e")))
                e = t.case([(known if self.spine else t.or_(t.is_null(_c("k0", "s")), known), e)])
            out.append(t.alias(e, name))
        joins: list[exp.Join] = []
        if firsts or (q.entity_rows is not None and not living):
            ent = m.entity
            assert ent is not None
            cols = [t.alias(t.piece(f"{ent.table}.{ent.key}"), "__k", quoted=False), *(t.alias(day, f"__a{n}", quoted=False) for n, day in enumerate(firsts))]
            entities = t.subquery(t.select(cols, b.rel_t(ent.table, ent.table), distinct=True), "e")
            joins.append(t.join(entities, t.compare(_c("__k", "e"), "=", _c("k0", "s")), "LEFT"))
        heads = [t.alias(_c(c, "s"), n) for c, n in zip(reversed(dated), front)]
        names = [*front, *q.by]
        tree = t.select([*heads, *(t.alias(_c(k, "s"), n) for k, n in zip(self.keys, q.by)), *out], t.table(final, "s"), joins=joins,
                        order_by=[t.ordered(t.col(n)) for n in names])
        return t.with_(tree, *b.mark_ctes_t(), *b.lookup_ctes_t(), *self.ctes)

    def _lives_from(self, name: str) -> exp.Expr:
        """SQL over the entity's row: the first day the entity has a value of the measure, its anchor, or the last day of the measure's
        longest life window; empty when that is after a fact's own last day of data (features_spine._lived, for every date)."""
        b, d, m = self.b, self.b.d, self.b.m
        ent = m.entity
        assert ent is not None
        ((column, last),) = _lived_by(m, name).items()          # one anchor: an instance of another one is not read here
        day = d.as_date_t(t.piece(f"{ent.table}.{column}"))
        day = d.shift_t(day, last, "day") if last else day
        r = Resolver(m)
        r.ref(name)
        facts = [f for f in dict.fromkeys(b.fact(i).name for i in r.insts) if m.facts[f].bounded]
        if not facts:
            return day
        return t.case([(t.compare(day, "<=", b.known_among_t([m.facts[f] for f in facts])), t.fresh(day))])


def _c(name: str, table_: str | None = None) -> exp.Column:
    """A column of the engine's own names, unquoted."""
    return t.col(name, table_, quoted=False)


def _named(c: str, table_: str) -> exp.Column:
    """A column of a part: an instance's (quoted), or a scan's count of rows (__h0, plain)."""
    return t.col(c, table_, quoted=not c.startswith("__"))


def _written(c: str) -> str:
    return c if c.startswith("__") else f'"{c}"'


def _kept(names: Sequence[str], table_: str) -> list[exp.Expr]:
    return [t.alias(_c(k, table_), k, quoted=False) for k in names]
