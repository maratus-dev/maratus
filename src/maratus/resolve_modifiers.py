"""The modifiers of a reference (`@paid`, `@D7`, `@shift(-1, month)`, `@by(...)`) applied to a context, each checked."""
from __future__ import annotations

from .errors import Conflict, QueryError, UnknownModifier, _suggest
from .misread import dimension_as_modifier
from .model import (
    SAME,
    UNIT_OF,
    UNSHIFTED,
    Life,
    LikeAll,
    Measure,
    Shift,
    Unit,
    anchor_of,
    check_scope,
    cut_and,
    cut_names,
    date_cut,
    each_of,
    life_name,
    life_window,
    like_of,
    no_unit,
    period_length,
    period_shift,
    scope,
    shift_name,
    time_shift,
    time_window,
    window_name,
)
from .model.refs import version_of
from .modifier_forms import right_form
from .renamed import old_modifier
from .resolve_inst import Inst, _Ctx, _meet, _union
from .resolve_state import ResolverState


def _no_life_for_event(x: Measure, life: Life | None) -> None:
    if life is not None and not x.life:
        raise Conflict(f"{x.name}@{life_name(life)}: {x.name} is counted by the date of the event (life: false); a life window does not apply to it")


class Modifiers(ResolverState):
    """The modifiers of a reference applied to its context."""

    def _apply(self, name: str, mods: list[str], ctx: _Ctx) -> _Ctx:
        filters, life, trim, shift, pending = set(ctx.filters), ctx.life, ctx.trim, ctx.shift, None
        whole, ignore, dates, keep, anchor, cut, like, version = (ctx.whole, ctx.ignore, ctx.window, ctx.keep, ctx.anchor, ctx.cut, ctx.like,
                                                                   ctx.version)
        for t in mods:
            if (lk := like_of(t)) is not None:
                if lk is True:
                    raise Conflict(f"{name}@{t}: names no other period: write it beside @delta(n, unit) or @relative_change(n, unit), whose period it "
                                   f"takes ({name}@{t}@relative_change(-1, month)), or name one (@{SAME}(-1, month))")
                other_like: Shift | LikeAll
                if isinstance(lk, LikeAll):
                    other_like = lk
                else:
                    n, word = lk
                    moved_like = self._period_shift(name, f"shift({n}, period)") if word == "period" else Shift(n, UNIT_OF[word])
                    assert moved_like is not None
                    if word != "period":
                        self._unit(name, t, moved_like.unit, True)
                    other_like = moved_like
                if like is not None and like != other_like:
                    if isinstance(like, LikeAll) or isinstance(other_like, LikeAll):
                        raise Conflict(f"{name}@{t}: the measure is already like-for-like; give @{SAME} once")
                    assert isinstance(like, Shift) and isinstance(other_like, Shift)
                    raise Conflict(f"{name}@{t}: the measure is already like-for-like with {like.n} {like.unit}s away")
                like = other_like
                continue
            if (read := version_of(t)) is not None:
                if version is not None and version != read:
                    raise Conflict(f"{name}@{t}: the measure already reads the {version} version of each record")
                version = read
                continue
            if (a := anchor_of(t)) is not None:
                anchor = self._anchor(name, t, a, anchor)
                continue
            if (event := each_of(t)) is not None:
                anchor = self._each(name, event, anchor)
                continue
            try:
                days = date_cut(t, self.model.read_to or self.model.default_as_of(), self.model.calendar)
            except ValueError as e:
                raise QueryError(f"{name}@{e}") from e
            if days:
                cut = cut_and(cut, days)
                if cut.first and cut.last and cut.first > cut.last:
                    raise Conflict(f"{name}@{t}: {' and '.join(cut_names(cut))} keep no day")
                continue
            w = time_window(t)
            if w:
                self._unit(name, t, w.unit, w.kind == "last")
                if ctx.still:          # the window left out: its rows are those of the measure
                    continue
                if dates is not None and dates != w:
                    raise Conflict(f"{name}@{t}: the measure is already inside another window, {window_name(dates)}")
                dates = w
                continue
            try:
                scoped = scope(t)
            except ValueError as e:
                raise QueryError(f"{name}@{e}") from e
            if scoped:
                if why := check_scope(*scoped, self.model.dimensions, [*self.model.own_keys, *self.model.calendar.keys], self.model.axes):
                    raise QueryError(f"{name}@{why}")
                if scoped[0] == "total":
                    whole = _union(whole, scoped[1])
                elif scoped[0] == "by":
                    keep = _meet(keep, scoped[1])
                else:
                    ignore = _union(ignore, scoped[1])
                continue
            moved = time_shift(t) or self._period_shift(name, t)
            if moved:
                self._unit(name, t, moved.unit, True)
                if moved.whole and moved.unit == "day":
                    raise Conflict(f"{name}@{t}: a day is whole already: shift({moved.n}, day) reads the same days")
                if shift is not None and shift != moved:
                    raise Conflict(f"{name}@{t}: the measure is already shifted by {shift_name(shift)}")
                shift = moved
                continue
            try:
                window = life_window(t, self.model.elapses)
            except ValueError as e:
                raise QueryError(f"{name}@{e}") from e
            if window:
                if life is not None and life != window:
                    raise Conflict(f"{name}@{t}: the measure is already inside another life window")
                life = window
                continue
            mod = self.model.modifiers.get(t)
            if mod is None:
                hint = dimension_as_modifier(self.model, t) or old_modifier(t) or right_form(t)
                raise UnknownModifier(f"{name}@{t}: unknown modifier {t!r}{hint}", _suggest(t, {k: k for k in self.model.modifiers}))
            if mod.kind == "filter":
                filters.add(t)
            elif (trim and trim[0] != t) or (pending and pending != t):
                raise Conflict(f"{name}@{t}: the measure is already trimmed by another modifier")
            elif not trim:
                pending = t
        if shift and shift.whole and (life or dates):
            # the shift it advises is asked first: where the measure takes none either (a funnel's step, a state), that is the reason
            plain = _Ctx(frozenset(filters), life, trim, Shift(shift.n, shift.unit), whole, ignore, dates, keep, anchor, cut, ctx.still, None, like, version, ctx.periods)
            type(self)(self.model, self.guards, self.period, self.request)._ref(name, [pending] if pending else [], plain, ())
            raise Conflict(f"{name}@{shift_name(shift)}: whole periods with {'a life window' if life else 'a window over dates'} "
                           f"({life_name(life) if life else window_name(dates) if dates else ''}) are not built; shift({shift.n}, {shift.unit}) "
                           f"moves the days read as they are")
        if pending:      # the ranking measure lives in the context of this reference: same filters, same life window
            by = str(self.model.modifiers[pending].measure)
            _no_life_for_event(self.model.measures[by], life)
            mod = self.model.modifiers[pending]
            ranked = self.model.facts[str(self.model.measures[by].fact)].versions if self.model.measures[by].fact else None
            chosen = version if ranked is not None and version != ranked.default else None      # the version its fact reads anyway names none (_base)
            # in a comparison, a quantile's threshold is read over both sides' scores (not `drop_largest`, a number of entities, nor per a dimension)
            pool = tuple(x for x in ctx.pool if x != shift) if ctx.pool and shift in ctx.pool and mod.drop_largest is None and mod.per is None else ()
            trim = (pending, Inst(by, tuple(sorted(filters)), life, None, shift, whole, ignore, keep=keep, cut=cut, pool=pool, like=like, version=chosen))
        return _Ctx(frozenset(filters), life, trim, shift, whole, ignore, dates, keep, anchor, cut, ctx.still, ctx.pool, like, version, ctx.periods)

    def _period_shift(self, name: str, mod: str) -> Shift | None:
        """shift(n, period) as the shift it is for the request's `period`: n times its length, in months when it is whole
        months, else in days; None for another modifier. Refused without `period`."""
        n = period_shift(mod)
        if n is None:
            return None
        if self.period is None:
            raise QueryError(f"{name}@{mod}: a shift by the length of `period` needs the request's `period`; "
                             f"without one, shift by a unit (shift({n}, month))")
        one = period_length(self.period)
        return Shift(n * one.n, one.unit)

    def moved(self, anchor: str | None) -> str | None:
        """The anchor an instance's lives start on when it is not the request's (None when it is, or none is named)."""
        ent = self.model.entity
        if anchor is None or ent is None:
            return None
        if each := each_of(anchor):
            return anchor if each != ent.each else None
        return anchor if ent.each is not None or ent.anchors[anchor] != ent.anchor else None

    def _anchor(self, name: str, mod: str, anchor: str, before: str | None) -> str:
        """The anchor of @anchor(name), checked: one of entity.anchors, and not another one than the context's."""
        ent = self.model.entity
        if ent is None or anchor not in ent.anchors:
            names = {a: a for a in ent.anchors} if ent else {}
            raise QueryError(f"{name}@{mod}: " + (f"expected one of the anchors {', '.join(names)}" if names else
                                                  "the model names no other anchor (entity.anchors)"), _suggest(anchor, names))
        if before is not None and before != anchor:
            raise Conflict(f"{name}@{mod}: the measure already counts from another anchor, {before}")
        return anchor

    def _each(self, name: str, event: str, before: str | None) -> str:
        """The start of @each(measure), checked: a count measure of the entity's events (each.py), the only start named."""
        from .each import event_of  # it resolves the measure: imported when used
        event_of(self.model, event)
        if before is not None and before != f"each({event})":
            raise Conflict(f"{name}@each({event}): the measure already counts from another anchor, {before}")
        return f"each({event})"

    def _unit(self, name: str, mod: str, unit: Unit | None, moved: bool) -> None:
        """Refuse a unit of a calendar the model has not (fiscal_quarter without a fiscal year), and a shift or last(n, unit)
        by retail months or quarters, whose weeks differ (not built: by retail_year, the same week of last year)."""
        if unit is not None and self.model.calendar.unit(unit) is None:
            raise QueryError(f"{name}@{mod}: {no_unit(unit)}")
        if moved and unit in UNSHIFTED:
            raise Conflict(f"{name}@{mod}: a shift or a window of the last n {unit.removeprefix('retail_')}s of a retail calendar is not built "
                           f"(they have 4 or 5 weeks, 13 or 14): shift by retail_year (the same week of last year) or by weeks, "
                           f"to_date({unit}), or previous() in a formula")
