"""Rows whose key finds no row of the table a fact's rows are joined to (dbt's `relationships` test), counted inside the
statement the answer comes from (diagnostics that only add notes go into the statement when
cheap; docs/design/data-profile.md).

Where a fact's CTE joins a table by a key (builder/facts.py `orphan_flags`), each of its rows has a flag per join the
answer reads a dimension through (a dimension in `by`, in the request's filters, or in a
condition or value of a measure the request computes; `dims_through` are the dimensions read through a join): 1 when
its key is not empty and found no row. A join made for anything else (an entity's anchor, a date, a key only) has no
flag. Each part that reads those rows as they are sums the flags in the GROUP BY it makes anyway (one more aggregate,
no extra pass), over its own rows: the period, the request's filters, the measure's conditions. The statement `run`
sends (probe.py) reads each part's sums once more, from the part's CTE, a few rows: the CTEs of the answer are its CTEs
(`Hoisted`), and a database that computes a CTE read twice once (DuckDB, PostgreSQL, Oracle) does not scan the fact
again; one that plans each reference again (ClickHouse, Trino, SQL Server: the dialect's `counts_orphans`) has no flags
and no count, and the compiled answer has the note ORPHANS_NOT_COUNTED naming the joins whose orphans would be counted
elsewhere (recorded by `joined` where the fact's CTE is built, read by `not_counted_notes`).

Not counted: the parts of a funnel, of a sample's entity totals, of the total rows (`totals`, `subtotals`), the rows met
through a bridge, a shift's copy of the rows, an inner statement's rows; a table whose orphans the model accepts
(`orphans: accept`). Several parts read rows of one fact: the note gives the largest count among them (the rows of the
measure that reads the most of them)."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from . import sqltree as t
from .model import Fact, Hop, Model
from .model.over import inputs
from .noise_small import Small
from .notes import Note
from .warned import Counting

if TYPE_CHECKING:
    from .builder import _Builder
    from .resolve import Inst
    from .statement_types import Scan


@dataclass(frozen=True, slots=True)
class Counted:
    """A part's sum of one join's orphan flags: the column of the part's CTE, and what the note says of it."""
    part: str           # the CTE of the part
    column: str         # its column with the sum
    fact: str
    hop: Hop
    dims: tuple[str, ...]           # the dimensions read through the joined table
    shown: tuple[str, ...]          # ... those the answer is broken down by
    through: str = ""               # the table before it on the way, when not the fact's own (an order -> its campaign -> the agency)


@dataclass(frozen=True, slots=True)
class Emptied:
    """The rows a nested measure per a dimension leaves out for having no value of it (PER_EMPTY_LEFT_OUT): what a count of them reads among
    the rows the part reads, written to run in the statement `run` sends, and what the note says of it."""
    source: exp.Expr        # the FROM item of the count
    where: exp.Expr
    measure: str
    agg: str
    dims: tuple[str, ...]
    fact: str


@dataclass(slots=True)
class Hoisted:
    """The answer's statement in two pieces, filled by `_statement`: its CTEs (`withs`) and the rest (`main`, None when nothing is counted),
    so that the statement `run` sends can read a part's CTE beside the answer; and the parts' orphan counts."""
    withs: list[exp.CTE] = field(default_factory=list)
    recursive: bool = False
    main: exp.Select | None = None
    counts: list[Counted] = field(default_factory=list)
    empties: list[Emptied] = field(default_factory=list)
    unknown: list[tuple[str, Hop]] = field(default_factory=list)   # joins a rollup part reads but cannot count
    warned: list[Counting] = field(default_factory=list)   # what else is counted for a note (statement_warned.py)
    aside: bool = False      # what is counted here is counted elsewhere for the answer (a level of its total rows): not lifted
    small: list[Small] = field(default_factory=list)       # the measures over groups whose rows of few entities `main` marks (noise_small.py)


LIFTED = "tally"       # the mark of the WITH whose parts are counted


