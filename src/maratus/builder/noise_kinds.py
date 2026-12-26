"""How an instance's interval comes from its entities' totals, or why it has none, and what a reading of them holds:
the kinds, the components and the small trees noise.py's statements are made of."""
from __future__ import annotations

import statistics
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Literal, assert_never

from sqlglot import exp

from .. import sqltree as t
from ..formula import parse_reference
from ..model import ENTITY, Model
from ..model.durations import COVERED, COVERING, per_entity
from ..model.facts import Survey
from ..model.survey import survey_of
from ..resolve import Inst
from ..sqltree import Piece
from .samples import _is_entity

NoiseKind = Literal["total", "mean", "exact", "none"]
# total: a sum over entities of their own totals (a sum, a count of rows, a distinct count of the entity); mean: an
# average, the ratio of two such totals (the values' sum over their count); exact: a fact without an entity, no draw;
# none: no interval from the entities' totals (a quantile, a window, a state, a nested measure ...)
MOMENTS = "nz"          # the CTE of the cross moments per keys of the answer
UNITS = "nu"            # the CTE of each unit's components per keys (an influence statement, difference_noise.py)


def level_z(level: float) -> float:
    """The standard normal's quantile that bounds a two-sided interval of this level (1.959964 at 0.95)."""
    return statistics.NormalDist().inv_cdf(0.5 + level / 2)


def noise_kind(model: Model, i: Inst) -> NoiseKind:
    """How an instance's interval comes from its entities' totals (see NoiseKind)."""
    x = model.measures[i.measure]
    if (survey := survey_of(model, i.measure)) is not None and (survey.replicates or not model.facts[str(x.fact)].entity):      # not its rows' (survey.py)
        return "none"
    if i.anchor is not None or (i.trim is not None and model.modifiers[i.trim[0]].per is not None):     # a trim per a dimension: thresholds.py
        return "none"
    if i.per:              # nested per entity: each entity's value is its own draw (a sum of them, their number, their average)
        _, agg, over = i.per
        kinds: dict[str, NoiseKind] = {"sum": "total", "count": "total", "avg": "mean"}
        if over != ENTITY and ENTITY in over.split(", "):      # per the entity and other keys: each group within one entity (statement_groups.py)
            return "none"
        if over != ENTITY:     # per another dimension: a sum or an average of the groups' totals, each entity's share of them its draw
            return "total" if agg in GROUPED and i.window is None and not i.framed and not i.rolling and grouped_total(model, i) else "none"
        return kinds.get(agg, "none") if i.window is None else "none"
    if x.nested:
        return "none"
    fact = model.facts[str(x.fact)]
    if not fact.entity:
        return "none" if fact.survey else "exact"          # the rows of a sample are no exact number of the people they were drawn from
    # a window over dates: the entity's total over the row's window (its outliers left out; of a state, the days it holds
    # there); a funnel's step: its keys (one, or its sessions) that reached it
    if x.agg in ("sum", "count") or (x.agg == "count_distinct" and (_is_entity(fact, x.expr) or x.one_entity_per_value)):
        return "total"
    if x.agg == COVERED:        # the entity's own time covered: a union per another key covers time of several entities at once
        return "total" if per_entity(model, x) else "none"
    return "mean" if x.agg == "avg" else "none"


def other_values(model: Model, i: Inst) -> bool:
    """A distinct count of other values than the entity (the campaigns used), of a fact of the entity read from its rows or over a window
    of dates: its units are those alone with a value (distinct.py)."""
    x = model.measures[i.measure]
    if i.per or i.raw or i.square or i.moment is not None or i.anchor is not None or x.nested or x.funnel or x.agg != "count_distinct":
        return False
    if x.on not in (None, "started", "ended") or (i.trim is not None and model.modifiers[i.trim[0]].kind == "cap"):
        return False
    return noise_kind(model, replace(i, trim=None)) == "none"


GROUPED = ("sum", "avg")        # the aggregates of a nested measure per another dimension with an interval by the delta method


