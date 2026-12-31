"""The probe of a request's filter values, inside the statement `run` sends (FILTER_MATCHED_NOTHING; diagnostics that only add notes go into the same statement when they are cheap).

Each text value of a filter (`filters`, under `or` and `and` too; `in` and `not`) of a dimension
with rows of its own is looked for in the data: whether it is one of the values there, by plain equality on the column
(never through `lower`, which lowers non-ASCII letters differently in the databases and in Python), and a spelling the
data has case and spaces aside (through `lower(trim(...))`, over the distinct values of those rows). Where it is looked for:

- a dimension of a table with a key (the entity's, a dimension table: the customers' country, the campaigns' channel,
  a role of one): every row of that table;
- a dimension of a fact's table (an order's status, an event's type) or a dimension of facts (`facts:`): the rows of
  that fact (each fact) of the request's `period`, as the fact's CTE cuts them (on the bare column, so a partition or a
  row group outside is skipped), up to as_of without a period; every row of a fact without a date;
- a state, a first or last value: the rows it is taken from, up to as_of whatever the period (the plan in force in March began before);
- a dimension of a table the engine makes of a fact's rows (`groups`, `changes`): the rows of that fact up to as_of, by the SQL of the one column it reads,
  where the column holds a value of one row (first, last, min, max, the key). A value in none of them is in no group; the groups are not made
  once more to look among them, so a value of some row that no group has now is not told: it is not misspelt.

At most MAX_LOOKED values (50), of whole filters in the order of the request: a filter of thousands of values (a BI
tool's chain of OR) and those after it are not looked for. Not probed: a dimension from a measure, over dimensions, behind a bridge (its table
is the bridge), of a column of groups that counts or adds up, of dates, with a closed list (`values:` refuses another value when the request is read), and the calendar keys.

The statement: one row of the probe (`p`, a subquery per dimension, crossed), joined to the answer's rows numbered in the
answer's order (`n`), on a constant: an answer without rows is one row of the probe with empty columns, PROBE_ROW empty.
The answer is read once (ClickHouse and Trino plan a CTE again at each reference).
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .allowed import Allowed, _lit_t
from .builder import _Builder
from .dialect import DuckDB
from .filter_tree import FilterTree, conjuncts
from .filter_values import PROBE_ROW, Looked, Probe, absent_notes, norm
from .formula import columns_in, qualify
from .model import Dimension, Fact, Model
from .model.neighbours import reading
from .model.refs import IDENT
from .noise_small import Small
from .notes import Note
from .orphans import Hoisted
from .probe_like import contexts, like_columns, like_names, mentions, sub_select
from .request import LOW, OTHER, Query
from .resolve import Inst, Resolver
from .row_order import valued_t
from .totals import _order, _total_order, group_sorts
from .unread_entity import without_unread_entity
from .warned import BEYOND, LimitTied, names, warned_names

ONE = "__probe_j"        # the constant both sides of the join have
NUMBER = "__probe_n"     # the row's place in the answer's order
LIMITED = RANK, TIED = "__probe_r", "__probe_t"     # with `limit`: the row's rank by `sort` alone, and the rows equal to it in `sort`
MAX_LOOKED = 50          # values looked for in one statement, of whole filters in the request's order


def _leaves(q: Query) -> list[tuple[str, Allowed, bool]]:
    """(dimension, filter, whether every row must meet it) of the request's filters, those under `or` and `and` too."""
    def under(w: FilterTree) -> list[tuple[str, Allowed, bool]]:
        return [(*w.match, False)] if w.match is not None else [x for p in w.parts for x in under(p)]
    out = [(d, a, True) for d, a in q.filters]
    for w in q.filter_trees:
        for c in conjuncts(w):
            out += [(*c.match, True)] if c.match is not None else under(c)
    return out