def counted_through(answer: exp.Expr, tally: Hoisted | None, change: Callable[[exp.Expr], object]) -> None:
    """`change` (written_once) on the answer, what the statement `run` sends counts beside it standing in the marked WITH meanwhile: a count reads a part's CTE by its name,
    and `change` may move that CTE under another one."""
    marked = [w for w in answer.find_all(exp.With) if w.meta.get(LIFTED)]
    if tally is None or not (tally.warned or tally.empties) or len(marked) != 1:
        change(answer)
        return
    held = [t.cte(f"__counted{n}", w.select) for n, w in enumerate(tally.warned)]
    left = [t.cte(f"__left{n}", t.select([t.lit(1)], e.source, where=e.where)) for n, e in enumerate(tally.empties)]          # no `*`: rows read whole are not shared (written_once)
    marked[0].set("expressions", [*marked[0].expressions, *held, *left])
    change(answer)
    tally.warned[:] = [replace(w, select=c.this) for w, c in zip(tally.warned, held, strict=True)]
    tally.empties[:] = [replace(e, source=c.this.args["from_"].this, where=c.this.args["where"].this) for e, c in zip(tally.empties, left, strict=True)]
    for c in (*held, *left):
        c.pop()


def lifted(answer: exp.Expr, tally: Hoisted) -> Hoisted | None:
    """An answer with total rows in two pieces, for the statement `run` sends: the CTEs of the statement its counts read, marked LIFTED inside it, and the
    answer without them, which reads them from around it (the statements of the total rows write their own, of the same names, inside theirs)."""
    main = answer.copy()
    marked = [w for w in main.find_all(exp.With) if w.meta.get(LIFTED)]
    if not (tally.warned or tally.empties) or len(marked) != 1 or not isinstance(main, exp.Select) or marked[0].parent is main:
        return None
    (own,) = marked
    assert own.parent is not None
    own.parent.set("with_", None)
    around = t.ctes_of(main)           # what the statements of the answer read alike, written before them (written_once.py)
    main.set("with_", None)
    return Hoisted(withs=[*around, *own.expressions], recursive=bool(own.args.get("recursive")), main=main, warned=tally.warned, empties=tally.empties)


def dims_through(model: Model, fact: Fact, hop: Hop) -> tuple[str, ...]:
    """The dimensions whose values a row of the fact reads through the join (on its table, or on a table further on that
    way), not those computed from measures, states or other dimensions."""
    return tuple(d for d, x in model.dimensions.items()
                 if not (x.measure or x.state or x.take or x.over or x.of_facts) and hop in (model.route(fact, x.table) or ()))


def read_through(model: Model, fact: Fact, hop: Hop, reads: Collection[str]) -> bool:
    """Whether the request reads (`reads`: the dimensions it reads on the fact) a dimension whose value the row reads
    through the join."""
    return not set(dims_through(model, fact, hop)).isdisjoint(reads)


def fact_joins(model: Model, fact: Fact, reads: Collection[str]) -> tuple[list[str], tuple[Hop, ...]]:
    """(the dimensions the fact's CTE reads: the given ones and those of dimensions over dimensions; the joins it makes
    on the way to them)."""
    dims = list(dict.fromkeys(d for d in reads if d in model.dimensions))
    read = [d for d in dict.fromkeys([*dims, *inputs(model.dimensions, dims)]) if not model.dimensions[d].over]
    from_measure = [d for d in read if model.dimensions[d].measure or model.dimensions[d].take]
    states = [d for d in read if model.dimensions[d].state]
    plain = list(dict.fromkeys([*(d for d in read if d not in from_measure and d not in states),
                                *(str(p) for d in [*from_measure, *states] if (p := model.dimensions[d].per))]))
    bridged = [d for d in plain if model.many(fact, model.dimensions[d])]
    hops: list[Hop] = []
    for d in plain:
        route = model.route(fact, model.dimensions[d].table) or ()
        hops.extend(h for h in (route[:model.bridge(fact, model.dimensions[d].table)] if d in bridged else route) if h not in hops)
    return read, tuple(hops)