def grouped_total(model: Model, i: Inst) -> bool:
    """Whether the groups' values of a nested measure per another dimension are totals of the entities' own rows: its
    `of` a sum, a count or a distinct count of the entity (or of its own values) of a fact of the entity, with filters
    only (an inner statement's `of`; the base measure itself over the rows of its fact)."""
    x = model.measures[i.measure]
    if not x.nested:           # over the rows of a base measure: that measure's own kind
        return noise_kind(model, replace(i, per=None)) == "total"
    ref = parse_reference(str(x.of), frozenset(model.measures))
    if ref is None or not (y := model.measures[ref.name]).base or y.funnel or any(m not in model.modifiers or model.modifiers[m].kind != "filter" for m in ref.mods):
        return False
    return noise_kind(model, Inst(ref.name)) == "total"


def weighted_words(survey: Survey) -> str:
    """Why a sum weighted by a design with replicate weights has no interval where they are not read."""
    return f"weighted by {survey.weight} of a sample design: its noise is in the replicate weights, not in the rows' own totals, and they are not read here"


def why_none(model: Model, i: Inst) -> str:
    """Why an instance has no interval from its entities' totals, in words (one counted from an inner statement's values:
    statement_groups.py says why)."""
    x = model.measures[i.measure]
    if (survey := survey_of(model, i.measure)) is not None:
        return weighted_words(survey) if survey.replicates else f"weighted by {survey.weight} of a sample: neither replicate weights nor an entity to say its noise"
    if x.base and (own := model.facts[str(x.fact)]).survey and not own.entity:
        return (f"it reads no weight of {own.name}, a sample (`survey`), and {own.name} has no entity to say its noise: a sum weighted by "
                f"{own.survey[0].weight} has an interval")
    boot = f"; {BOOT}"
    if is_extreme(model, i):
        return EXTREME.format(agg=_agg_of(model, i))
    if i.trim is not None and (per := model.modifiers[i.trim[0]].per) is not None:
        by_rows = i.window is None and not x.funnel and x.on in (None, "started", "ended")      # what the bootstrap ranks again (reranked.py)
        return f"trimmed by {i.trim[0]}, which ranks the values of {per}, not the entities: the noise of its threshold is not counted{boot if by_rows else ''}"
    if i.per or x.nested:
        return f"a nested measure: the {i.per[1] if i.per else x.agg} of the entities' values{boot}"
    if x.agg in COVERING:
        return f"the {x.agg} of the rows of each {x.merge_overlaps}"
    if x.on not in (None, "started", "ended"):
        return "a state read on a day or on days, by a quantile or a distinct count of other values"
    if i.window is not None:
        return "a window over dates of a quantile or a standard deviation"
    if x.funnel:
        return "a funnel's time by a quantile"
    if x.agg == "count_distinct":
        return "a distinct count of other values than the entity"
    return f"a quantile or a standard deviation{boot}"


def over_groups(i: Inst) -> bool:
    """A nested measure whose interval is a sum's of its entities' pulls: a sum or an average of the groups' values (a count of the
    groups holds its level however few there are, step 19)."""
    return i.per is not None and i.per[1] in ("sum", "avg") and not i.raw


EXTREMES = ("min", "max")
EXTREME = ("the {agg} of the values is the outermost one found, and no replicate has one beyond it: the bootstrap's interval stated at 95 % held "
           "the expected {agg} in 30 to 63 % of draws")


def _agg_of(model: Model, i: Inst) -> str:
    return i.per[1] if i.per else str(model.measures[i.measure].agg)


def is_extreme(model: Model, i: Inst) -> bool:
    """A minimum or a maximum of the rows, or of the entities' values: no interval by either method, in any shape (with a
    trim, over a window, shifted ...; docs/design/noise.md, step 23). Of the groups per another dimension: statement_groups.py."""
    return _agg_of(model, i) in EXTREMES


BOOT = "the bootstrap gives one: `intervals: {bootstrap: 200}`"
MERGED = "groups are merged into the row is_other (min_group, `others`)"
NOTHING_READ = "it reads no measure"
READ_BEFORE = "its formula holds a calculation whose sums over the rows are computed a step before (payback, shrunk, a score, a forecast, survival)"


def read_before(e: exp.Expr, names: Collection[str], keys: int) -> bool:
    """Whether the measure's formula reads a column that is neither an instance nor a key of the answer: the sums a
    calculation (payback, shrunk, a score, a forecast, survival) computes over the rows a step before."""
    own = {*names, *(f"k{j}" for j in range(keys))}
    return any(c.name not in own for c in e.find_all(exp.Column) if not c.table and c.find_ancestor(exp.Select) is None)   # not a subquery's own


