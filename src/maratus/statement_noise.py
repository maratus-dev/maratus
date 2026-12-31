"""The intervals of a statement's measures (`intervals`; docs/design/noise.md): by the delta method or the Poisson
bootstrap, as columns of the answer, or, for a difference's intervals, the influence statement in place of the answer."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.beyond import BEYOND
from .builder.noise import noise_note
from .builder.noise_kinds import Reading, Told, over_groups
from .builder.refitted import RowsAgain
from .builder.samples import threshold
from .calcs_shrunk import Shrunk
from .credible import Pair, credible_t, inside
from .model import Model
from .noise_range import clipped_low, log_note, lower_bound, range_note
from .noise_small import GIVEN, TIED, Small, alone_words, small_words
from .request import HIGH, LOW, Query
from .resolve import Inst
from .statement_cuts import by_count, trims_inside, values_given
from .statement_groups import replicated_notes
from .statement_survey import survey_intervals
from .survival import Chains


@dataclass(frozen=True, slots=True)
class Noisy:
    """The interval columns of the answer, the joins of the moments' (the replicates') last CTEs to its rows, the CTEs
    they read, and in an influence statement its SELECT in place of the answer's."""
    columns: list[exp.Alias]
    joins: list[exp.Join]
    ctes: list[exp.CTE]
    select: exp.Expr | None = None
    few: exp.Expr | None = None      # a sampled answer's is_few_sampled, judged by the delta method's units (noise_few.py)
    small: list[tuple[Small, exp.Expr]] = field(default_factory=list)    # the measures over groups, their rows of few entities marked (noise_small.py)
    beside: tuple[exp.Join, ...] = ()       # what those marks read beside the answer's own joins


