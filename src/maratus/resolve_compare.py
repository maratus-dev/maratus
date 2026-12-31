"""Shares and comparisons in a reference: `@share(X)`, `@delta(n, unit)`, `@relative_change(n, unit)`, each the measure resolved twice."""
from __future__ import annotations

from dataclasses import replace
from typing import assert_never

from sqlglot import exp

from .errors import Conflict, QueryError, UnknownModifier, _suggest
from .labels import is_label
from .model import (
    SAME,
    SHARE,
    UNIT_OF,
    Compare,
    Shift,
    check_scope,
    compare_args,
    compare_of,
    is_share,
    like_of,
    period_length,
    scope_name,
    share_arg,
    time_shift,
)
from .model.refs import built_in, inverse_said, share_dims
from .notes import Note
from .renamed import modifier_now, old_modifier
from .request import is_flag
from .resolve_inst import _Ctx
from .resolve_modifiers import Modifiers


def _compare_expr(kind: Compare, now: exp.Expr, then: exp.Expr) -> exp.Expr:
    """m - then (@delta), or that difference over then (@relative_change), empty where then is 0 or empty."""
    delta = exp.Sub(this=now, expression=then)
    match kind:
        case "delta":
            return exp.Paren(this=delta)
        case "relative_change":
            return exp.Paren(this=exp.Div(this=exp.Paren(this=delta), expression=exp.Nullif(this=then.copy(), expression=exp.Literal.number(0))))
        case _:
            assert_never(kind)


