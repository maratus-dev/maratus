"""The range of a measure, which its interval by the delta method keeps within (`intervals`; docs/design/noise.md, step 16).

The delta method's interval is the value plus or minus z standard errors: symmetric, it passes below 0 for a total of a
few large values (a week's revenue of 37 customers, -4 920 to 55 597) and below -100 % for a relative change. Such a
bound says a total that cannot be negative might be: the interval is clipped at the measure's range, with a note that
it is approximate there (20 Dec 2026). The log-scale interval of a ratio, which stays in range
by itself, is the more exact option: `intervals: {scale: log}` (builder/noise_log.py).

A measure cannot be negative when the model says so of each value it adds up: a count and a distinct count always, a
sum (an average, a quantile, a minimum, a maximum) whose measure is marked `never_negative: true` or whose values the
data profile found none below 0; and a formula of such measures by +, *, / (nullif, coalesce, a CASE's branches, a
cast), a share among them. Nothing else is clipped: a difference, a sum the model and the profile say nothing of.
`@relative_change` of a measure that cannot be negative cannot fall below -1 (a fall of 100 %)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from sqlglot import exp

from . import sqltree as t
from .data_profile import Profile
from .formula import parse_reference
from .model import Measure, Model, compare_of
from .model.durations import COVERED
from .notes import Note
from .request import HIGH, LOW
from .resolve import Inst

COUNTS = ("count", "count_distinct")
SIGNED_AGGS = ("sum", "avg", "min", "max", "median", "mode")     # their value is never negative when every value is not


def signed(model: Model, profile: Profile | None, entity: str | None = None) -> Model:
    """The model with the sums the data profile found never negative marked so (`never_negative`), for the intervals
    to keep within the range, and each fact's rows without an entity counted (`guests`); the model itself when the profile says nothing more."""
    found = set(profile.never_negative) if profile is not None else set()
    marked = {n: replace(x, never_negative=True) for n, x in model.measures.items() if n in found and not x.never_negative}
    counted = {n: replace(f, guests=k) for n, f in model.facts.items() if profile is not None and f.entity and (k := _guests(profile, f.of or n, entity)) is not None}
    others = {n: signed(m, profile, n) for n, m in model.entities.items()}
    return replace(model, measures={**model.measures, **marked}, facts={**model.facts, **counted}, entities=others) if marked or counted or others else model


def _guests(profile: Profile, fact: str, entity: str | None) -> int | None:
    """The rows of the fact without the entity (one of `entities`, or the model's own) as the profile counted them; None: not counted."""
    if entity is not None:
        return None if (counted := profile.owned(entity, fact)) is None else counted[0]
    return None if (data := profile.fact(fact)) is None else data.unowned


def _values_never_negative(x: Measure, agg: str) -> bool:
    if agg in COUNTS:
        return True
    return x.never_negative and (agg == COVERED or agg in SIGNED_AGGS or agg.startswith("quantile"))


def _instance(model: Model, i: Inst) -> bool:
    """Whether an instance is never negative: a count, a distinct count, or an aggregate of values never negative (a
    nested measure: its aggregate of the entities' values, never negative when they are)."""
    x = model.measures[i.measure]
    if i.per is not None:
        _, agg, _ = i.per
        return agg in COUNTS or (agg in SIGNED_AGGS or agg.startswith("quantile")) and _base_or_nested(model, x)
    return _base_or_nested(model, x)


def _base_or_nested(model: Model, x: Measure) -> bool:
    if x.nested:
        ref = parse_reference(str(x.of), frozenset(model.measures))
        inner = model.measures[ref.name] if ref is not None else None
        return inner is not None and inner.base and (str(x.agg) in COUNTS or (str(x.agg) in SIGNED_AGGS or str(x.agg).startswith("quantile"))
                                                     and _values_never_negative(inner, str(inner.agg)))
    return x.base and _values_never_negative(x, str(x.agg))