def noise_columns(b: _Builder, model: Model, q: Query, exprs: dict[str, exp.Expr], insts: dict[Inst, str], read: dict[Inst, Reading],
                  rowed: dict[Inst, str], merge: bool, final: str, as_sql: Callable[[str, exp.Expr], exp.Expr], told: list[Told] | None,
                  shrunks: list[Shrunk] | None = None, hidden: Sequence[exp.Expr] | None = None,
                  chains: Chains | None = None, again: RowsAgain | None = None, probed: bool = False) -> Noisy:
    """The intervals of the requested measures, with the note NOISE; with `q.influence`, the influence statement of the
    first measure, what was found going to `told` (with `bootstrap`, the replicates statement of every measure, what
    each has going to `told`). A measure that is a shrunk(x, n) of `shrunks` (not
    merged nor sampled) has the credible interval of its posterior instead, by either method (credible.py). `hidden`: the
    columns computed a step before: a payback's (`__pb`) computed again per replicate by the bootstrap; the
    others' (shrunk's prior, a score's, a forecast's) are not: shrunk's interval is its posterior's.
    `chains`: the survival curves, computed again per replicate by the bootstrap; `again`: what it needs to compute a forecast
    or a projection again (builder/refitted.py); `probed`: the statement `run` sends can count the rows of few entities."""
    steps_before: dict[str, exp.Expr] = {h.alias: h.this for h in hidden or [] if h.alias.startswith("__pb")}
    assert q.intervals is not None
    if q.influence and q.bootstrap is not None:    # a replicates statement (difference_boot.py): each measure's values per replicate
        boot = b.bootstrap_intervals_t(exprs, insts, read, rowed, merge, final, as_sql, q.bootstrap, q.intervals, values=True, hidden=steps_before,
                                       chains=chains, again=again)
        why = {m: _why(again, m, w) for m, w in boot.without}
        if told is not None:
            told += [Told("ranged", thin=m in boot.thin) if m in boot.ranged else Told("exact") if m in boot.exact else Told("none", why[m]) for m in q.measures]
        return Noisy([], [], boot.ctes if boot.select else [], boot.select)
    if q.influence:
        ctes, select, found = b.noise_influence_t(exprs, insts, read, merge, final)
        if told is not None:
            told.append(found)
        return Noisy([], [], ctes, select)
    if q.bootstrap is not None:   # the Poisson bootstrap: the replicates' order statistics
        boot = b.bootstrap_intervals_t(exprs, insts, read, rowed, merge, final, as_sql, q.bootstrap, q.intervals, hidden=steps_before, chains=chains, again=again)
        columns, ctes, without = list(boot.columns), list(boot.ctes), [(m, _why(again, m, w)) for m, w in boot.without]
        rates = _credible(b, q, exprs, shrunks or [], merge, final, columns, ctes, without)      # a posterior's by either method
        weighted = survey_intervals(b, q, exprs, insts, merge, final, as_sql, columns, ctes, without)
        b.notes.extend(weighted.notes([*boot.ranged, *boot.exact], exprs, insts, b))
        if len(weighted.measures) == len(q.measures):
            return Noisy(columns, weighted.joins, ctes)
        b.notes.append(noise_note(model, q.intervals, boot.ranged, boot.exact, without, q.sample is not None, q.bootstrap, rates.posterior, rates.through,
                                  rates.paired, more=[*b.unnamed_guests(list(insts)), *_thresholds(b, exprs, insts, read, boot.ranged, True, False), *replicated_notes(b, exprs, insts, boot.ranged),
                                                       *_refitted(again, boot.ranged, bool(q.totals or q.subtotals or q.sets)), *_beyond(model, boot.thin),
                                                       *small_words(model, _grouped(q, exprs, insts, boot.ranged), True), *alone_words(_lone(b, q, exprs, insts, boot.ranged))]))
        return Noisy(columns, [*boot.joins, *rates.joins, *weighted.joins], ctes)
    probed = probed and q.sample is None          # a sampled answer's rows have is_few_sampled
    got = b.noise_intervals_t(exprs, insts, read, merge, final, as_sql, probed)
    columns, joins, ctes = list(got.columns), b.noise_join_t(final, got.moments), [m.cte for m in got.moments]
    without = [(m, _why(again, m, w)) for m, w in got.without]
    rates = _credible(b, q, exprs, shrunks or [], merge, final, columns, ctes, without)
    weighted = survey_intervals(b, q, exprs, insts, merge, final, as_sql, columns, ctes, without)
    joins += [*rates.joins, *weighted.joins]
    b.notes.extend(weighted.notes([*got.ranged, *got.exact], exprs, insts, b))
    bounds = _clip(model, q, exprs, insts, columns, [m for m in got.ranged if m not in rates.measures and m not in got.logged])
    more = [*b.unnamed_guests(list(insts)), *_thresholds(b, exprs, insts, read, got.ranged, False, probed), *([range_note(bounds)] if bounds else []),
            *([log_note(list(got.logged), [m for m in got.ranged if m not in got.logged])] if q.log_scale else []),
            *([] if probed else [*small_words(model, _grouped(q, exprs, insts, got.ranged)), *alone_words(_lone(b, q, exprs, insts, got.ranged))])]
    if len(weighted.measures) < len(q.measures):
        b.notes.append(noise_note(model, q.intervals, got.ranged, got.exact, without, q.sample is not None, q.bootstrap, rates.posterior, rates.through, rates.paired, more))
    if told is not None:       # the pilot of an error target (sampling.py): which measures have an interval to aim at
        reasons = dict(without)
        told += [Told("ranged") if m in got.ranged else Told("exact") if m in got.exact else Told("none", reasons.get(m)) for m in q.measures]
    few = None
    if q.sample is not None:   # FALSE where every entity is read (exact), empty where no measure is judged
        few = (t.lit(False) if threshold(q.sample) is None else
               t.cast(t.compare(t.case([(b.unless_whole_t(t.and_(*got.few)), t.lit(0))], t.lit(1)), "=", t.lit(1)), "BOOLEAN") if got.few else t.cast(exp.Null(), "BOOLEAN"))
    entities = model.entity.table if model.entity else "entities"
    small = [(Small(m, f"__few{j}", entities, q.intervals), mark) for j, (m, mark) in enumerate(got.small)]
    small += [(Small(m, f"__alone{j}", entities, q.intervals, "alone"), mark) for j, (m, mark) in enumerate(got.alone)]
    small += [(Small(m, f"__bare{j}", entities, q.intervals, "bare"), mark) for j, (m, mark) in enumerate(got.bare)]
    small += [(Small(m, f"__tied{j}", entities, q.intervals, "tied"), mark) for j, (m, mark) in enumerate(got.tied)]
    return Noisy(columns, joins, ctes, few=few, small=small, beside=got.beside)