def fact_orphan_hops(model: Model, fact: Fact, reads: Collection[str]) -> tuple[Hop, ...]:
    """The joins of a fact whose orphans the answer counts, from all the dimensions its instances read on it: the
    joins the fact's CTE would carry flags for if every part read the fact's rows (as `_Facts.fact_select` collects
    the joins it flags). A rollup part counts these joins when it can, and says when it cannot."""
    read, hops = fact_joins(model, fact, reads)
    return tuple(h for h in hops if model.orphans.get(h.to, "warn") != "accept" and not _made_of_it(model, fact, h) and read_through(model, fact, h, read))


def _made_of_it(model: Model, fact: Fact, h: Hop) -> bool:
    """Whether the joined table is the groups of the fact's own rows by the key it is joined by: each row that has the key is in the group of
    it, so none is an orphan. Not where the groups are of some of the rows (`where`), or of those known by another of their dates."""
    g = model.grouped(h.to)
    if g is None or g.where is not None or g.read != (h.column,) or h.frm != fact.table or g.per != (h.key,):
        return False
    src = model.facts[g.of]
    return (src.table, src.date, src.watermark) == (fact.table, fact.date, fact.watermark)


_FILTERED: ContextVar[list[tuple[str, Hop, str]] | None] = ContextVar("orphan_filters", default=None)


@contextmanager
def filtered_joins() -> Iterator[list[tuple[str, Hop, str]]]:
    """(fact, join, dimension) of the request's filters that keep no row whose key finds no row of the joined table, for the statements compiled inside the block."""
    joins: list[tuple[str, Hop, str]] = []
    token = _FILTERED.set(joins)
    try:
        yield joins
    finally:
        _FILTERED.reset(token)


def filters_read(b: _Builder, insts: Sequence[Inst]) -> None:
    """Records the joins the request's filters read a column through where a row without a value does not pass (`channel: paid`; not `not: [paid]`, which keeps it):
    the rows whose key finds no row are left out before any part could count them, whatever the dimension's SQL makes of empty columns (SEMANTICS section 2)."""
    if (found := _FILTERED.get()) is None:
        return
    for i in insts:
        if b.nest(i) or b.missing(i)[1]:
            continue
        f = b.fact(i)
        for d, a in b.filters(i):
            x = b.m.dimensions.get(d)
            if x is None or x.table == f.table or not a.needs_value():
                continue
            found.extend((f.name, h, d) for h in fact_orphan_hops(b.m, f, [d]))


_JOINED: ContextVar[list[tuple[str, Hop]] | None] = ContextVar("orphan_joins", default=None)


@contextmanager
def counted_joins() -> Iterator[list[tuple[str, Hop]]]:
    """The joins (fact, hop) whose orphans the statements compiled inside the block count, or would on a database that
    counts them (`compiler.compile_query` wraps its call in this, as `recorded.recording` for the tables read)."""
    outer: list[tuple[str, Hop]] | None = _JOINED.get()
    joins: list[tuple[str, Hop]] = []
    token = _JOINED.set(joins)
    try:
        yield joins
    finally:
        _JOINED.reset(token)
        if outer is not None:
            outer.extend(joins)


def joined(fact: str, hops: Sequence[Hop]) -> None:
    """The joins of a fact's CTE whose orphans the answer counts (nothing when no recording is open)."""
    if (joins := _JOINED.get()) is not None:
        joins.extend((fact, h) for h in hops)


_ROLLUP_MISSING: ContextVar[list[tuple[str, Hop]] | None] = ContextVar("rollup_orphan_joins", default=None)


@contextmanager
def rollup_missing_joins() -> Iterator[list[tuple[str, Hop]]]:
    """The joins (fact, hop) that a rollup part reads but cannot count its orphan rows (nothing when no recording is open)."""
    outer: list[tuple[str, Hop]] | None = _ROLLUP_MISSING.get()
    missing: list[tuple[str, Hop]] = []
    token = _ROLLUP_MISSING.set(missing)
    try:
        yield missing
    finally:
        _ROLLUP_MISSING.reset(token)
        if outer is not None:
            outer.extend(missing)