def never_negative(model: Model, e: exp.Expr, names: Mapping[str, Inst]) -> bool:
    """Whether a measure's expression (over its instances' columns) cannot be negative."""
    match e:
        case exp.Column() if not e.table:
            i = names.get(e.name)
            return i is not None and _instance(model, i)
        case exp.Literal() if e.is_number:
            return float(e.this) >= 0
        case exp.Paren() | exp.Cast():
            return never_negative(model, e.this, names)
        case exp.Add() | exp.Mul() | exp.Div():
            return never_negative(model, e.this, names) and never_negative(model, e.expression, names)
        case exp.Nullif():
            return never_negative(model, e.this, names)
        case exp.Coalesce():
            return all(never_negative(model, a, names) for a in [e.this, *e.expressions])
        case exp.Case():
            return all(never_negative(model, i.args["true"], names) for i in e.args.get("ifs") or []) and (
                e.args.get("default") is None or never_negative(model, e.args["default"], names))
        case _:
            return False


def _unwrapped(e: exp.Expr) -> exp.Expr:
    while isinstance(e, exp.Paren):
        e = e.this
    return e


def lower_bound(model: Model, name: str, e: exp.Expr, names: Mapping[str, Inst]) -> float | None:
    """The lowest value a requested measure can take: 0 when it cannot be negative, -1 for `@relative_change` of such a measure
    (its expression (now - then) / nullif(then, 0)); None when nothing says."""
    ref = parse_reference(name, frozenset(model.measures))
    if ref is not None and any(compare_of(m) == "relative_change" for m in ref.mods):
        div = _unwrapped(e)
        sub = _unwrapped(div.this) if isinstance(div, exp.Div) else None
        if isinstance(sub, exp.Sub) and never_negative(model, sub.this, names) and never_negative(model, sub.expression, names):
            return -1.0
        return None
    return 0.0 if never_negative(model, e, names) else None


def clipped_low(low: exp.Expr, bound: float) -> exp.Expr:
    """The low bound kept at the range: the bound where the normal interval passes below it."""
    return t.case([(t.compare(t.paren(low), "<", t.lit(bound)), t.lit(bound))], t.paren(low))


def range_note(bounds: dict[str, float]) -> str:
    """What NOISE says of the measures whose interval is kept within their range."""
    zero = [m for m, b in bounds.items() if b == 0]
    change = [m for m, b in bounds.items() if b == -1]
    said = ([f"{', '.join(zero)}: never negative, the low bound kept at 0"] if zero else []) + (
        [f"{', '.join(change)}: a fall of at most 100 %, the low bound kept at -1"] if change else [])
    return "; ".join(said) + " (where the normal interval passes it, it is clipped there: approximate in those rows; note INTERVAL_CLIPPED)"


def log_note(logged: list[str], normal: list[str]) -> str:
    """What NOISE says of `scale: log`: the measures whose interval is on the logarithm, and those it does not fit."""
    said = [(f"{', '.join(logged)}: on the log scale (above {'its' if len(logged) == 1 else 'their'} lowest value by itself, the longer side upwards; in a row of "
            f"under about 30 entities with a few large values it is still short of its level: 80 to 92 % of such intervals at 95 % hold the truth)")] if logged else []
    if normal:
        said.append(f"{', '.join(normal)}: the normal interval, not the log scale's (a difference, or a measure nothing says cannot be negative: "
                    f"`never_negative: true` in the model)")
    return "; ".join(said) or "`scale: log`: no measure has an interval to take on it"


def clipped(columns: tuple[str, ...], rows: tuple[tuple[object, ...], ...]) -> list[Note]:
    """INTERVAL_CLIPPED, read from an answer's rows (the delta method's intervals): for each measure, the rows whose low
    bound sits at 0 or -1 while its value does not, how many of how many (a normal interval does not end there exactly)."""
    out = []
    for name in columns:
        if f"{name}{LOW}" not in columns or name.endswith((LOW, HIGH)):
            continue
        at, lo = columns.index(name), columns.index(f"{name}{LOW}")
        valued = [(r[at], r[lo]) for r in rows if isinstance(r[at], (int, float)) and isinstance(r[lo], (int, float))]
        for bound in (0.0, -1.0):
            if n := sum(1 for v, low in valued if low == bound and v != bound):
                out.append(Note("INTERVAL_CLIPPED", f"{name}: its interval passed below {bound:g}, which the measure cannot go under, in {n} of "
                                                    f"{len(valued)} rows: its low bound is clipped there, so it is approximate in those rows"))
    return out
