"""A base measure in a context made an instance: what a funnel, a state, a stock or like-for-like refuse, and the trim that applies."""
from __future__ import annotations

from dataclasses import replace
from typing import assert_never

from sqlglot import exp

from .errors import Conflict
from .grains import refuse_context
from .model import ADDITIVE, FIXED, SAME, STATES, Fact, LikeAll, Measure, Shift, before_anchor, each_of, life_name, window_name
from .notes import Note
from .resolve_inst import Inst, _Ctx, _meet, _union
from .resolve_modifiers import Modifiers, _no_life_for_event


class BaseMeasures(Modifiers):
    """A base measure in its context."""

    def _base(self, name: str, ctx: _Ctx, per: tuple[str, str, str] | None = None) -> exp.Expr:
        x = self.model.measures[name]
        fact = self.model.facts[str(x.fact)]
        if fact.unlinked == "whole" and self.request is not None:     # a calendar: a breakdown or a filter it cannot reach does not cut it
            def far(dims: tuple[str, ...]) -> tuple[str, ...]:
                return tuple(d for d in dims if d in self.model.dimensions and not self.model.reachable(fact, self.model.dimensions[d]))
            ctx = replace(ctx, whole=_union(ctx.whole, far(self.request[0])), ignore=_union(ctx.ignore, far(self.request[1])))
        if x.funnel and (ctx.life or ctx.trim or ctx.shift or ctx.window or ctx.cut):
            raise Conflict(f"{name}: a funnel's step takes filters, @total, @by, @ignore and @share(dimension); not a life window, a trim, a shift, "
                             f"a window over dates, @before or @after (yet)")
        _no_life_for_event(x, ctx.life)
        if ctx.like is not None:
            self._like_ok(name, x, fact, ctx)
        if not fact.date and (ctx.life or ctx.shift or ctx.window or ctx.cut):
            raise Conflict(f"{name}: {fact.name} has no date; a life window, a shift, a window over dates, @before and @after "
                           f"read the date of a row, and its rows are on no day")
        refuse_context(self.model, name, fact, ctx)
        if (event := each_of(ctx.anchor or "")) and (ctx.life is None or not fact.entity or x.on in STATES):
            raise Conflict(f"{name}@each({event}): " + (
                f"{fact.name} has no entity, so none of its rows lies in a window around an event of one" if not fact.entity else
                f"a state (read: {x.on}) is read on days, and a window around each event counts rows by their dates; count its starts or its ends" if x.on in STATES else
                f"counts the rows in a window around each event; say which with a life window (@each({event})@life(-7, -1): the 7 days before each)"))
        if ctx.life is not None and ctx.life.hours is not None and (not fact.entity or x.on in STATES):
            raise Conflict(f"{name}@{life_name(ctx.life)}: a window in hours counts an entity's rows by their time around its anchor's, and "
                           + (f"{fact.name} has no entity" if not fact.entity else
                              f"{name} is a state, read on whole days (read: {x.on}); count its starts or its ends (read: ended), or take a window in days"))
        if ctx.life is not None and before_anchor(ctx.life) and (not fact.entity or x.on in STATES):
            raise Conflict(f"{name}@{life_name(ctx.life)}: a window before the anchor day counts an entity's rows on the days before its "
                           + (f"anchor, and {fact.name} has no entity" if not fact.entity else
                              "anchor; a state read on those days is not built (its rows hold on days of life from 0)"))
        if x.on in STATES and ctx.life and (ctx.shift or ctx.window or not fact.entity):
            raise Conflict(f"{name}@{life_name(ctx.life)}: a state in a life window is read on days of each entity's life; "
                           + (f"{fact.name} has no entity, so no days of life" if not fact.entity else
                              f"a {'shift' if ctx.shift else 'window over dates'} does not move them (not built)"))
        if x.on in STATES and ctx.trim and ctx.window:
            raise Conflict(f"{name}@{window_name(ctx.window)}: a trim or a cap of a state in a window over dates is not built")
        if x.on in STATES and ctx.cut:
            raise Conflict(f"{name}: a state (read: {x.on}); @before or @after on such a measure is not built yet")
        if x.on in STATES and ctx.window and (ctx.shift or x.on not in ("each_day", "touching", "duration") or x.on == "duration" and x.agg != "sum" or (x.on == "touching" and x.agg not in ("count_distinct", "min", "max"))):
            raise Conflict(f"{name}@{window_name(ctx.window)}: a window adds up a state's days; it takes a measure read on days, or on any day "
                           f"with count_distinct, min or max (each row once however many days it holds), and no shift"
                           + ("" if x.on in ("each_day", "touching") else f"; the {x.agg} of read: duration is not that of its days" if x.on == "duration" else f"; {name} is read on one day (read: {x.on}), a window does not choose another"))
        if x.kind == "stock" and x.on is None and x.agg in ADDITIVE and ctx.window and (fact.grain or "day") not in ctx.periods:
            raise Conflict(f"{name}@{window_name(ctx.window)}: a window adds up a stock's days; {name} is a stock (kind: stock, a level on each day), "
                           f"and its {x.agg} over the window's days would add up each day's level; it takes a flow, a stock read with avg, min, "
                           f"max or count_distinct, or a nested measure over the levels of its {fact.grain or 'day'}s, {{agg: avg, of: {name}, per: {fact.grain or 'day'}}}")
        if ctx.version is not None and (fact.versions is None or ctx.version == fact.versions.default):     # none to choose, or the one it reads
            if fact.versions is None and (said := Note("VERSION_NOT_KEPT", f"{name}: not changed by @version({ctx.version}): {fact.name} declares no "
                                                                          f"`versions`, each of its records is one")) not in self.notes:
                self.notes.append(said)
            ctx = replace(ctx, version=None)
        cap = self.model.modifiers[ctx.trim[0]] if ctx.trim else None
        if cap and cap.kind == "cap" and name != cap.measure:      # a cap changes the values of its measure only; nobody is left out
            self.notes.append(Note("CAP_OTHER_MEASURE", f"{name}: not changed by {cap.name}, which caps {cap.measure} only"))
            ctx = replace(ctx, trim=None)
        trim = ctx.trim if ctx.trim and (why := self.unranked(fact, ctx.trim[0])) is None else None
        if ctx.trim and trim is None:          # trimming leaves out entities (values of `per`); a fact without them is taken whole
            self.notes.append(Note("NOT_TRIMMED", f"{name}: not trimmed by {ctx.trim[0]}, because {fact.name} {why}"))
        if trim and (ctx.whole or ctx.ignore or ctx.window or ctx.keep is not None):   # outliers are ranked in the rows the measure is counted in:
            rank = trim[1]                                     # with a window, in the days of each row's window
            if ctx.window:
                _state_ranks_in_window(self.model.measures[rank.measure], f"{name}@{trim[0]}@{window_name(ctx.window)}", rank.shift)
            trim = (trim[0], replace(rank, whole=_union(rank.whole, ctx.whole), ignore=_union(rank.ignore, ctx.ignore), window=ctx.window,
                                     keep=_meet(rank.keep, ctx.keep)))
        alias = self.alias(Inst(name, tuple(sorted(ctx.filters)), ctx.life, trim, ctx.shift, ctx.whole, ctx.ignore, per, ctx.window, ctx.keep,
                                self.moved(ctx.anchor), ctx.cut, like=ctx.like, version=ctx.version))
        return exp.column(exp.to_identifier(alias, quoted=True))

    def _like_ok(self, name: str, x: Measure, fact: Fact, ctx: _Ctx) -> None:
        """@same_entities counts the rows of the entities present in both periods (or in every period of the answer, all): refused
        where that is not defined (no entity, no date) or not built."""
        assert ctx.like is not None
        every = isinstance(ctx.like, LikeAll)
        like = ctx.like
        if isinstance(like, LikeAll):
            word = f"{name}@{SAME}(all)"
        else:
            word = f"{name}@{SAME}({like.n}, {like.unit})"
        if not fact.entity or self.model.entity is None:
            raise Conflict(f"{word}: {fact.name} has no entity, so no entity is present in two periods (like-for-like counts entities)")
        if not fact.date:
            raise Conflict(f"{word}: {fact.name} has no date; the periods are read from the date of a row")
        if fact.interval or x.on in STATES:
            raise Conflict(f"{word}: a measure of a fact of intervals or a state is not built (an entity is present in a period by a row of a fact on a date in it)")
        if ctx.life or ctx.window or ctx.anchor or x.funnel or x.nested or x.of:
            raise Conflict(f"{word}: a life window, a window over dates, an anchor, a funnel's step and a nested measure are not built with it "
                           f"(the entities present in both periods are read from the fact's rows on dates)")
        if not every and ctx.shift and ctx.shift.whole:
            raise Conflict(f"{word}: parallel(n, unit) reads whole periods, and the entities present in both periods are read on the same days of the two; "
                           f"not built: use shift({ctx.shift.n}, {ctx.shift.unit})")
        state = self.model.entity.present
        present = f"a row of {state} in force on a day of " if state else f"rows of {fact.name} in "
        if every:
            text = (f"{word}: counts the rows of the entities that have {present}every period of the answer (the cell of the date key, or the whole period "
                    f"without one); an entity with rows in some periods only is left out of every row (who was present does not depend on the filters); "
                    f"how many are left out is counted when the answer is run")
        else:
            assert isinstance(like, Shift)
            away = f"{abs(like.n)} {like.unit}{'s' if abs(like.n) != 1 else ''} {'back' if like.n < 0 else 'ahead'}"
            text = (f"{word}: counts the rows of the entities that have {present}both the row's period and the period {away}; an entity with rows "
                    f"in one of them only is left out of both sides (who was present does not depend on the filters); how many are left out is "
                    f"counted when the answer is run")
        note = Note("SAME_ENTITIES", text)
        if note not in self.notes:
            self.notes.append(note)

    def unranked(self, fact: Fact, mod: str) -> str | None:
        """Why the rows of a fact cannot be trimmed by a modifier (none of its rows has what it ranks), or None."""
        per = self.model.modifiers[mod].per
        if per is None:
            return None if fact.entity else "has no entity"
        dim = self.model.dimensions[per]
        if not self.model.reachable(fact, dim):
            return f"has no link to {per}"
        return f"has several values of {per} per row (through a bridge)" if self.model.many(fact, dim) else None


def _state_ranks_in_window(by: Measure, ref: str, shift: Shift | None) -> None:
    """A trim by a state, in a window over dates: the state is read on the window's days, as on a row's days. Read `closing`,
    on the window's last day; `each_day` and `average`, over its days, but not shifted by months (each day moved by a month
    would count a month's last day several times). Refused: `opening` and `touching` (not built)."""
    match by.on:
        case "opening" | "touching":
            raise Conflict(f"{ref}: a trim by a state read `{by.on}` ({by.name}) in a window over dates is not built; a state read `closing` "
                           f"ranks on the window's last day, one read on `each_day` or `average` over the window's days")
        case "each_day" | "average" | "duration":
            if shift and shift.unit not in FIXED:
                raise Conflict(f"{ref}: a trim by a state read over days ({by.name}, read: {by.on}) in a window shifted by {shift.unit}s is not "
                               f"built; shift by days or weeks, or rank by a state read `closing`")
        case "closing" | "started" | "ended" | None:
            pass
        case never:
            assert_never(never)
