"""The intervals of a statement's weighted measures from the replicate weights of a sample design (`survey` of a fact; SEMANTICS section 12,
"A sample design"; docs/design/survey-weights.md): a measure is its formula over the sums by each replicate weight (builder/survey.py), its variance
the design's scale times the sum of the squared distances of those from its value."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.noise_kinds import MERGED, READ_BEFORE, _valued, level_z, read_before
from .builder.noise_log import log_ends_t
from .builder.survey import changes_t, numbers_t, replicated_by, why_unreplicated
from .model.facts import Survey
from .model.survey import weighted_under
from .noise_range import clipped_low, lower_bound, range_note
from .notes import Note
from .request import HIGH, LOW, Query
from .resolve import Inst, _show


@dataclass(slots=True)
class Weighted:
    """The measures with an interval from replicate weights, by the fact and the design they are of, and the joins of what they read to the answer's rows."""
    level: float
    of: dict[str, tuple[str, Survey]] = field(default_factory=dict)          # measure -> (its fact, the design)
    joins: list[exp.Join] = field(default_factory=list)
    bounds: dict[str, float] = field(default_factory=dict)          # the measures kept within their range

    @property
    def measures(self) -> list[str]:
        return [*self.of]

    def notes(self, rest: Sequence[str], exprs: dict[str, exp.Expr], insts: dict[Inst, str], b: _Builder) -> list[Note]:
        """SURVEY_INTERVALS, per design; SURVEY_NO_REPLICATES, the measures of `rest` (with an interval of another kind) that read a weight whose fact has no replicates."""
        out = []
        for fact, d in dict.fromkeys(self.of.values()):
            ms = [m for m, x in self.of.items() if x == (fact, d)]
            kept = {m: self.bounds[m] for m in ms if m in self.bounds}
            out.append(Note("SURVEY_INTERVALS", f"{', '.join(ms)}: {self.level * 100:g} % intervals (columns {LOW}, {HIGH}) from the sample design of {fact}: each computed again "
                            f"with each of the {len(d.replicates)} replicate weights {d.replicates[0]} to {d.replicates[-1]} in place of {d.weight}; the variance is "
                            f"{d.scale:.6g} times the sum of their squared distances from the value ({d.words}), the interval the value and {level_z(self.level):.4g} standard errors"
                            + (f"; each value of {d.waves} is a sample drawn apart: their variances add up" if d.waves else "")
                            + "; both ends empty where a row of the cell has no replicate weight, or a replicate no value"
                            + (f"; {range_note(kept)}" if kept else "")))
        names = {a: i for i, a in insts.items()}
        plain: dict[str, list[str]] = {}
        for m in rest:
            for i in _read(exprs[m], names):
                if (w := weighted_under(b.m, i.measure)) is not None and not w.replicates and m not in plain.setdefault(w.weight, []):
                    plain[w.weight].append(m)
        out += [Note("SURVEY_NO_REPLICATES", f"{', '.join(ms)}: weighted by {w}, and the model has no replicate weights for it (`survey`): the interval takes every row's "
                     "draw as independent and the weights as given, so what the sample design adds (clusters) or takes away (strata, weights set to known totals) is not in it: "
                     "it is no published margin of error") for w, ms in plain.items()]
        return out


def _read(e: exp.Expr, names: dict[str, Inst]) -> list[Inst]:
    """The instances a measure's value reads, not those only a condition does (a guard's)."""
    return list(dict.fromkeys(names[c] for c in _valued(e) if c in names and not names[c].raw))


def survey_intervals(b: _Builder, q: Query, exprs: dict[str, exp.Expr], insts: dict[Inst, str], merge: bool, final: str,
                     as_sql: Callable[[str, exp.Expr], exp.Expr], columns: list[exp.Alias], ctes: list[exp.CTE], without: list[tuple[str, str]]) -> Weighted:
    """The intervals of the measures of weighted sums, put in their `columns`, what they read added to `ctes`; `without` keeps the measures
    without one, with why."""
    assert q.intervals is not None
    out = Weighted(q.intervals)
    names = {a: i for i, a in insts.items()}
    groups: dict[tuple[str, Survey], dict[int, list[Inst]]] = {}         # by design: the places of its measures, and the weighted sums each reads
    for j, m in enumerate(q.measures):
        used = _read(exprs[m], names)
        found = {i: d for i in used if (d := replicated_by(b.m, i)) is not None}
        if not found:
            continue
        if (why := _why_not(b, exprs[m], used, found, merge, [*names])) is not None:
            without[:] = [(w[0], why) if w[0] == m else w for w in without]
            continue
        i, d = next(iter(found.items()))
        fact = b.fact(i)
        out.of[m] = (fact.of or fact.name, d)
        groups.setdefault(out.of[m], {})[j] = [*found]
    for g, ((_, d), measures) in enumerate(groups.items()):
        ctes += _spread(b, exprs, insts, final, f"w{g}", d, {q.measures[j]: v for j, v in measures.items()})
        out.joins.append(_joined(b, final, f"w{g}q", "bk"))
        for n, j in enumerate(measures):
            m = q.measures[j]
            est, half = as_sql(m, exprs[m]), t.times(t.lit(level_z(q.intervals)), t.col(f"s{n}", f"w{g}q", quoted=False))
            low: exp.Expr = t.minus(t.paren(t.fresh(est)), t.fresh(half))
            high: exp.Expr = t.plus(t.paren(t.fresh(est)), t.fresh(half))
            if (bound := lower_bound(b.m, m, exprs[m], names)) is not None:
                if q.log_scale:
                    low, high = log_ends_t(est, half, bound)
                else:
                    low, out.bounds[m] = clipped_low(low, bound), bound
            columns[2 * j:2 * j + 2] = [t.alias(low, m + LOW), t.alias(high, m + HIGH)]
    without[:] = [w for w in without if w[0] not in out.of]
    return out