def _probed(model: Model, dim: Dimension) -> bool:
    """Whether the dimension's values are looked for in the data (the module's docstring)."""
    if dim.measure or dim.over or dim.pick or dim.held or dim.values or dim.value_type == "date" or (dim.bins and (dim.state or dim.take)):
        return False
    if (h := model.hierarchies.get(dim.table)) is not None:      # a column of the nodes' own table; its level, its distance: any number
        return not h.own(dim)
    return bool(dim.of_facts) or (dim.table not in model.bridges and (not model.is_derived(dim.table) or _made_of(model, dim) is not None))


@dataclass(frozen=True, slots=True)
class _Made:
    """The one column a dimension reads of a table the engine makes of the rows of `source`: a value of one of its rows, `expr`, of those that pass `where`."""
    source: Fact
    column: str
    expr: str
    where: tuple[str, ...]


def _made_of(model: Model, dim: Dimension) -> _Made | None:
    """None where the values of the column are not those of a row (a count, a sum), or the dimension reads several columns."""
    read = columns_in(dim.expr)
    if len(read) != 1:
        return None
    (name,) = read
    if (g := model.grouped(dim.table)) is not None:
        if name in g.per:
            return _Made(model.facts[g.of], name, g.read[g.per.index(name)], (g.where,) if g.where else ())
        c = next((c for c in g.columns if c.name == name and c.agg in ("first", "last", "min", "max")), None)
        return None if c is None or c.expr is None else _Made(model.facts[g.of], name, c.expr, tuple(w for w in (g.where, c.where) if w))
    if (f := model.derived(dim.table)) is None or (ch := f.changes) is None or ch.pick == "avg":
        return None
    expr = ch.key if name == ch.key else dict(ch.values).get(name)
    return None if expr is None else _Made(model.facts[ch.of], name, expr, (ch.where,) if ch.where else ())


def _made_rows(model: Model, q: Query, b: _Builder, dim: Dimension, made: _Made) -> tuple[exp.Expr, exp.Expr, list[exp.Expr], str, bool]:
    """_rows of a dimension of a table the engine makes: its SQL over the values of the rows the table is made of."""
    f = made.source
    names = {x for text in (made.expr, *made.where) for x in columns_in(text)}
    rows = valued_t(model, reading(f, names), partial(b.rel_t, f.table), f.table, b.joined_t)
    known = [t.paren(t.or_(t.is_null(t.piece(f.start(f.table))), t.and_(*span)))] if not f.ahead and (span := b.span_of_t(f, f.table, (None, q.as_of))) else []       # a row without a date is in its group
    values: exp.Expr = t.select([t.alias(t.paren(qualify(made.expr, f.table)), made.column, quoted=False)], rows, where=t.and_(*known, *(t.paren(qualify(w, f.table)) for w in made.where)))
    if not IDENT.fullmatch(dim.expr):           # SQL over a group without a value may give one
        values = t.union_all([values, t.select([t.alias(t.lit(None), made.column, quoted=False)])])
    return t.subquery(values, dim.table), t.piece(_own(dim)), [], f"{f.name}{f' up to {q.as_of}' if known else ''}, whose rows {dim.table} is made of", False


def _computed(dim: Dimension) -> bool:
    """Whether the dimension is computed from the row, not a column of it."""
    return any(IDENT.fullmatch(x) is None for x in ([x for _, x in dim.of_facts] or [dim.expr]))


def _own(dim: Dimension) -> str:
    """The dimension's SQL on the rows of its table; of a state, a first or last value too."""
    return qualify(dim.expr, dim.table) if dim.state or dim.take else dim.own_sql


def _span_words(model: Model, q: Query, facts: list[Fact]) -> str:
    names = ", ".join(f.name for f in facts)
    if q.period:
        return f"the data of the period ({names}, {q.period[0]} to {q.period[1]})"
    return f"the data up to as_of ({names} up to {q.as_of})"