def rolled_not_counted(fact: str, hop: Hop) -> None:
    """Records that a rollup part answers `fact` reading `hop` without a way to count its orphan rows (nothing when no recording is open)."""
    if (missing := _ROLLUP_MISSING.get()) is not None and (fact, hop) not in missing:
        missing.append((fact, hop))


def uncounted(model: Model, joins: Sequence[tuple[str, Hop]], counted: Collection[tuple[str, Hop]]) -> tuple[tuple[str, Hop], ...]:
    """The joins of an answer whose orphans its statement does not count: the profile's count over all history is told
    instead (data_notes.py)."""
    own = {(counted_as(model, model.facts[f], h), h) for f, h in counted}
    left = dict.fromkeys((counted_as(model, model.facts[fact], h), h) for fact, h in joins)
    return tuple((fact, h) for fact, h in left if (fact, h) not in own and told_of(model, model.facts[fact], h))


def left_by_filters(model: Model, found: Sequence[tuple[str, Hop, str]]) -> tuple[tuple[str, Hop, tuple[str, ...]], ...]:
    """The joins of `filtered_joins` as the data profile counts them, each with the filters' dimensions."""
    out: dict[tuple[str, Hop], dict[str, None]] = {}
    for fact, h, d in found:
        if told_of(model, f := model.facts[fact], h):
            out.setdefault((counted_as(model, f, h), h), {})[d] = None
    return tuple((fact, h, tuple(ds)) for (fact, h), ds in out.items())


def counted_as(model: Model, fact: Fact, h: Hop) -> str:
    """The fact under whose name the data profile counts the orphans of a join: a fact read by another of its dates has the
    fact's own rows and joins; one read by another relationship (`via`) has a way of its own to some tables."""
    if fact.of is None or (fact.via is not None and model.route(fact, h.to) != model.route(model.facts[fact.of], h.to)):
        return fact.name
    return fact.of


def told_of(model: Model, fact: Fact, h: Hop) -> bool:
    """Whether the rows a join finds no row for are told of: not where the model accepts them, nor of a derived table, nor
    of a bridge (no row in it: no value, as meant); of a hierarchy, where a row's key is a node, they are."""
    if model.orphans.get(h.to, "warn") == "accept" or model.derived(h.to) is not None or model.derived(h.frm) is not None:
        return False
    return h.to not in model.bridges or (h.to in model.hierarchies and (gate := model.gate(fact, h.to)) is not None and gate.to == h.to)


def _path(model: Model, fact: Fact, hop: Hop) -> str:
    """The way a fact's rows reach the joined table: "orders -> campaigns -> agencies"."""
    route = model.route(fact, hop.to)
    if not route or hop not in route:
        return f"{fact.name} -> {hop.to}"
    return " -> ".join([fact.name, *(h.to for h in route[:route.index(hop) + 1])])


def not_counted_notes(model: Model, joins: Sequence[tuple[str, Hop]], dialect: str, counts: bool,
                      rolled: Sequence[tuple[str, Hop]] = ()) -> list[Note]:
    """ORPHANS_NOT_COUNTED: on a database that does not count orphans (`not counts`), one note naming each join whose
    orphans would be counted on a database that does; and, on any database, one note naming each join a rollup answers
    whose orphans the rollup cannot count (the count is not known)."""
    def paths_of(pairs: Sequence[tuple[str, Hop]]) -> list[str]:
        return list(dict.fromkeys(_path(model, model.facts[fact], h) for fact, h in pairs if model.orphans.get(h.to, "warn") != "accept"))

    out: list[Note] = []
    paths = [] if counts else paths_of(joins)
    if paths:
        one = len(paths) == 1
        out.append(Note("ORPHANS_NOT_COUNTED", f"{', '.join(paths)}: nobody counted whether there are rows whose key finds no row of the joined "
                        f"{'table' if one else 'tables'} (this database, {dialect}, does not count them inside the statement); if there are, they "
                        f"fall into the empty group of what is read through {'it' if one else 'them'}"))
    rolled_paths = [p for p in paths_of(rolled) if p not in paths]
    if rolled_paths:
        one = len(rolled_paths) == 1
        out.append(Note("ORPHANS_NOT_COUNTED", f"{', '.join(rolled_paths)}: nobody counted whether there are rows whose key finds no row of the joined "
                        f"{'table' if one else 'tables'} (a rollup answers it): the rollup cannot tell their number"))
    return out


