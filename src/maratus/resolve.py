"""References (`arpu@D7@no_whales`) resolved into base-measure instances (Inst) in a context. The parts of the Resolver are in
resolve_modifiers.py, resolve_compare.py and resolve_base.py, Inst and its context in resolve_inst.py."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from sqlglot import exp

from .dates import splits
from .errors import Conflict, UnknownMeasure, _measure_words, _suggest
from .formula import FormulaError, parse_formula, parse_reference
from .formula import build as build_formula
from .model import SAME, STATES, Measure, Model, ModelError, cohort_grain, compare_of, is_share, shift_name, units_note, window_name
from .model.refs import bare_said
from .model.splits import SIZE, change_of, split_formula, split_size
from .notes import Note
from .resolve_base import BaseMeasures
from .resolve_compare import Comparisons
from .resolve_inst import AVERAGE_PARTS, GUARDED, Inst, Moment, _Ctx, _plain, _show, _union, average_part, context
from .rounding import places, ranked
from .whole_numbers import rounded_t


class Resolver(Comparisons, BaseMeasures):
    """Measure references ("revenue@D7@paid") -> expressions over the columns of base-measure instances."""

    def ref(self, text: str, ctx: _Ctx | None = None) -> exp.Expr:
        if ctx is not None and ctx.split is not None:
            return self._part(self.model.measures[ctx.split], replace(ctx, split=None), split_size if text == SIZE else split_formula)
        why = None
        try:
            r = parse_reference(text, self.names) if isinstance(text, str) else None
        except FormulaError as e:
            r, why = None, e
        if r is None:
            base = text.split("@")[0] if isinstance(text, str) else None
            if isinstance(text, str) and text.count("(") > text.count(")"):   # [a, a@last(7, day)] in YAML: cut at the comma
                raise UnknownMeasure(f"unknown measure {text!r}: a reference cut at a comma; in a YAML list write it in quotes, "
                                     f"[\"{text}, ...)\"]")
            if why is not None:
                raise UnknownMeasure(f"unknown measure {text!r}: {why}")
            meant = _suggest(base, _measure_words(self.model))
            suggested = meant + text[len(base or ""):] if meant is not None and isinstance(text, str) else None
            if suggested is not None and isinstance(text, str) and " " in text:
                compact = suggested.replace(" ", "")
                if compact != text and parse_reference(compact, self.names) is not None:
                    suggested = compact
            if suggested == text:
                suggested = None
            raise UnknownMeasure(f"unknown measure {text!r}", suggested)
        return self._ref(r.name, list(r.mods), ctx or _Ctx(), ())

    def _part(self, x: Measure, ctx: _Ctx, text: Callable[[dict[str, Measure], Measure], str]) -> exp.Expr:
        """What `agg: mix` or `agg: rate` adds up: a group's part of the change its `of` names, or the size of that part (model/splits.py)."""
        f = parse_formula(text(self.model.measures, x), self.names)
        return build_formula(f, [self._ref(r.name, list(r.mods), ctx, ()) for r in f.refs])

    def _ref(self, name: str, mods: list[str], ctx: _Ctx, stack: tuple[str, ...], raw: bool = False) -> exp.Expr:
        """The measure's expression in a context; `raw`: without guards (the measures of a guard are taken as they are)."""
        if said := bare_said(name, mods, self.request[0] if self.request else ()):
            raise Conflict(said)
        if marks := [m for m in mods if is_share(m) or compare_of(m)]:
            return self._comparison(name, mods, marks, ctx, stack, raw)
        ctx = self._apply(name, mods, ctx)
        x = self.model.measures[name]
        if x.nested:                               # the measure in `of`, in this context with its own modifiers on top
            inner = parse_reference(str(x.of), self.names)
            assert inner is not None               # checked when the model was loaded
            # a funnel's step per group is a row of an inner answer too: its starts are not rows to group again
            # ... and so is a group of a step of life: a cell of the triangle, counted once its cohorts have lived it
            # ... and a group of a cohort key: a cohort, a row of the answer by that key
            # ... and a group of a measure with a guard: the guard is asked in each group, as in a row of the answer by it
            if ((of := self.model.measures[inner.name]).base and not of.funnel and of.guard is None and self.model.calendar.unit(x.per) is None and x.per not in self.model.steps and not x.also
                    and not cohort_grain(str(x.per))):
                e = self._base(inner.name, self._apply(inner.name, list(inner.mods), ctx), (name, str(x.agg), str(x.per)))
            else:
                e = self._nest(name, ctx)
            if x.split is not None and self.guards and not raw:
                e = self._split_guarded(x, e, ctx)
        elif x.base:
            e = self._base(name, ctx)
        else:
            if name in stack:
                raise ModelError(f"measure {name}: refers to itself ({' -> '.join([*stack, name])})")
            f = parse_formula(str(x.expr), self.names)
            parts = [self._ref(r.name, list(r.mods), ctx, (*stack, name), raw) for r in f.refs]
            for k in ranked(f):                        # a rank compares the values the answer shows
                if (n := places(self.model, f.refs[k].name, f.refs[k].mods)) is not None:
                    parts[k] = rounded_t(parts[k], n)
            e = build_formula(f, parts)
            if name not in self.unit_checked:          # once per formula, whatever the contexts it is read in
                self.unit_checked.add(name)
                if said := units_note(self.model.measures, name):
                    self.notes.append(Note("UNITS_MIXED", said))
        if raw or x.guard is None:
            return e
        if not self.guards:
            note = Note("GUARD_OFF", f"{name}: shown without its guard {x.guard}, which the request turned off (the values it would hide are shown)")
            if note not in self.notes:
                self.notes.append(note)
            return e
        return self._guarded(name, x.guard, e, ctx)

    def _guarded(self, name: str, guard: str, e: exp.Expr, ctx: _Ctx) -> exp.Expr:
        """The measure where its guard holds, in the same context (modifiers go down to the guard's measures), else empty."""
        f = parse_formula(guard, self.names)
        cond = build_formula(f, [self._ref(r.name, list(r.mods), ctx, (), raw=True) for r in f.refs])
        note = Note("GUARD", f"{name}: shown only where {guard} (the model's guard)")
        if note not in self.notes:
            self.notes.append(note)
        case = exp.Case(ifs=[exp.If(this=cond, true=e)])
        case.meta[GUARDED] = True
        return case

    def _split_guarded(self, x: Measure, e: exp.Expr, ctx: _Ctx) -> exp.Expr:
        """A part of a change where the change itself is shown: the guard of its ratio holds in the row now and in the row shifted."""
        c = change_of(self.model.measures, x)
        if (guard := self.model.measures[c.ratio].guard) is None:
            return e
        for mods in ([*c.mods, c.shift], list(c.mods)):
            e = self._guarded(x.name, guard, e, self._apply(c.ratio, mods, ctx))
        return e

    def _nest(self, name: str, ctx: _Ctx) -> exp.Expr:
        """A nested measure over a formula, or per a calendar grain: one instance of its own (its measure is the nested
        measure itself), counted by an inner statement broken down by `per` too (Cube's multi-stage measures)."""
        x = self.model.measures[name]
        if ctx.like is not None:
            raise Conflict(f"{name}@{SAME}: a nested measure is not built with like-for-like (its groups are counted by an inner statement)")
        i = Inst(name, tuple(sorted(ctx.filters)), ctx.life, ctx.trim, ctx.shift, ctx.whole, ctx.ignore, (name, str(x.agg), ", ".join(x.pers)), ctx.window,
                 ctx.keep, anchor=self.moved(ctx.anchor), cut=ctx.cut, still=ctx.still, version=ctx.version)
        _, under = self.inner(i)                   # refused now, with the reason, if `of` does not go in this context
        cap = self.model.modifiers[ctx.trim[0]] if ctx.trim else None
        if cap and cap.kind == "cap" and not any(j.trim and j.trim[0] == cap.name for j in under.insts):    # as a base measure (_base): nothing in its formula is capped
            self.notes.append(Note("CAP_OTHER_MEASURE", f"{name}: not changed by {cap.name}, which caps {cap.measure} only"))
            i = replace(i, trim=None)
        i = self._windows_inside(i, under)
        i = self._days_split(i, under)
        if ctx.pool and ctx.shift in ctx.pool:     # a side of a comparison: the trims written in its formula read the other side's scores too
            paired = replace(i, pool=tuple(x for x in ctx.pool if x != ctx.shift))
            if any((j.trim and j.trim[1].pool) or j.pool for j in self.inner(paired)[1].insts):
                i = paired
        return exp.column(exp.to_identifier(self.alias(i), quoted=True))

    def _windows_inside(self, i: Inst, under: Resolver) -> Inst:
        """The instance with where the windows over dates written in its formula end (SEMANTICS section 5): per a calendar grain at each
        group's own period (`rolling`: DAX's AVERAGEX over the dates of a measure with DATESINPERIOD), else on the answer row's last
        day, as one on the measure itself (`framed`)."""
        grains = [per for per in self.model.measures[i.measure].pers if self.model.calendar.unit(per)]
        own = under if i.window is None else self.inner(replace(i, window=None))[1] if grains else None
        if own is None or not any(j.over_dates for j in own.insts):
            return i
        if not grains:
            return replace(i, framed=True) if any(j.windowed for j in own.insts) else replace(i, rolling=True)
        name, per = i.measure, ", ".join(grains)
        if i.window is not None:
            raise Conflict(f"{name}@{window_name(i.window)}: the windows in the formula of {name} end at each {per} it goes over, already inside "
                           f"another window: which {per}s a second one takes is not built; choose them by `period` or the keys of `by`")
        return replace(i, rolling=True)

    def _days_split(self, i: Inst, under: Resolver) -> Inst:
        """The shift of a nested measure per a period that the shift cuts or merges (dates.splits) over a state or a window that ends at each
        of its groups' periods: they are read on days of the answer's calendar, and the groups are the periods before the shift. Per day they are counted
        without the shift, and each day is moved to its row (`own_days`); else, and under a trim (ranked in the row) or a life window, refused."""
        grains = [per for per in self.model.measures[i.measure].pers if self.model.calendar.unit(per) and i.shift is not None and splits(per, i.shift)]
        if not grains or i.shift is None or not (i.rolling or self._under(under, lambda j: self.model.measures[j.measure].on in STATES)):
            return i
        if "day" in grains and i.life is None and i.trim is None and i.window is None and i.cut is None and not self._under(under, lambda j: j.trim is not None or j.life is not None):
            return replace(i, own_days=True)
        name, per = i.measure, ", ".join(grains)
        what = f"the windows in the formula of {name} end at each {per} it goes over" if i.rolling else f"{name} goes over the {per}s of a level read on days"
        raise Conflict(f"{name}@{shift_name(i.shift)}: {what}, and a shift by {i.shift.unit}s cuts or merges {per}s (28 to 31 January all "
                       f"move to 28 February): built per day only, without a trim, a cut or a life window; previous({name}) by {i.shift.unit} reads the {i.shift.unit} before, and a shift by whole weeks keeps days and weeks")

    def _under(self, under: Resolver, holds: Callable[[Inst], bool]) -> bool:
        """Whether something holds of an instance the resolver read, or of one under a nested measure."""
        return any(holds(j) or (self.model.measures[j.measure].nested and self._under(under.inner(j)[1], holds)) for j in under.insts)

    def inner(self, i: Inst) -> tuple[exp.Expr, Resolver]:
        """What a nested measure over a formula counts per group: `of` in the instance's context, and its resolver."""
        x = self.model.measures[i.measure]
        r = Resolver(self.model, self.guards, self.period)
        return r.ref(str(x.of), replace(context(i, x.pers), split=x.name if x.split else None)), r


def cohorts_inside(model: Model, name: str) -> bool:
    """Whether the groups of a nested measure are cohorts: a cohort key in its `per` (the average cohort), or in that of
    the nested measure straight in its `of`. Such a measure by a step of life counts the cohorts that have lived the
    step, each judged in its inner statement, not the row's cohorts together."""
    x = model.measures[name]
    if not x.nested:
        return False
    if any(cohort_grain(per) for per in x.pers):
        return True
    of = parse_reference(str(x.of), frozenset(model.measures))
    return of is not None and cohorts_inside(model, of.name)


__all__ = [
    "AVERAGE_PARTS", "GUARDED", "Inst", "Moment", "Resolver", "_Ctx", "_plain", "_show", "_union", "average_part", "cohorts_inside", "context",
]