def _rows(model: Model, q: Query, b: _Builder, dim: Dimension) -> tuple[exp.Expr, exp.Expr, list[exp.Expr], str, bool]:
    """(what stands in FROM, the value's expression on it, the conditions that keep the rows, the rows in words,
    whether the rows looked at are only those of the request's period): where the dimension's values are looked for."""
    assert q.as_of is not None
    if not dim.of_facts and (made := _made_of(model, dim) if model.is_derived(dim.table) else None) is not None:
        return _made_rows(model, q, b, dim, made)
    if dim.state or dim.take:         # taken from rows before the period too
        q = replace(q, period=None)
    dates: tuple[dt.date | None, dt.date | None] = (q.period[0], q.period[1]) if q.period else (None, q.as_of)
    if dim.of_facts:                   # each fact's value over its rows of the period, stacked
        facts = [model.facts[n] for n, _ in dim.of_facts]
        each = [t.select([t.alias(t.piece(dim.sql_on(f)), "v", quoted=False)], valued_t(model, reading(f, columns_in(dim.sql_on(f))), partial(b.rel_t, f.table), f.table, b.joined_t),
                         where=t.and_(*span) if (span := b.span_of_t(f, f.table, dates)) else None) for f in facts]
        dated = any(f.date for f in facts)
        each = list(dict.fromkeys(each))       # two facts on the same rows of one table (levels and states of the same snapshots): read once
        return t.subquery(t.union_all(each), "u"), t.col("v", "u", quoted=False), [], _span_words(model, q, [f for f in facts if f.date]) if dated else "the data", bool(q.period and dated)
    keyed = model.tables.get(dim.table) is not None or (model.entity is not None and model.entity.table == dim.table)
    fact = None if keyed else next((f for f in model.facts.values() if f.table == dim.table and f.changes is None), None)
    span = b.span_of_t(fact, fact.table, dates) if fact is not None and not (fact.ahead and (dim.state or dim.take)) else []
    rel, x = b.rel_t(model.source(dim.table) if dim.table in model.hierarchies else dim.table, dim.table), t.piece(_own(dim))     # a hierarchy's nodes, not their pairs
    if fact is None or not span:
        return rel, x, [], f"the data (the table {model.source(dim.table)})", False
    return rel, x, span, _span_words(model, q, [fact]), bool(q.period)


def _reads_outside(model: Model, q: Query) -> bool:
    """Whether a measure of the request reads rows outside the request's `period`: a shift, a window over dates,
    @ignore(period), a life window, a state (a row held from before the period), a funnel's later step, or a fact of
    another date."""
    r = Resolver(model, q.guards, q.period)
    for name in dict.fromkeys([*q.measures, *(m for m, _ in q.having)]):
        r.ref(name)
    todo: list[tuple[Resolver, Inst]] = [(r, i) for i in r.insts]
    while todo:
        at, i = todo.pop()
        x = model.measures[i.measure]
        if (i.outside_period or x.funnel is not None or (x.on is not None and x.on != "started")
                or (x.fact is not None and model.facts[str(x.fact)].of is not None)):
            return True
        if i.trim:
            todo.append((at, i.trim[1]))
        if i.per and not x.base:
            inner = at.inner(i)[1]
            todo += [(inner, j) for j in inner.insts]
    return False


def _forms(v: str) -> list[str]:
    """The value as the data may write it, lower case: as written, without spaces at the ends, its runs of spaces as one."""
    return list(dict.fromkeys((v.lower(), v.strip(" ").lower(), " ".join(v.split()).lower())))


def _whole(model: Model, dim: Dimension) -> bool:
    """Whether the probe looks for the dimension's values in every row of its table (a table with a key): where the data
    profile's list of its values (read over every row too) says the same."""
    return not dim.of_facts and (dim.table in model.tables or (model.entity is not None and model.entity.table == dim.table))


def _texts(a: Allowed) -> list[tuple[str, bool]]:
    """(value, of `not`) of a filter's text values."""
    return [(v, False) for v in a.one_of or () if isinstance(v, str)] + [(v, True) for v in a.none_of or () if isinstance(v, str)]