def unread(i: Inst) -> str:
    """Why an instance whose values are the entities' own is not read per entity here."""
    if i.per:
        return "a nested measure under `sample`: its entities' values are the sample's"
    return "it is counted apart from the rows of its fact"


def components(kind: NoiseKind, alias: str) -> list[str]:
    """The component columns of an instance read as `kind`: one for a total, two (the values' sum, their count) for an average."""
    match kind:
        case "total":
            return [f"c_{alias}"]
        case "mean":
            return [f"c_{alias}_s", f"c_{alias}_n"]
        case "exact" | "none":
            return []
        case _ as never:
            assert_never(never)


@dataclass(frozen=True, slots=True)
class Reading:
    """A part's reading per (keys, entity): its CTE, the component columns it gives, and the positions of the answer's
    keys it keeps (all of them, or fewer: @total, @by, @ignore of a key). `rows`: where the CTE also holds the pull of
    entities without rows in the cell on a trim's threshold (thresholds.py), the CTE of the entities with rows."""
    cte: str
    columns: tuple[str, ...]
    keys: tuple[int, ...] = ()
    rows: str = ""
    marks: tuple[str, ...] = ()        # the columns (mark_of) that are 1 for a unit with a value in an instance's groups, where they are counted


@dataclass(frozen=True, slots=True)
class Moment:
    """A CTE of cross moments: its name, the keys of the answer it is joined to the rows by (nk0, ...), itself."""
    name: str
    keys: tuple[int, ...]
    cte: exp.CTE


@dataclass(frozen=True, slots=True)
class Told:
    """What an influence statement found for its measure: an interval ("ranged"), none needed ("exact": no entity), or
    none (`why`)."""
    kind: Literal["ranged", "exact", "none"]
    why: str | None = None
    thin: bool = False       # by the bootstrap: without a value in a row where too few entities lie beyond a quantile it reads (beyond.py)


@dataclass(frozen=True, slots=True)
class Intervals:
    """The requested measures' interval columns (low, high after each), the CTEs of the moments they read, and the
    measures by what their interval is: with one, exact (their value twice), without one (and why)."""
    columns: list[exp.Alias]
    moments: list[Moment]
    ranged: list[str]
    exact: list[str]
    without: list[tuple[str, str]]
    few: tuple[exp.Expr, ...] = ()        # a sampled answer's: per measure judged (noise_few.py), the condition of enough units in its cell
    judged: tuple[str, ...] = ()     # ... those measures
    logged: tuple[str, ...] = ()     # `scale: log`: the measures whose interval is taken on the logarithm (noise_log.py)
    small: tuple[tuple[str, exp.Expr], ...] = ()     # the measures over groups, each with its mark of a row of few entities (noise_small.py)
    alone: tuple[tuple[str, exp.Expr], ...] = ()     # ... the counts of values or groups, each with its mark of a row where few stand on one unit alone
    bare: tuple[tuple[str, exp.Expr], ...] = ()      # ... and with its mark of a row where none does and the interval is empty
    tied: tuple[tuple[str, exp.Expr], ...] = ()      # those cut at a threshold, each with its mark of a row where that is between tied scores (noise_tied.py)
    beside: tuple[exp.Join, ...] = ()                # ... and what their marks read, joined to the answer's rows


def _valued(e: exp.Expr) -> list[str]:
    """The columns a value reads, not those only a condition reads (a guard's `buyers >= 20`, a CASE's WHEN)."""
    match e:
        case exp.Column() if not e.table:
            return [e.name]
        case exp.If():
            return _valued(e.args["true"])
        case _:
            return [c for child in e.iter_expressions() for c in _valued(child)]


def _pair(a: str, b: str) -> str:
    return f"nz_m_{min(a, b)}_{max(a, b)}"


Keys = tuple[int, ...]       # positions of the answer's keys a part keeps


class _Names:
    """The names of the moments' CTEs, one per pair of key sets, as the measures ask for them: `nz` for the answer's own
    keys, `nz1`, `nz2` ... for the others."""
    def __init__(self, every: Keys) -> None:
        self.every, self.names = every, dict[tuple[Keys, Keys], str]()

    def of(self, a: Keys, b: Keys) -> str:
        pair = (min(a, b), max(a, b))
        if pair not in self.names:
            self.names[pair] = MOMENTS if pair == (self.every, self.every) else f"{MOMENTS}{sum(1 for n in self.names.values() if n != MOMENTS) + 1}"
        return self.names[pair]