def _why_not(b: _Builder, e: exp.Expr, used: list[Inst], found: dict[Inst, Survey], merge: bool, names: list[str]) -> str | None:
    """Why a measure of weighted sums has no interval from replicate weights (None: it has one)."""
    if merge:
        return MERGED
    if len(two := {(b.m.source(b.fact(i).table), d) for i, d in found.items()}) > 1:
        return (f"it reads weights of several designs ({', '.join(sorted({d.weight for _, d in two}))}), and nothing says that a replicate of one is the same draw as "
                "that of another")
    for i in used:
        if i in found:
            if (why := why_unreplicated(b, i)) is not None:
                return why
            if i not in b.weighed:
                return "a weighted sum that is not read from the rows of its fact"
        elif b.kind_of(i) != "exact":
            return f"it reads {_show(i)} too, which is not weighted: the replicate weights do not say its noise"
    if read_before(e, names, len(b.by)):
        return READ_BEFORE
    if e.find(exp.Window) is not None:
        return "a calculation over the answer's rows: not computed again with each replicate weight (not built)"
    if isinstance(e.unnest(), (exp.Predicate, exp.Connector, exp.Not, exp.Boolean)):
        return "true or false, no number"
    return None


def _spread(b: _Builder, exprs: dict[str, exp.Expr], insts: dict[Inst, str], final: str, g: str, d: Survey, measures: dict[str, list[Inst]]) -> list[exp.CTE]:
    """The CTEs that end in `<g>q`: per row of the answer, the standard error of each of the measures (`s0`, `s1`, ...)."""
    sums = list(dict.fromkeys(i for xs in measures.values() for i in xs))
    numbers = f"{g}n"
    ctes = numbers_t(d, [b.weighed[i] for i in sums], numbers, f"{g}s")
    joins = [t.join(t.table(numbers, "x"), how="CROSS")]
    for n, i in enumerate(sums):
        b.redrawn[i] = f"{g}c{n}"
        keys = [f"k{j}" for j in b.kept(i)]
        ctes.append(changes_t(b, b.redrawn[i], keys, d, b.weighed[i], numbers, f"{g}s"))
        joins.append(t.join(t.table(b.redrawn[i]), t.and_(*(b.d.same_t(_c(k, b.redrawn[i]), _c(k, final)) for k in keys),
                                                          t.compare(_c("__r", b.redrawn[i]), "=", _c("n", "x"))), "LEFT"))
    keys = [f"k{j}" for j in range(len(b.by))]
    values: list[t.Piece] = [t.alias(_c(k, final), k, quoted=False) for k in keys]
    for n, m in enumerate(measures):
        values += [t.alias(t.cast(b._replicate_t(exprs[m], insts, {}, {}, final, None), "DOUBLE"), f"v{n}", quoted=False),
                   t.alias(t.cast(b._replicate_t(exprs[m], {}, {}, {}, final, None), "DOUBLE"), f"y{n}", quoted=False)]
    ctes.append(t.cte(f"{g}v", t.select(values, t.table(final), joins=joins)))
    errors: list[t.Piece] = [t.alias(_c(k, "v"), f"b{k}", quoted=False) for k in keys]
    for n in range(len(measures)):
        far = t.paren(t.minus(_c(f"v{n}", "v"), _c(f"y{n}", "v")))
        every = t.compare(t.agg("count", _c(f"v{n}", "v")), "=", t.agg("count"))
        errors.append(t.alias(t.case([(every, t.sqrt(t.times(t.lit(d.scale), t.agg("sum", t.times(far, t.fresh(far))))))]), f"s{n}", quoted=False))
    return [*ctes, t.cte(f"{g}q", t.select(errors, t.table(f"{g}v", "v"), group_by=[_c(k, "v") for k in keys]))]


def _joined(b: _Builder, final: str, name: str, prefix: str) -> exp.Join:
    if not b.by:
        return t.join(t.table(name), how="CROSS")
    return t.join(t.table(name), t.and_(*(b.d.same_t(_c(f"k{j}", final), _c(f"{prefix}{j}", name)) for j in range(len(b.by)))), "LEFT")


def _c(name: str, table: str) -> exp.Column:
    return t.col(name, table, quoted=False)