def listed(model: Model, q: Query, known: Mapping[str, tuple[str, ...]]) -> list[Note]:
    """FILTER_MATCHED_NOTHING for the filter values that are not among a dimension's values the data profile holds (every
    row of its table read when the profile was), with the spelling the list has when case or spaces differ: no probe
    looks for them in the statement."""
    looked: list[Looked] = []
    probed: list[Any] = []
    for leaf, (name, a, every) in enumerate(_leaves(q)):
        dim = model.dimensions.get(name)
        if dim is None or name not in known or not _probed(model, dim):
            continue
        whole = every and a.one_of is not None and all(isinstance(v, str) for v in a.one_of)
        values = set(known[name])
        for v, neg in dict.fromkeys(_texts(a)):
            looked.append(Looked(name, v, neg, leaf, whole, f"the data (the table {model.source(dim.table)}, by the data profile)"))
            probed += [int(v in values), next((x for x in known[name] if norm(x) == norm(v)), None)]
    return absent_notes(looked, probed) if looked else []


def probe_of(model: Model, q: Query, tables: dict[str, str], d: DuckDB, answer: exp.Expr, columns: tuple[str, ...], merge: bool,
             flags: tuple[str, ...], known: Mapping[str, tuple[str, ...]] | None = None, hoisted: Hoisted | None = None,
             asked: Query | None = None) -> tuple[Probe, exp.Expr] | None:
    """The answer (`answer`, its tree, copied, with its columns) with its filter values looked for in the data: the probe (its `sql` not written yet) and its statement, a tree; None when the
    request has no text value of a probed dimension. `known`: the values of dimensions the data profile holds: a value
    not among them is not looked for (`listed` notes it), nor any of a dimension whose probe reads every row of its
    table (the list says the same); a dimension of a fact's rows is still looked for in the rows of the period.
    `hoisted`: the answer's statement with its CTEs apart and its parts' orphan counts (orphans.py): the statement is
    then those CTEs, the probe's row reading each count from its part, and the rest of the answer. `asked`: the request whose keys, order and
    limit the answer has, where they are not `q`'s (a row per value of a parameter, per_value.py)."""
    asked = asked or q
    looked: list[Looked] = []
    lists = known or {}
    for leaf, (name, a, every) in enumerate(_leaves(q)):
        dim = model.dimensions.get(name)
        if dim is None or not _probed(model, dim) or (name in lists and _whole(model, dim)):
            continue
        texts = [(v, neg) for v, neg in _texts(a) if name not in lists or v in lists[name]]
        whole = every and a.one_of is not None and all(isinstance(v, str) for v in a.one_of)
        values = [Looked(name, v, neg, leaf, whole, "") for v, neg in dict.fromkeys(texts)]
        if len(looked) + len(values) > MAX_LOOKED:      # a BI tool's filter of thousands of values: those of the filters before it
            break
        looked += values
    counts = list(hoisted.counts) if hoisted is not None else []
    empties = list(hoisted.empties) if hoisted is not None else []
    warned = list(hoisted.warned) if hoisted is not None else []
    beside = warned_names([w.what for w in warned])
    b = _Builder(model, q, tables, d)
    small = hoisted.small if hoisted is not None else []
    likes = contexts(model, q, b) if mentions(model, q) else []       # the entities a like-for-like comparison leaves out (probe_like.py)
    limited = limit_tie(model, asked, flags)
    if not looked and not counts and not empties and not warned and not likes and not small and limited is None:
        return None
    outside = _reads_outside(model, q)
    subs: list[exp.Subquery] = []
    cols: dict[int, list[exp.Column]] = {}            # looked value -> its two columns in the probe's row
    found: dict[int, Looked] = {}
    for name in dict.fromkeys(v.dimension for v in looked):
        rel, x, conds, words, period_only = _rows(model, q, b, model.dimensions[name])
        # the values first (a GROUP BY of the column: few on the rows of a period), then the spellings of those: 0.03 s
        # on a month of REES46 events, where lower(trim(...)) on every row took 0.17 s
        distinct = t.select([t.alias(x, "v", quoted=False)], rel, where=t.and_(*conds) if conds else None, group_by=[x])
        x = t.col("v", "g", quoted=False)
        text = t.cast(x, "VARCHAR")
        low = t.func("lower", t.func("trim", text))
        aggs: list[exp.Alias] = []
        forms: list[str] = []
        exact = list(dict.fromkeys(v.value for v in looked if v.dimension == name))
        for k, v in enumerate(looked):
            if v.dimension != name:
                continue
            found[k] = Looked(v.dimension, v.value, v.negated, v.leaf, v.whole, words, period_only)
            forms += _forms(v.value)
            aggs += [t.alias(t.agg("count", t.case([(d.one_of_t(x, [_lit_t(v.value)]), t.lit(1))])), f"__probe_c{k}"),
                     t.alias(t.agg("max", t.case([(t.one_of(low, [_lit_t(form) for form in _forms(v.value)]), text)])), f"__probe_v{k}")]
            cols[k] = [t.col(f"__probe_{c}{k}", f"s{len(subs)}") for c in "cv"]
        near = t.and_(t.not_(t.is_null(x)), t.one_of(low, [_lit_t(form) for form in dict.fromkeys(forms)]))
        keep: exp.Expr | None = t.or_(d.one_of_t(x, [_lit_t(v) for v in exact]), t.paren(near))
        if d.name == "duckdb" and _computed(model.dimensions[name]):       # asked of the values it would be asked of every row, computed again for each comparison
            keep = None
        subs.append(t.subquery(t.select(aggs, t.subquery(distinct, "g"), where=keep), f"s{len(subs)}"))
    for j, c in enumerate(counts):         # a part's sums of its rows' orphan flags (a few rows: the part is computed once)
        subs.append(t.subquery(t.select([t.alias(t.agg("sum", t.column(c.column)), f"__probe_o{j}")], t.table(c.part)), f"o{j}"))
    for j, e in enumerate(empties):        # the rows a nested measure leaves out: without a value of its dimension (PER_EMPTY_LEFT_OUT)
        subs.append(t.subquery(t.select([t.alias(t.agg("count"), f"__probe_e{j}")], e.source, where=e.where), f"e{j}"))
    subs += [t.subquery(w.select, f"w{j}") for j, w in enumerate(warned)]       # the counts of the notes of warned.py
    for j, (_, i) in enumerate(likes):
        subs.append(sub_select(b, j, i))
    sums = [*(t.col(f"__probe_o{j}", f"o{j}") for j in range(len(counts))), *(t.col(f"__probe_e{j}", f"e{j}") for j in range(len(empties))),
            *(t.col(n, f"w{j}") for j, w in enumerate(warned) for n in names(j, w.what))]
    p = t.select([t.alias(t.lit(1), ONE, quoted=False), *(c for k in sorted(cols) for c in cols[k]), *sums, *like_columns(len(likes))], subs[0] if subs else None,
                 joins=[t.join(x, how="CROSS") for x in subs[1:]])
    order = _total_order(asked, merge) if flags else _order(asked, merge)
    sorts = group_sorts(q, merge) if flags and q.subtotals and q.sort_groups else []
    if model.joined:              # before the CTEs both statements read are printed
        without_unread_entity([answer, p, *([*hoisted.withs, *([hoisted.main] if hoisted.main is not None else [])] if hoisted is not None else [])])
    if d.write == "duckdb":
        t.print_ctes(hoisted.withs if hoisted is not None and hoisted.main is not None else t.ctes_of(answer))
    mine = hoisted.main if hoisted is not None and hoisted.main is not None else answer.copy()   # finish takes the answer's own tree over
    if limited is not None:       # rows past the limit, numbered and left out again below
        mine.set("limit", exp.Limit(expression=t.lit(limited.limit + BEYOND)))
    inner = t.select([t.star("a"), *sorts, t.alias(t.lit(1), ONE, quoted=False)], t.subquery(mine, "a"))
    ties = tied_rows(limited, order[:len(limited.sort) + int(merge)], merge) if limited is not None else []
    numbered = t.select([t.star("n0"), t.alias(t.window(t.func("row_number"), order=order), NUMBER, quoted=False), *ties], t.subquery(inner, "n0"))
    at_cut: list[exp.Expr] = []
    if limited is not None:
        def last(c: str) -> exp.Expr:
            return t.window(t.agg("max", t.case([(t.compare(t.col(NUMBER, "n", quoted=False), "=", t.lit(limited.limit)), t.col(c, "n", quoted=False))])))
        numbered = t.select([t.star("n1")], t.subquery(numbered, "n1"), where=t.compare(t.col(NUMBER, "n1", quoted=False), "<=", t.lit(limited.limit)))
        at_cut = [t.alias(last(c), n) for c, n in zip((RANK, TIED), names(len(warned), limited), strict=True)]
    shown = [*(t.alias(t.col(c, "n"), c) for c in columns), *(t.alias(t.col(f"__probe_{x}{k}", "p"), f"__probe_{x}{k}") for k in sorted(cols) for x in "cv"),
             *(t.alias(t.col(f"__probe_o{j}", "p"), f"__probe_o{j}") for j in range(len(counts))),
             *(t.alias(t.col(f"__probe_e{j}", "p"), f"__probe_e{j}") for j in range(len(empties))),
             *(t.alias(t.col(c, "p"), c) for c in beside), *at_cut, *(t.alias(t.col(c, "p"), c) for c in like_names(len(likes))), *(c for j, s in enumerate(small) for c in _small_t(j, s)), t.alias(t.col(ONE, "n", quoted=False), PROBE_ROW)]
    sql: exp.Expr = t.select(shown, t.subquery(p, "p"), order_by=[t.ordered(t.col(NUMBER, "n", quoted=False))],
                             joins=[t.join(t.subquery(numbered, "n"), t.compare(t.col(ONE, "p", quoted=False), "=", t.col(ONE, "n", quoted=False)), "LEFT")])
    matched, compared = tuple(found[k] for k in sorted(found)), tuple(lk for lk, _ in likes)
    if hoisted is not None and hoisted.main is not None:       # the answer's CTEs first: the probe's row reads its parts
        sql = t.with_(sql, *hoisted.withs, recursive=hoisted.recursive)
    return Probe("", matched, outside, tuple(counts), tuple(empties), (*(w.what for w in warned), *([limited] if limited is not None else [])), compared, tuple(small)), sql