def _grouped(q: Query, exprs: dict[str, exp.Expr], insts: dict[Inst, str], ranged: list[str]) -> list[str]:
    """The measures with an interval that read a sum or an average over groups (noise_small.py); none under `sample`, whose
    rows have is_few_sampled."""
    names = {a: i for i, a in insts.items()}
    return [] if q.sample is not None else [m for m in ranged if any((i := names.get(c.name)) is not None and over_groups(i) for c in exprs[m].find_all(exp.Column))]


def _lone(b: _Builder, q: Query, exprs: dict[str, exp.Expr], insts: dict[Inst, str], ranged: list[str]) -> list[str]:
    """The measures with an interval that read a distinct count of other values, or a count of groups; none under `sample`."""
    held = {a for i, a in insts.items() if f"c_{a}" in b.centred}
    return [] if q.sample is not None else [m for m in ranged if any(c.name in held for c in exprs[m].find_all(exp.Column))]


def _why(again: RowsAgain | None, measure: str, why: str) -> str:
    return why if again is None else again.why(measure, why)


def _refitted(again: RowsAgain | None, ranged: list[str], totals: bool) -> list[str]:
    """What the interval of a forecast or a projection is, for NOISE; in total rows (`totals`) a projection has a value, its
    rows' sum, and no interval."""
    ms = [m for m in ranged if again is not None and again.forecast(m)]
    summed = [m for m in ranged if totals and again is not None and again.projected(m)]
    return ([(f"{', '.join(ms)}: fitted again in each replicate: the interval of the fit, as another draw of the entities would move it, not of the value to "
            f"come (forecast_low and forecast_high, projected_low and projected_high)")] if ms else []) + (
            [f"{', '.join(summed)}: no interval in the total rows, whose value is the sum of its rows' estimates"] if summed else [])


def _beyond(model: Model, thin: tuple[str, ...]) -> list[str]:
    """Where a measure that reads a quantile has no interval, for NOISE (builder/beyond.py)."""
    if not thin:
        return []
    entity = model.entity.table if model.entity else "entities"
    return [(f"{', '.join(thin)}: both ends empty where the rows of the cell are of too few {entity} for a quantile it reads, fewer than {BEYOND} expected beyond "
             f"it (16 for a median, 80 for 0.9 or 0.1, 800 for 0.99; counted as (sum of m)^2 / sum of m^2, m the rows of each): so near the last value found "
             f"it is as an extreme, and an interval stated at 95 % held the truth in as few as 27 % of draws")]


@dataclass(frozen=True, slots=True)
class _Rates:
    """The measures with a credible interval of a shrunk rate: the rate itself, a formula through it, one of two rates; and
    the joins of what they read to the answer's rows."""
    posterior: list[str]
    through: list[str]
    paired: dict[str, bool]          # ... whether the two rates are of the same trials
    joins: list[exp.Join]

    @property
    def measures(self) -> list[str]:
        return [*self.posterior, *self.through, *self.paired]


def _credible(b: _Builder, q: Query, exprs: dict[str, exp.Expr], shrunks: list[Shrunk], merge: bool, final: str, columns: list[exp.Alias], ctes: list[exp.CTE],
              without: list[tuple[str, str]]) -> _Rates:
    """The credible intervals of the measures that hold a shrunk(x, n) (credible.py), put in their `columns`, what they read
    added to `ctes`; `without` keeps the measures without one, with why."""
    assert q.intervals is not None
    got = _Rates([], [], {}, [])
    keys = [f"k{k}" for k in range(len(q.by))]
    for j, m in enumerate(q.measures):
        held = inside(exprs[m], shrunks)
        if held is None or merge or q.sample is not None:
            continue
        if isinstance(held, str):
            without[:] = [(w[0], held) if w[0] == m else w for w in without]
            continue
        if isinstance(held, Pair):
            sides = [credible_t(s, final, keys, q.intervals, b.d, f"sc{j}{x}_") for s, x in ((held.first, "a"), (held.second, "b"))]
            low, high = held.ends_t(exprs[m], sides[0][2], sides[1][2])
            got.paired[m] = held.same_trials
        else:
            sides = [credible_t(held.s, final, keys, q.intervals, b.d, f"sc{j}_")]
            low, high = held.ends_t(*sides[0][2].bounds())
            (got.posterior if isinstance(held.form.unnest(), exp.Column) else got.through).append(m)
        columns[2 * j:2 * j + 2] = [t.alias(low, m + LOW), t.alias(high, m + HIGH)]
        for more, on, _ in sides:
            ctes += more
            got.joins.append(on)
        without[:] = [w for w in without if w[0] != m]
    return got


