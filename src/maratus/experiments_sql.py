"""CUPED in an experiment's answer (docs/design/experiments.md, "Stage 2: CUPED"): each measure read per unit is also
given adjusted by the unit's value of the same measure in the days before its exposure, in the same statement.

The engine's statement of the answer (the variants' rows) is joined to a statement over the units' own rows: the request
of the experiment asked by unit (`__x_<name>_unit`), with each measure, its value in the `cuped` days before the
exposure (`m@life(-days, -1)`, the same modifiers), whether the unit counts for it (its units measure: it lived the
window, kept by the filters on the entity) and whether its entity was there before its exposure (`__x_<name>_seen`).
Over those rows, in SQL:

- per variant the units' sums and cross products; within each variant, the centered ones (C);
- pooled over the variants (in each group of the other keys of `by`): S = the sum of the variants' C, and the means of the
  covariates over every unit;
- theta = S_zz^-1 S_zy over the covariates z = (x, seen) (Deng et al. 2013: the same measure before the exposure, and
  for the units with no data before it an indicator, section 4.2), one covariate when the other does not vary;
- the adjusted value of a variant ybar - theta . (zbar_v - zbar) (Charette and Boudreault 2025, eq. 18: a mean, so that a
  relative lift can be read), its variance the variance of y - theta . z over the variant's units divided by n (the
  engine's own variance of a mean, so that with theta = 0 the interval is the plain one);
- the lift against the control's adjusted value by the delta method of two independent means.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from . import sqltree as t
from .builder.noise_kinds import level_z
from .filter_values import PROBE_ROW
from .model import Experiment
from .model.experiments import names
from .statement_types import Drafted

if TYPE_CHECKING:
    from .experiments import Value

KEPT = "__xc"            # + k: a measure adjusted; KEPT_LIFT + k: its lift against the control
KEPT_LIFT = "__xk"
TINY = 1e-9              # a sum of centered squares below this share of the raw one: the covariate does not vary


@dataclass(frozen=True, slots=True)
class Mixture:
    """An always-valid interval (Johari et al. 2017, the mSPRT with a normal mixture N(0, tau^2) over the effect): for an
    estimate with variance V the half-width sqrt(V (V + tau^2) / tau^2 (log((V + tau^2) / V) - 2 log alpha)). tau^2 is
    rho^2 sigma^2 with sigma^2 = V n (the variance per unit, n the units compared), rho chosen so that the interval is
    tightest at `units` (Howard et al. 2021, eq. 3.9's approximation, as GrowthBook's N*): with r = n rho^2,
    half = sqrt(V) sqrt((1 + r) / r (log(1 + r) - 2 log alpha))."""
    units: int
    level: float

    @property
    def rho2(self) -> float:
        c = self.c
        return (c + math.log(c + 1)) / self.units

    @property
    def c(self) -> float:          # -2 log alpha
        return -2 * math.log(1 - self.level)

    def factor(self, n: exp.Expr) -> exp.Expr:
        """The always-valid half-width over the standard error, for n units compared; empty for none."""
        r = t.paren(t.times(t.cast(n, "DOUBLE"), t.lit(self.rho2)))
        more = t.plus(t.lit(1), r)
        return t.sqrt(t.times(t.div(t.paren(more), t.func("nullif", r, t.lit(0))), t.paren(t.plus(t.ln(more), t.lit(self.c)))))

    def half(self, se: float, n: int) -> float:
        """The same in Python (tests, notes)."""
        r = n * self.rho2
        return se * math.sqrt((1 + r) / r * (math.log(1 + r) + self.c))


@dataclass(frozen=True, slots=True)
class Cuped:
    """The measures an experiment's answer adjusts (their positions in the request) and the request of the units' rows."""
    experiment: Experiment
    adjusted: tuple[int, ...]
    body: tuple[tuple[str, Any], ...]          # the request of the units' rows, as items
    by: tuple[str, ...]                        # the other keys of `by`
    z: float                                   # the normal quantile of the intervals' level
    sequential: Mixture | None = None          # the lifts' intervals always valid (Experiment.sequential)

    def request(self) -> dict[str, Any]:
        return dict(self.body)

    def columns(self) -> tuple[str, ...]:
        """The statement's columns it adds to the answer's."""
        return tuple(f"{c}{k}{s}" for k in self.adjusted for c in (KEPT, KEPT_LIFT) for s in ("", "__low", "__high"))


def cuped_plan(x: Experiment, items: list[tuple[str, Value]], body: dict[str, Any], level: float) -> tuple[Cuped | None, list[tuple[str, str]], str]:
    """How CUPED adjusts the measures of an experiment's request: the plan (None when no measure can be), the answer's
    columns it adds (statement's name, shown name), and the words of its note."""
    assert x.cuped is not None
    n = names(x.name)
    formulas: dict[str, str] = {}
    adjusted: list[int] = []
    skipped: list[str] = []
    cols: list[tuple[str, str]] = []
    for k, (m, v) in enumerate(items):
        if v.unit is None:
            skipped.append(f"{m} (a ratio: each of its parts would need a covariate of its own)")
            continue
        if v.trimmed:
            skipped.append(f"{m} (a trim or a cap: the CUPED of a trimmed mean, Charette and Boudreault 2025, is not built)")
            continue
        pre = "@".join([v.name, f"life({-x.cuped}, -1)", *v.mods])
        formulas |= {f"__cy{k}": v.ref, f"__cx{k}": pre, f"__cn{k}": v.unit}
        adjusted.append(k)
        for c, s in ((f"{KEPT}{k}", f"{m}__cuped"), (f"{KEPT_LIFT}{k}", f"{m}__cuped_lift")):
            cols += [(c, s), (f"{c}__low", f"{s}_low"), (f"{c}__high", f"{s}_high")]
    not_adjusted = f"; not adjusted: {', '.join(skipped)}" if skipped else ""
    if not adjusted:
        return None, [], f"{x.name}: no measure of the request is adjusted by CUPED{not_adjusted}"
    by = [d for d in body["by"][1:]]
    own = {f: t for f, t in (body.get("formulas") or {}).items() if not f.startswith("__x")}
    units = {k: v for k, v in body.items() if k not in ("measures", "formulas", "by", "intervals")}
    units |= {"measures": list(formulas), "formulas": {**own, **formulas}, "by": [x.name, n["unit"], *by, n["seen"]],
              "fill": False, "min_group": False, "guards": False}
    said = (f"{x.name}: <measure>__cuped is the measure per unit adjusted by each unit's value of it in the {x.cuped} days before its "
            f"exposure (CUPED, Deng et al. 2013), and by whether the entity was there before its exposure (their section 4.2: the units "
            f"with no data before it); one theta pooled over the variants, so the adjustment moves no expected difference; "
            f"<measure>__cuped_lift against {x.control}, with intervals at {level * 100:g} %: {', '.join(items[k][0] for k in adjusted)}"
            f"{not_adjusted}")
    mixture = Mixture(x.sequential, level) if x.sequential is not None else None
    return Cuped(x, tuple(adjusted), tuple(units.items()), tuple(by), level_z(level), mixture), cols, said


def _total(*xs: exp.Expr) -> exp.Expr:
    """x * y * ..., left to right."""
    out = xs[0]
    for x in xs[1:]:
        out = t.times(out, x)
    return out


def _ratio(a: exp.Expr, b: exp.Expr) -> exp.Expr:
    """a / nullif(b, 0): empty where b is 0."""
    return t.div(a, t.func("nullif", b, t.lit(0)))


def _in(name: str) -> exp.Column:
    """A column of the step before (its alias `t`)."""
    return t.col(name, "t", quoted=False)


def _as(x: exp.Expr, name: str) -> exp.Alias:
    return t.alias(x, name, quoted=False)


def _control(x: Experiment, variant: exp.Expr) -> exp.Expr:
    """Whether the row is the control's."""
    return t.compare(variant, "=", t.lit(x.control))


def stats_t(c: Cuped, units: exp.Expr) -> exp.Expr:
    """The statement over the units' rows: per variant (and other key of `by`) its adjusted values and lifts, with
    their intervals, in columns KEPT<k>, KEPT_LIFT<k> (and __low, __high); keys `v`, `b0`, `b1`..."""
    x = c.experiment
    keys = ["v", *(f"b{j}" for j in range(len(c.by)))]

    def over(value: exp.Expr, fn: str = "sum") -> exp.Expr:
        """An aggregate over the variants of the group."""
        return t.window(t.agg(fn, value), [_in(b) for b in keys[1:]])
    level: exp.Expr = t.select(_unit_rows(c), t.subquery(units, "p"))
    level = t.select([*map(_in, keys), *_sums(c.adjusted)], t.subquery(level, "t"), group_by=[_in(b) for b in keys])
    centered = [_as(t.minus(_in(f"{a}{b}{k}"), _ratio(t.times(_in(f"{a}{k}"), _in(f"{b}{k}")), _in(f"n{k}"))), f"c{a}{b}{k}")     # within the variant
                for k in c.adjusted for a, b in (("y", "y"), ("x", "x"), ("i", "i"), ("x", "y"), ("i", "y"), ("x", "i"))]
    pooled: list[exp.Expr] = []       # over the variants: the pooled sums, the covariates' means, their raw squares
    for k in c.adjusted:
        pooled += [*(_as(over(_in(f"c{ab}{k}")), f"p{ab}{k}") for ab in ("xx", "ii", "xi", "xy", "iy")),
                   *(_as(_ratio(over(_in(f"{a}{k}")), over(_in(f"n{k}"))), f"m{a}{k}") for a in "xi"),
                   *(_as(over(_in(f"{a}{a}{k}")), f"r{a}{k}") for a in "xi")]
    against = [_as(over(t.case([(_control(x, _in("v")), _in(f"{a}{k}"))]), "max"), f"c{a}{k}") for k in c.adjusted for a in "asn"]
    for cols in (centered, pooled, [y for k in c.adjusted for y in _theta(k)], [y for k in c.adjusted for y in _adjusted(k)], against):
        level = t.select([t.star("t"), *cols], t.subquery(level, "t"))
    return t.select([*map(_in, keys), *(y for k in c.adjusted for y in _shown(c, k))], t.subquery(level, "t"))


def _unit_rows(c: Cuped) -> list[exp.Expr]:
    """The units' rows: the keys, whether the entity was there before (i), and per measure whether the unit counts (u), its value (y) and
    its value before the exposure (x)."""
    n = names(c.experiment.name)

    def read(name: str) -> exp.Expr:
        return t.col(name, "p")

    def number(name: str) -> exp.Expr:
        return t.cast(t.func("coalesce", read(name), t.lit(0)), "DOUBLE")
    rows: list[exp.Expr] = [_as(read(c.experiment.name), "v"), *(_as(read(b), f"b{j}") for j, b in enumerate(c.by)), _as(t.cast(read(n["seen"]), "DOUBLE"), "i")]
    for k in c.adjusted:
        rows += [_as(t.case([(t.compare(read(f"__cn{k}"), ">", t.lit(0)), t.cast(t.lit(1), "DOUBLE"))]), f"u{k}"),
                 _as(number(f"__cy{k}"), f"y{k}"), _as(number(f"__cx{k}"), f"x{k}")]
    return rows


def _sums(adjusted: tuple[int, ...]) -> list[exp.Expr]:
    """Per variant: the sums over its units."""
    out: list[exp.Expr] = []
    for k in adjusted:
        u, of = _in(f"u{k}"), {"y": _in(f"y{k}"), "x": _in(f"x{k}"), "i": _in("i")}
        out += [_as(t.agg("sum", _total(u, *(of[a] for a in ab))), f"{ab or 'n'}{k}") for ab in ("", "y", "x", "i", "yy", "xx", "ii", "xy", "iy", "xi")]
    return out


def _theta(k: int) -> list[exp.Expr]:
    """The slopes of a measure on its two covariates (tx, ti); on one when the other does not vary, 0 on none."""
    xx, ii, xi, xy, iy = (_in(f"p{ab}{k}") for ab in ("xx", "ii", "xi", "xy", "iy"))
    det = t.paren(t.minus(t.times(xx, ii), t.times(xi, xi)))
    varies = {"x": t.compare(xx, ">", t.times(t.lit(TINY), _in(f"rx{k}"))), "i": t.compare(ii, ">", t.times(t.lit(TINY), _in(f"ri{k}")))}
    both = t.and_(varies["x"], varies["i"], t.compare(det, ">", _total(t.lit(TINY), xx, ii)))
    return [_as(t.case([(both, t.div(t.paren(t.minus(t.times(ii, xy), t.times(xi, iy))), det)), (varies["x"], t.div(xy, xx))], t.lit(0)), f"tx{k}"),
            _as(t.case([(both, t.div(t.paren(t.minus(t.times(xx, iy), t.times(xi, xy))), det)),
                        (t.and_(varies["i"], t.not_(varies["x"])), t.div(iy, ii))], t.lit(0)), f"ti{k}")]


def _adjusted(k: int) -> list[exp.Expr]:
    """A variant's adjusted mean (a) and its variance (s)."""
    n, tx, ti = _in(f"n{k}"), _in(f"tx{k}"), _in(f"ti{k}")

    def off(a: str, slope: exp.Expr) -> exp.Expr:
        """What a covariate's distance from its mean over every unit takes off."""
        return t.times(slope, t.paren(t.minus(_ratio(_in(f"{a}{k}"), n), _in(f"m{a}{k}"))))
    var: exp.Expr = t.minus(t.minus(_in(f"cyy{k}"), _total(t.lit(2), tx, _in(f"cxy{k}"))), _total(t.lit(2), ti, _in(f"ciy{k}")))
    for x in (_total(tx, tx, _in(f"cxx{k}")), _total(t.lit(2), tx, ti, _in(f"cxi{k}")), _total(ti, ti, _in(f"cii{k}"))):
        var = t.plus(var, x)
    return [_as(t.minus(t.minus(_ratio(_in(f"y{k}"), n), off("x", tx)), off("i", ti)), f"a{k}"), _as(_ratio(t.paren(var), t.times(n, n)), f"s{k}")]


def _shown(c: Cuped, k: int) -> list[exp.Expr]:
    """A measure's columns: its adjusted value and its lift against the control's, each with its interval."""
    a, ca = _in(f"a{k}"), _in(f"ca{k}")

    def sd(variance: exp.Expr) -> exp.Expr:
        return t.sqrt(t.func("greatest", variance, t.lit(0)))

    def ranged(value: exp.Expr, half: exp.Expr, name: str) -> list[exp.Expr]:
        return [t.alias(value, name), t.alias(t.minus(value, half), f"{name}__low"), t.alias(t.plus(value, half), f"{name}__high")]
    lift = t.minus(_ratio(a, ca), t.lit(1))
    var = t.case([(_control(c.experiment, _in("v")), t.lit(0))],
                 t.plus(t.div(_in(f"s{k}"), t.paren(t.times(ca, ca))), t.div(_total(a, a, _in(f"cs{k}")), t.paren(_total(ca, ca, ca, ca)))))
    lift_half = t.times(t.lit(c.z), sd(var)) if c.sequential is None else t.times(sd(var), c.sequential.factor(t.plus(_in(f"n{k}"), _in(f"cn{k}"))))
    return [*ranged(a, t.times(t.lit(c.z), sd(_in(f"s{k}"))), f"{KEPT}{k}"), *ranged(lift, lift_half, f"{KEPT_LIFT}{k}")]


LIFT_BOUND = re.compile(r"__xl(\d+)__(low|high)")


def _joined(answer: exp.Expr, columns: tuple[str, ...], keys: tuple[str, ...], order: exp.Order | None, x: Experiment,
            c: Cuped | None, stats: exp.Expr | None, mixture: Mixture | None, z: float, rest: tuple[str, ...] = ()) -> exp.Expr:
    """The answer's statement (or its probe, whose own columns `rest` follow `columns`), its order taken off, in the answer's `order` (of
    its columns' names): with CUPED's columns after its `columns`, joined by its keys (a measure the answer
    leaves empty, by a guard, empty adjusted too); with a mixture, each lift's bounds always valid: its standard error
    read off its upper bound (the lower one may be clipped), the units of the row and of the control's row."""
    def read(name: str) -> exp.Expr:
        return t.col(name, "xn")
    control = _control(x, read(x.name))
    select: list[exp.Expr] = []
    for col in columns:
        if mixture is not None and (m := LIFT_BOUND.fullmatch(col)):
            k, side = m.group(1), m.group(2)
            lift, high, of = read(f"__xl{k}"), read(f"__xl{k}__high"), read(f"__xu{k}")
            units = t.plus(of, t.window(t.agg("max", t.case([(control, of)])), [read(key) for key in keys[1:]]))
            half = t.times(t.div(t.paren(t.minus(high, lift)), t.lit(z)), mixture.factor(units))
            select.append(t.alias(t.case([(control, read(col))], t.minus(lift, half) if side == "low" else t.plus(lift, half)), col))
        else:
            select.append(read(col))
    joins: list[exp.Join] = []
    if c is not None and stats is not None:
        select += [t.alias(t.case([(t.is_null(read("__xv" + col[len(KEPT):].split("__")[0])), t.lit(None))], t.col(col, "xg")), col) for col in c.columns()]
        same = [t.not_distinct(read(key), t.col(g, "xg", quoted=False)) for key, g in zip(keys, ["v", *(f"b{j}" for j in range(len(c.by)))])]
        joins.append(t.join(t.subquery(stats, "xg"), t.and_(*same), "LEFT"))
    out = t.select([*select, *map(read, rest)], t.subquery(answer, "xn"), joins=joins)
    if order is not None:
        out.set("order", order)
    return out


def _unordered(statement: exp.Expr) -> exp.Order | None:
    """Takes the statement's ORDER BY off it (a derived table has none in T-SQL) and returns it. An experiment's request has no `limit`."""
    order = statement.args.get("order")
    statement.set("order", None)
    return order


def wrapped(answer: Drafted, x: Experiment, level: float, c: Cuped | None, units: Drafted | None) -> Drafted:
    """The answer with CUPED's columns and the lifts' always-valid bounds, its probe too."""
    stats = None
    if c is not None and units is not None:
        _unordered(units.statement)
        stats = stats_t(c, units.statement)
    mixture, z, rest = Mixture(x.sequential, level) if x.sequential is not None else None, level_z(level), answer.rest
    order = _unordered(answer.statement)          # the probe's rows in the answer's order: its own row is left out by run
    probe = answer.probe
    if probe is not None and rest.probe is not None:          # its own columns are those after the answer's (probe.py), its row's flag the last
        own = tuple(x.alias_or_name for x in probe.expressions[len(rest.columns):])
        assert own[-1] == PROBE_ROW
        _unordered(probe)
        probe = _joined(probe, rest.columns, rest.keys, order.copy() if order is not None else None, x, c, stats.copy() if stats is not None else None,
                        mixture, z, own)
    statement = _joined(answer.statement, rest.columns, rest.keys, order, x, c, stats, mixture, z)
    return Drafted(statement, probe, replace(rest, columns=(*rest.columns, *(c.columns() if c is not None else ()))))