def limit_tie(model: Model, q: Query, flags: tuple[str, ...]) -> LimitTied | None:
    """The `limit` of a request whose sort by a measure may leave rows equal; None without one, or with total rows (cut inside, one of the statements
    stacked: statement_warned.limit_tied asks for that one) or in an experiment."""
    rest = tuple(k for k in q.by if k not in dict(q.sort or ()))
    if flags or not q.limit or not q.sort or not rest or model.trial is not None or not any(c in q.measures for c, _ in q.sort):
        return None
    return LimitTied(q.limit, tuple(c for c, _ in q.sort), tuple(c for c, _ in q.sort if c in q.measures), rest)


def tied_rows(limited: LimitTied, order: list[exp.Ordered], merge: bool) -> list[exp.Expr]:
    """Per row of the answer: its rank by the columns of `sort` alone (`order`, after the merged row's flag; empty where they are, the rows a sort puts
    last), and how many rows are equal to it there."""
    same = [t.col(c) for c in [*([OTHER] if merge else []), *limited.sort]]
    valued = t.or_(*(t.not_(t.is_null(t.col(c))) for c in limited.values))
    return [t.alias(t.case([(valued, t.window(t.func("rank"), order=order))]), RANK, quoted=False), t.alias(t.window(t.agg("count"), partition=same), TIED, quoted=False)]


def _small_t(j: int, s: Small) -> list[exp.Expr]:
    """Over the answer's rows (`n`): the rows with an interval that `s` marks, and those with one; of the rows left without (`bare`), and those with a value."""
    def rows(*more: exp.Expr) -> exp.Expr:
        there = t.not_(t.is_null(t.col(s.measure if s.what == "bare" else f"{s.measure}{LOW}", "n")))
        return t.window(t.agg("sum", t.case([(t.and_(there, *more), t.lit(1))], t.lit(0))))
    return [t.alias(rows(t.compare(t.col(s.column, "n"), "=", t.lit(1))), f"__probe_f{j}"), t.alias(rows(), f"__probe_g{j}")]