def _clip(model: Model, q: Query, exprs: dict[str, exp.Expr], insts: dict[Inst, str], columns: list[exp.Alias], ranged: list[str]) -> dict[str, float]:
    """Each measure's low bound by the delta method kept within its range (noise_range.py): at 0 for a measure that
    cannot be negative, at -1 for `@relative_change` of one; the measures clipped, with their bounds."""
    names = {a: i for i, a in insts.items()}
    bounds: dict[str, float] = {}
    for j, m in enumerate(q.measures):
        if m not in ranged or (bound := lower_bound(model, m, exprs[m], names)) is None:
            continue
        assert columns[2 * j].alias == m + LOW, columns[2 * j]
        columns[2 * j] = t.alias(clipped_low(columns[2 * j].this, bound), m + LOW)
        bounds[m] = bound
    return bounds


def _thresholds(b: _Builder, exprs: dict[str, exp.Expr], insts: dict[Inst, str], read: dict[Inst, Reading], ranged: list[str], boot: bool, probed: bool) -> list[str]:
    """What an interval of a trimmed or capped measure holds, for NOISE: its threshold's own noise (builder/thresholds.py: each
    entity's pull on it; Yuen's winsorized variance for a trimmed mean), moved in each replicate by that pull under the
    bootstrap; not in a count of groups or of distinct values, read from the entities alone in theirs
    (statement_groups.py, builder/distinct.py). A threshold of a count's scores, which
    tie, may jump: said where the statement `run` sends does not look for it (`probed`; noise_small.py)."""
    names = {a: i for i, a in insts.items()}
    inside = {i: found for i in insts if (found := trims_inside(b.m, b.q, i)) is not None}

    def having(of: Callable[[Inst, str], bool]) -> list[str]:
        return [m for m in ranged if any((i := names.get(c.name)) is not None and of(i, c.name) for c in exprs[m].find_all(exp.Column))]

    def reading(counts: bool) -> list[str]:
        return having(lambda i, a: i in read and (f"c_{a}" in b.centred or values_given(b.m, i)) == counts and (i.trim is not None or (i in inside and (counts or inside[i].counted))))
    out = [f"{', '.join(given)}: a count of groups or of distinct values under a trim or a cap: its threshold is taken as given, its own noise is not in the interval"] if (
        given := list(dict.fromkeys([*reading(True), *having(lambda i, a: i in b.replicated and values_given(b.m, i))]))) else []
    if kept := having(lambda i, a: i in inside and not inside[i].counted and f"c_{a}" not in b.centred):
        out.append(f"{', '.join(kept)}: the formula per group holds a trim or a cap that not all of it is under, or whose threshold this method does not move: "
                   f"it is taken as given, its own noise is not in the interval, which may be too narrow ({GIVEN})")
    if not (measures := reading(False)):
        return out
    how = ("each replicate moves the threshold by its entities' pull on it, to first order, rather than ranking them again" if boot else
           "each entity's pull on it counted, the winsorized variance of a trimmed mean (Yuen)")
    out.append(f"{', '.join(measures)}: the threshold of the trim or the cap is read from the data, and its own noise is in the interval ({how})")
    def cut_by_count(here: bool) -> list[str]:
        """Those cut at a quantile of a count, whose threshold is in this statement (`here`), or in the groups' own."""
        return [m for m in having(lambda i, a: i in read and f"c_{a}" not in b.centred and (read[i].cte in b.tied) == here and by_count(b.m, i, inside.get(i))) if m in measures]
    tied = "cut at a quantile of a count, whose scores tie: where it lies near the share at which the count steps from one number to the next, the threshold jumps, which its noise does not hold, "
    if not probed and (counted := cut_by_count(True)):
        out.append(f"{', '.join(counted)}: {tied}and the interval may be far too narrow ({TIED}); this answer does not look for such rows")
    if not boot and (counted := cut_by_count(False)):         # the bootstrap ranks the entities of each group again (builder/reranked.py)
        out.append(f"{', '.join(counted)}: {tied}and the interval may be far too narrow ({TIED}); inside the groups of another dimension the bootstrap ranks again and held 93 to 95 %: "
                   f"`intervals: {{bootstrap: 200}}`")
    return out
