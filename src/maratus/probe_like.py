"""The entities a like-for-like comparison leaves out, counted inside the statement `run` sends (SAME_ENTITIES_LEFT_OUT; diagnostics that only add notes go into the same statement when they are cheap).

Each distinct `@same_entities` of the request (a fact, the shift to the other period, the date key that makes the cells)
is one sub-select of the probe's row: the (entity, cell) pairs the fact has rows of in the cell and not in the cell the
shift moves into it (and the other way round), and those in both. A pair is an entity in a period of the answer: without a
date key the whole `period`, so an entity; by month an entity in a month. The sets are the ones the measure reads
(builder/like.py), over the same days, so the counts say what was dropped.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from . import sqltree as t
from .model import SAME, LikeAll, Model, Unit
from .notes import Note

if TYPE_CHECKING:
    from .builder import _Builder
    from .request import Query
    from .resolve import Inst


@dataclass(frozen=True, slots=True)
class Liked:
    """A like-for-like context of the request: what its sub-select of the probe counts and how the note says it."""
    reference: str         # the measure as the request writes it, or of a derived measure the first base one
    noun: str              # the entity's table, in the note
    fact: str              # the fact whose rows (or state) say who is present
    n: int | None
    unit: Unit | None
    cell: Unit | None      # the date key's grain; None: the whole period
    every: bool = False    # @same_entities(all): one set for every period of the answer
    state: bool = False    # presence read from the entity's state fact (entity.present)


COLUMNS = 3                # per context: only in the period, only in the period moved into it, in both


def mentions(model: Model, q: Query) -> bool:
    """Whether the request, or a measure of the model it may read, says @same_entities: a cheap look before resolving."""
    return any(SAME in t for t in [*q.measures, *(m for m, _ in q.having), *(str(x.expr) for x in model.measures.values() if x.expr)])


def contexts(model: Model, q: Query, b: _Builder) -> list[tuple[Liked, Inst]]:
    """The distinct like-for-like contexts of the request's measures, each with an instance that has it."""
    from .resolve import Resolver

    r = Resolver(model, q.guards, q.period)
    for name in dict.fromkeys([*q.measures, *(m for m, _ in q.having)]):
        r.ref(name)
    seen: dict[tuple[Any, ...], tuple[Liked, Inst]] = {}
    todo = list(r.insts)
    while todo:
        i = todo.pop(0)
        if i.trim:
            todo.append(i.trim[1])
        if i.like is None or i.per is not None:
            continue
        x = model.measures[i.measure]
        cell = b.like_cell(i)
        key = (x.fact, i.like, cell, b.span(i))
        if key not in seen:
            every = isinstance(i.like, LikeAll)
            n, unit = (None, None) if isinstance(i.like, LikeAll) else (i.like.n, i.like.unit)
            fact = b.like_fact(i)
            liked = Liked(i.measure, model.entity.table if model.entity else "entities", fact.name,
                          n, unit, cell, every, b.like_state(i))
            seen[key] = (liked, i)
    return list(seen.values())


def sub_select(b: _Builder, j: int, i: Inst) -> exp.Subquery:
    """The sub-select of context j: its three counts, as a row of one."""
    known = b.d.date_t(b.as_of)
    if isinstance(i.like, LikeAll):
        counts = [t.alias(t.col(f"__{x}", "z", quoted=False), f"__probe_l{j}{x}") for x in "abc"]
        return t.subquery(t.select(counts, t.subquery(b.like_probe_t(i, known), "z")), f"l{j}")
    a, c = t.col("__k", "a", quoted=False), t.col("__k", "c", quoted=False)

    def count(name: str, *held: exp.Expr) -> exp.Alias:
        return t.alias(t.agg("count", t.case([(t.and_(*held), t.lit(1))])), f"__probe_l{j}{name}")
    both = t.join(t.subquery(b.like_set_t(i, True, known), "c"), t.compare(a, "=", c), "FULL")
    return t.subquery(t.select([count("a", t.not_(t.is_null(a)), t.is_null(c)), count("b", t.not_(t.is_null(c)), t.is_null(a)),
                                count("c", t.not_(t.is_null(a)), t.not_(t.is_null(c)))], t.subquery(b.like_set_t(i, False, known), "a"), joins=[both]), f"l{j}")


def like_names(n: int) -> list[str]:
    """The columns of n contexts in the probe's row."""
    return [f"__probe_l{j}{x}" for j in range(n) for x in "abc"]


def like_columns(n: int) -> list[exp.Column]:
    """... as the probe's row selects them from the sub-selects."""
    return [t.col(f"__probe_l{j}{x}", f"l{j}") for j in range(n) for x in "abc"]


def like_notes(liked: tuple[Liked, ...], counts: tuple[Any, ...]) -> list[Note]:
    """SAME_ENTITIES_LEFT_OUT per context: how many entities (in a cell) each side had that the other did not, or how many
    in every period of the answer are counted and how many are left out, from the probe's row (COLUMNS values per context)."""
    out = []
    for j, lk in enumerate(liked):
        first, second, third = (int(v or 0) for v in counts[COLUMNS * j:COLUMNS * j + COLUMNS])
        if lk.every:
            periods = ("the period" if lk.cell is None else f"the {lk.cell} of the answer" if third == 1
                       else f"all {third} {lk.cell}s of the answer")
            have = (f"a row of {lk.fact} in force on a day of {periods}" if lk.state
                    else f"rows of {lk.fact} in {periods}")
            out.append(Note("SAME_ENTITIES_LEFT_OUT", f"{lk.reference}@{SAME}(all): {first} {lk.noun} have {have} and are counted; left out of "
                                                       f"every row: {second} with rows in some periods only"))
            continue
        assert lk.n is not None and lk.unit is not None
        what = lk.noun if lk.cell is None else f"{lk.noun} in a {lk.cell}"
        away = f"{abs(lk.n)} {lk.unit}{'s' if abs(lk.n) != 1 else ''} {'back' if lk.n < 0 else 'ahead'}"
        if lk.state:
            out.append(Note("SAME_ENTITIES_LEFT_OUT", f"{lk.reference}@{SAME}({lk.n}, {lk.unit}): {third} {what} have a row of {lk.fact} in force "
                                                       f"on a day of both periods and are counted; left out of both sides: {first} with it in the "
                                                       f"period only, {second} with it only in the period {away}"))
        else:
            out.append(Note("SAME_ENTITIES_LEFT_OUT", f"{lk.reference}@{SAME}({lk.n}, {lk.unit}): {third} {what} have rows of {lk.fact} in both "
                                                       f"periods and are counted; left out of both sides: {first} with rows in the period only, {second} "
                                                       f"with rows only in the period {away}"))
    return out