class Comparisons(Modifiers):
    """A share or a comparison in a reference."""

    def _comparison(self, name: str, mods: list[str], marks: list[str], ctx: _Ctx, stack: tuple[str, ...], raw: bool) -> exp.Expr:
        """A share or a comparison in a reference, anywhere among the other modifiers."""
        word = f"{name}@{'@'.join(mods)}"
        shares = [m for m in marks if is_share(m)]
        if len(marks) > 1:
            if len(shares) == len(marks):
                raise Conflict(f"{word}: @{SHARE} must appear once")
            raise Conflict(f"{word}: one share or one comparison (@delta, @relative_change) in a reference, not two; write a formula of the measures they compare")
        self._a_number(name, mods)
        if shares:
            return self._share(name, mods, shares[0], ctx, stack, raw)
        args = compare_args(marks[0])
        assert args is not None
        return self._compare(name, mods, marks[0], args, ctx, stack, raw)

    def _share(self, name: str, mods: list[str], tok: str, ctx: _Ctx, stack: tuple[str, ...], raw: bool) -> exp.Expr:
        """m@A…@share(X), X a modifier: the measure with X over the measure without it; m@A…@share(country): the measure over its total over
        the countries of the answer, m@A… / m@A…@total(country)."""
        word = f"{name}@{'@'.join(mods)}"
        try:
            arg = share_arg(tok)
        except ValueError as e:
            raise QueryError(f"{name}@{tok}: {e}") from e
        assert arg is not None
        if is_share(arg) or compare_of(arg):
            raise Conflict(f"{word}: @{tok}: share names an ordinary modifier, not another share or a comparison")
        if built_in(arg) and arg in self.model.dimensions:       # `total`, `D7`: a dimension may have the name of a built-in modifier
            raise Conflict(f"{word}: @{tok}: {arg} is a modifier and a dimension of the model; write the formula of the one meant "
                           f"({name}@{arg} / {name}, or {name} / {name}@total({arg}))")
        now = modifier_now(arg)
        if why := inverse_said(now or arg, self.request[0] if self.request else ()):
            raise Conflict(f"{word}: {why}" + (f" (`@{arg.split('(')[0]}` is now `@total`)" if now else ""))
        i = mods.index(tok)
        others = [*mods[:i], *mods[i + 1:]]
        dims = share_dims(arg, self.model.modifiers)
        if dims is not None:
            self._dimensions(name, tok, dims)
            numerator, denominator = others, [*others, scope_name("total", dims)]
        elif arg in others:
            numerator, denominator = others, list(others)
            denominator.remove(arg)
        else:
            numerator, denominator = [*others, arg], others
        if self._apply(name, numerator, ctx) == self._apply(name, denominator, ctx):
            self.notes.append(Note("SHARE_ALWAYS_ONE", f"{word}: always 1, because the context already has @{arg if dims is None else denominator[-1]}"))
        elif dims is not None:
            self.shares.setdefault(word, dims)
        part, whole = self._ref(name, numerator, ctx, stack, raw), self._ref(name, denominator, ctx, stack, raw)
        return exp.Paren(this=exp.Div(this=part, expression=exp.Nullif(this=whole, expression=exp.Literal.number(0))))

    def _dimensions(self, name: str, tok: str, dims: tuple[str, ...]) -> None:
        """Refuse a share of what is neither a modifier nor a dimension (an old word of a modifier with its new one)."""
        known = [*self.model.own_keys, *self.model.calendar.keys]
        if check_scope("total", dims, self.model.dimensions, known, self.model.axes) is None:
            return
        wrong = next(d for d in dims if check_scope("total", (d,), self.model.dimensions, known, self.model.axes))
        hint = "; it names one modifier, or dimensions only" if len(dims) > 1 and (wrong in self.model.modifiers or built_in(wrong)) else ""
        raise UnknownModifier(f"{name}@{tok}: {wrong} is no modifier and no dimension of the model{hint}{old_modifier(tok)}" if not hint else
                              f"{name}@{tok}: {wrong} is a modifier{hint}",
                              None if hint else _suggest(wrong, {k: k for k in (*self.model.modifiers, *self.model.dimensions)}))

    def _compare(self, name: str, mods: list[str], tok: str, args: tuple[Compare, int, str], ctx: _Ctx,
                 stack: tuple[str, ...], raw: bool) -> exp.Expr:
        """m@A…@delta(n, unit): m@A… - m@A…@shift(n, unit), the difference from the shifted measure (Looker's difference, Rill's delta);
        @relative_change(n, unit): that difference over the shifted measure, a fraction (Looker's relative_change, Power BI's % change), empty where
        the shifted measure is 0 or empty. In any order of the other modifiers."""
        kind, n, unit_word = args
        word = f"{name}@{'@'.join(mods)}"
        shift = self._named_shift(name, word, tok, n, unit_word)
        shift_mod = f"shift({n}, {unit_word})"
        i = mods.index(tok)
        others = [*mods[:i], *mods[i + 1:]]
        if whole := next((m for m in others if (s := time_shift(m)) is not None and s.whole), None):
            raise Conflict(f"{word}: @{tok} compares the same days of two periods, and {whole} reads whole periods; "
                           f"write the formula ({name} - {name}@{whole})")
        if bare := [m for m in others if like_of(m) is True]:
            if len(bare) > 1:
                raise Conflict(f"{word}: @{SAME} appears once")
            others = [m for m in others if m not in bare]
            ctx = replace(ctx, like=shift)
        side1, side0 = self._apply(name, [*others, shift_mod], ctx), self._apply(name, others, ctx)
        if side1 == side0:
            self.notes.append(Note("COMPARE_SAME", f"{word}: always 0, because the context already has {shift_mod}"))
        # a trim's (cap's) threshold read over both sides' scores (Wang and Burke's pooled threshold; SEMANTICS 6), so that
        # the two sides are cut at the same value and a comparison of two draws of one population is not moved by it
        ctx = replace(ctx, pool=(side0.shift, side1.shift)) if side0.shift != side1.shift else ctx
        # both sides read their rows up to as_of, as every measure does (the shifted one its moved rows): the same days compared
        now = self._ref(name, others, ctx, stack, raw)
        then = self._ref(name, [*others, shift_mod], ctx, stack, raw)
        if side1 != side0:
            self.compares.setdefault(word, then)
        return _compare_expr(kind, now, then)

    def _named_shift(self, name: str, word: str, mod: str, n: int, unit_word: str) -> Shift:
        """The shift delta(n, unit) / relative_change(n, unit) compares with: shift(n, unit) or n lengths of `period`."""
        if unit_word == "period":
            if self.period is None:
                raise QueryError(f"{name}@{mod}: a shift by the length of `period` needs the request's `period`; "
                                 f"without one, shift by a unit (shift({n}, month))")
            one = period_length(self.period)
            return Shift(n * one.n, one.unit)
        unit = UNIT_OF[unit_word]
        self._unit(name, mod, unit, True)
        return Shift(n, unit)

    def _a_number(self, name: str, mods: list[str]) -> None:
        """A share and a comparison divide and subtract: refused on a flag, a formula whose value is true or false."""
        if is_label(self.model, name):
            raise Conflict(f"{name}@{'@'.join(mods)}: {name} is text, and a share or a comparison needs a number; put it on the measures "
                           f"its CASE reads")
        if is_flag(self.model, name):
            mark = next((m for m in mods if is_share(m) or compare_of(m)), mods[-1])
            raise Conflict(f"{name}@{'@'.join(mods)}: {name} is a flag, true or false, and @{mark} needs a number; "
                           f"put @{mark} on the measures its formula compares")