def orphan_notes(counts: Sequence[Counted], values: Sequence[Any]) -> list[Note]:
    """ORPHAN_ROWS per fact and joined table whose rows have keys that find no row (`values`: each count's sum)."""
    most: dict[tuple[str, Hop], tuple[int, Counted]] = {}
    for c, v in zip(counts, values):
        n = int(v or 0)
        key = (c.fact, c.hop)
        if n and n > most.get(key, (0, c))[0]:
            most[key] = (n, c)
    out = []
    for (fact, h), (n, c) in most.items():
        one = n == 1
        where = (f"so {'it is' if one else 'they are'} in the empty group of {', '.join(c.shown)}" if c.shown else
                 f"a breakdown by {', '.join(c.dims[:4])}{', ...' if len(c.dims) > 4 else ''} shows {'it' if one else 'them'} in its empty group"
                 if c.dims else f"what is read through {h.to} is empty for {'it' if one else 'them'}")
        out.append(Note("ORPHAN_ROWS", f"{fact}: {n:,} {'row' if one else 'rows'} the answer reads {'has' if one else 'have'} a {h.column} "
                        f"that finds no row of {h.to}" + (f" (through {c.through})" if c.through else "")
                        + f": every value read through {h.to} is empty for {'it' if one else 'them'}, {where}"))
    return out


def empties_of(hoisted: Hoisted, b: _Builder, i: Inst, plain: bool, table: str, s: Scan) -> None:
    """Registers the count of rows the scan's part leaves out for having no value of the dimension its nested measure `i` is per: the rows
    of the fact's CTE that meet the part's conditions but the one that drops them. Not under a trim, a
    funnel, a merge of small groups or a sample (`plain` says so), nor where the dialect plans a CTE again at each read (`counts_orphans`)."""
    if not plain or s.per is None or i.per is None or not b.d.counts_orphans or i.per[2] not in b.m.dimensions:
        return
    empty = t.is_null(s.per)
    given = t.not_(empty)       # the condition as conds_t() writes it
    keep = [c for c in s.conds if c != given]
    if len(keep) == len(s.conds):
        return
    hoisted.empties.append(Emptied(s.source, t.and_(*keep, empty), i.per[0], i.per[1], (i.per[2],), table))


def empty_notes(empties: Sequence[Emptied], values: Sequence[Any]) -> list[Note]:
    """PER_EMPTY_LEFT_OUT per nested measure whose scan leaves out rows without a value of its dimension (`values`: each count; the
    largest of a measure's parts is told)."""
    most: dict[str, tuple[int, Emptied]] = {}
    for e, v in zip(empties, values):
        n = int(v or 0)
        if n and n > most.get(e.measure, (0, e))[0]:
            most[e.measure] = (n, e)
    return [Note("PER_EMPTY_LEFT_OUT", f"{e.measure}: the {e.agg} is over the groups of {', '.join(e.dims)} that have a value of it, and {n:,} "
                 f"{'row' if n == 1 else 'rows'} of {e.fact} the answer reads {'has' if n == 1 else 'have'} none: {'it is' if n == 1 else 'they are'} in no group "
                 f"(a breakdown by {e.dims[0]} shows {'it' if n == 1 else 'them'} as a row of its own, {e.measure} does not count {'it' if n == 1 else 'them'})")
            for n, e in most.values()]