def key_sets(readings: dict[Reading, None]) -> dict[Keys, list[Reading]]:
    """The readings by the keys they keep, in their order."""
    out: dict[Keys, list[Reading]] = {}
    for r in readings:
        out.setdefault(r.keys, []).append(r)
    return out


def _sum(*xs: exp.Expr) -> exp.Expr:
    out = xs[0]
    for x in xs[1:]:
        out = t.plus(out, x)
    return out


def _product(*xs: exp.Expr) -> exp.Expr:
    out = xs[0]
    for x in xs[1:]:
        out = t.times(out, x)
    return out


def _one(x: Piece) -> bool:
    return x in ("1", t.lit(1))


HAS = "c___has"          # ... with `marked`: a unit of whose rows a value goes into the group's (noise_small.py)
THERE = "c___there"      # an inner statement's units that make its rows: a group none of whose units is drawn is absent


def mark_of(alias: str) -> str:
    """The column of an instance's mark in its reading: 1 for a unit of whose rows a value goes into the instance's groups."""
    return f"h_{alias}"


def pulls_of(c: str) -> str:
    """The column of a component's pull on a `drop_largest` trim's threshold, beside the component that holds it (builder's `let_in`)."""
    return f"o_{c}"


def pulls_t(r: Reading, apart: Collection[str]) -> list[Piece]:
    """The pulls of the components `apart` as a reading gives them, 0 where they are not its own."""
    return [t.col(pulls_of(c)) if c in r.columns else t.alias(t.cast(t.lit(0), "DOUBLE"), pulls_of(c)) for c in apart]


def _stack_t(keys: list[str], readings: list[Reading], there: bool = False, marks: bool = False, apart: Collection[str] = ()) -> exp.Expr:
    """The readings of one key set stacked, each with every reading's component columns (empty where not its own); with `there`,
    THERE too, 1 for a unit with rows in the cell, 0 for one that only pulls on its trim's threshold; with `marks`, the readings' marks, 0 where not its own;
    `apart`: the components whose pulls stand beside them too."""
    marked = [c for r in readings for c in r.marks] if marks else []
    every = [c for r in readings for c in r.columns]
    parts = []
    for r in readings:
        columns: list[Piece] = [t.col(k, quoted=False) for k in keys]
        columns.append(t.col("__entity", quoted=False))
        columns += [t.col(c) if c in r.columns else t.alias(t.cast(t.lit(None), "DOUBLE"), c) for c in every]
        columns += [t.col(c) if c in r.marks else t.alias(t.lit(0), c) for c in marked]
        columns += pulls_t(r, apart)
        if there:
            columns.append(t.alias(t.lit(0) if r.rows else t.lit(1), THERE))
        parts.append(t.select(columns, t.table(r.cte)))
        if there and r.rows:
            columns = [*(t.col(k, quoted=False) for k in keys), t.col("__entity", quoted=False), *(t.alias(t.cast(t.lit(None), "DOUBLE"), c) for c in every),
                       *(t.alias(t.lit(0), c) for c in marked)]
            parts.append(t.select([*columns, t.alias(t.lit(1), THERE)], t.table(r.rows), where=t.not_(t.is_null(t.col("__entity", quoted=False)))))
    return t.union_all(parts)


def _entities_t(readings: list[Reading]) -> exp.Expr:
    """Each entity's components per keys of one set, summed over its readings (rows without an entity left out)."""
    keys = [f"k{j}" for j in readings[0].keys]
    every = [c for r in readings for c in r.columns]
    columns: list[Piece] = [t.alias(t.col(k, "s", quoted=False), k, quoted=False) for k in keys]
    columns.append(t.alias(t.col("__entity", "s", quoted=False), "__entity", quoted=False))
    columns += [t.alias(t.func("coalesce", t.agg("sum", t.col(c, "s")), t.lit(0)), c) for c in every]
    from_ = t.subquery(_stack_t(keys, readings), "s")
    where = t.not_(t.is_null(t.col("__entity", "s", quoted=False)))
    group_by: list[Piece] = [t.col(k, "s", quoted=False) for k in keys]
    group_by.append(t.col("__entity", "s", quoted=False))
    return t.select(columns, from_, where=where, group_by=group_by)
