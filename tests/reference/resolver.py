"""A reference of a request (`arpu@D7@no_whales`) read into instances of base measures, `lived` written out (SEMANTICS section 3)."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace

from maratus.model import Model

from .calendars import relative
from .coverage import refuse_days
from .nodes import cohort_key, deep, merged, met, over_dates, own_days, per_grains, reads_states, split_by, steps_of
from .request_words import is_flag
from .splits import split_of
from .trim_rules import ranks_rows
from .vocabulary import (
    ANCHOR,
    CLOCKS,
    COMPARE,
    CUT,
    EACH,
    FIXED,
    GRAINS,
    LAST,
    LIFE,
    LIFE_RANGE,
    LIFECYCLE,
    PARALLEL,
    PARTS,
    PERIOD_SHIFT,
    SCOPE,
    SHIFT,
    STAGE,
    STATES,
    TO_DATE,
    UNSHIFTED,
    Ctx,
    Inst,
    Refused,
    _comparison,
    _named_compare,
    _share_arg,
    day_reached,
    life_of,
    scan_refs,
)

VERSION = re.compile(r"version\((last|first|previous)\)", re.IGNORECASE)
LIVED_CALL = re.compile(r"(?<![\w.])lived\s*\(", re.IGNORECASE)
NON_WINDOW = ("shift", "parallel", "anchor", "each", "before", "after", "same_entities", "version", "delta", "relative_change", "share", "total", "by", "ignore",
              "last", "to_date")


def life_window_mod(mod: str) -> tuple[int, str] | None:
    """(the day of life the cohort must have reached, the modifier as written) of a life-window modifier, None for another."""
    lm, lr = LIFE.fullmatch(mod), LIFE_RANGE.fullmatch(mod)
    if lm:
        if lm[3] and lm[1].upper() != "DAY":
            return None
        w = life_of(lm)
    elif lr and not lr[3]:
        first, last = int(lr[1]), int(lr[2])
        if first > last:
            return None
        w = (first, last)
    else:
        return None
    return day_reached(w), mod


def lived_formula(text: str, measures) -> str:
    """lived(x, w) written out as w read with the life window of x (the longest one x's references name) over w read
    without life windows: the share of the row's cohort, counted by w, that lived the window of x. The other modifiers
    of x are not read."""
    out, last, at = [], 0, 0
    while (m := LIVED_CALL.search(text, at)) is not None:
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        if depth:
            raise Refused("lived(...): the parentheses are not closed")
        args, d, start = [], 0, m.end()
        for k in range(m.end(), i - 1):
            c = text[k]
            if c == "(":
                d += 1
            elif c == ")":
                d -= 1
            elif c == "," and d == 0:
                args.append(text[start:k])
                start = k + 1
        args.append(text[start:i - 1])
        if len(args) != 2:
            raise Refused("lived(...): expected lived(x, w)")
        x, expr = args
        wins = []
        for _, _, name, mods in scan_refs(x, measures):
            for mod in mods:
                if (win := life_window_mod(mod)) is not None:
                    wins.append(win)
                elif mod.split("(")[0].lower() in NON_WINDOW:
                    raise Refused(f"lived(x, w): x carries the modifier {mod}: lived reads only the life windows of x")
        if not wins:
            raise Refused("lived(x, w): x names no measure with a life window")
        refs_w = scan_refs(expr, measures)
        if not refs_w:
            raise Refused("lived(x, w): w names no measure")
        chosen: str | None = max(wins)[1]

        def rewrite(expr: str, refs_w: list, win: str | None) -> str:
            pieces, last_c = [], 0
            for a, b, name, mods in refs_w:
                pieces.append(expr[last_c:a])
                new, had = [], False
                for mod in mods:
                    if life_window_mod(mod) is not None:
                        had = True
                        if win is not None:
                            new.append(win)
                        continue
                    new.append(mod)
                if win is not None and not had:
                    new.append(win)
                pieces.append("@".join([name, *new]))
                last_c = b
            pieces.append(expr[last_c:])
            return "".join(pieces)
        out.append(text[last:m.start()])
        out.append(f"({rewrite(expr, refs_w, chosen)} / nullif({rewrite(expr, refs_w, None)}, 0))")
        last = at = i
    out.append(text[last:])
    return "".join(out)


class Resolver:
    def __init__(self, model: Model, period: tuple[dt.date, dt.date] | None = None, as_of: dt.date | None = None, guards: bool = True,
                 request: tuple[list[str], list[str]] | None = None):
        self.m, self.period, self.as_of, self.guards = model, period, as_of, guards
        self.steps = steps_of(model)
        self.request = request     # the breakdown's and the filters' dimensions: a fact with `unlinked: whole` takes whole those it cannot reach

    def ref(self, text: str):
        name, *mods = text.split("@")
        if name not in self.m.measures:
            raise Refused(f"unknown measure {text}")
        return self.node(name, mods, Ctx(), ())

    def node(self, name: str, mods: list[str], ctx: Ctx, stack: tuple[str, ...], raw: bool = False):
        """`raw`: without guards, as the measures inside a guard are taken."""
        marks = [m for m in mods if _comparison(m)]
        if marks:
            if len(marks) > 1:
                raise Refused("delta, relative_change and share appear once, and only one of them in a reference")
            if is_flag(self.m, name):
                raise Refused("a share or a comparison of a flag: true or false is no number")
            tok, i = marks[0], mods.index(marks[0])
            if tok.lower() in ("share", *COMPARE):
                raise Refused("share, delta and relative_change say in brackets what they compare with")
            if (arg := _share_arg(tok)) is not None:
                if _comparison(arg):
                    raise Refused("share names an ordinary modifier")
                if re.match(r"(total|by)\s*(\(|$)", arg, re.IGNORECASE):
                    raise Refused("share(total(d)), share(by(d)): the total over the row, not its part")
                others = [*mods[:i], *mods[i + 1:]]
                if (dims := self.share_of_dimensions(arg)) is not None:      # share(country): the row over the total over the countries
                    return ("share", self.node(name, others, ctx, stack, raw), self.node(name, [*others, f"total({', '.join(dims)})"], ctx, stack, raw))
                if arg in others:
                    numerator, denominator = others, list(others)
                    denominator.remove(arg)
                else:
                    numerator, denominator = [*others, arg], others
                return ("share", self.node(name, numerator, ctx, stack, raw), self.node(name, denominator, ctx, stack, raw))
            kind, n, unit_word = _named_compare(tok)          # type: ignore[misc]
            others = [*mods[:i], *mods[i + 1:]]
            shift = f"shift({n}, {unit_word})"
            # both sides count their rows up to as_of, as every instance does: the same days
            return ("compare", kind, *self.one_threshold(self.node(name, others, ctx, stack, raw), self.node(name, [*others, shift], ctx, stack, raw)))
        ctx = self.apply(mods, ctx)
        guard = self.m.measures[name].guard
        value = self.value_node(name, ctx, stack, raw)
        if raw or guard is None or not self.guards:      # "guards": false shows the measure without its guard
            return value
        cond = [(s, e, self.node(n, ms, ctx, (), True)) for s, e, n, ms in scan_refs(guard, self.m.measures)]
        return ("guard", ("formula", guard, cond), value)

    def share_of_dimensions(self, arg: str) -> list[str] | None:
        """The names in share(country), share(country, city), when they are dimensions: one plain name that is no modifier (a model's own or a
        built-in one), or several. None: a modifier."""
        names = [n.strip() for n in arg.split(",")]
        if not all(re.fullmatch(r"[A-Za-z_]\w*", n) for n in names):
            return None
        modifier = [n in self.m.modifiers or LIFE.fullmatch(n) is not None or n.lower() in NON_WINDOW for n in names]
        if len(names) == 1 and modifier[0]:
            if names[0] in self.m.dimensions:
                raise Refused("a modifier and a dimension of one name in share")
            return None
        return names                    # what is no dimension is refused by total(...)

    def one_threshold(self, now, then):
        """The two sides of a comparison, each trim (cap) by a quantile of one reading the scores of the other's too
        (SEMANTICS section 6): the same measure resolved twice, so its instances stand in the same places. Not `drop_largest`, a
        number of entities on each side, nor a trim `per` a dimension."""
        if isinstance(now, Inst):
            if now.trim is None or then.trim is None or now.trim[1] == then.trim[1]:      # ranked by the same rows: one threshold already
                return now, then
            mod, a, b = self.m.modifiers[now.trim[0]], now.trim[1], then.trim[1]
            if mod.drop_largest is not None or mod.per is not None:
                return now, then
            return replace(now, trim=(now.trim[0], replace(a, pool=b))), replace(then, trim=(then.trim[0], replace(b, pool=a)))
        if isinstance(now, (tuple, list)):
            pairs = [self.one_threshold(a, b) for a, b in zip(now, then, strict=True)]
            return type(now)(a for a, _ in pairs), type(now)(b for _, b in pairs)
        return now, then

    def cut_day(self, text: str) -> dt.date:
        """The date of before() or after(): the one written, or the first day of a period counted back from as_of as
        `period` counts it (SEMANTICS section 3)."""
        if text[0].isdigit():
            try:
                return dt.date.fromisoformat(text)
            except ValueError:
                raise Refused("not a date") from None
        if text.lower().startswith("this day") or self.as_of is None:
            raise Refused("not a period to count back from as_of")
        return relative(text, self.as_of)[0]

    def size_node(self, name: str, ctx: Ctx):
        """The size of a group's part of a split (splits.py), in the context of the nested measure."""
        text, inside = split_of(self.m, self.m.measures[name])[4], replace(ctx, whole=None, every=False, keep=None)
        return ("formula", text, [(s, e, self.node(n, ms, inside, (name,))) for s, e, n, ms in scan_refs(text, self.m.measures)])

    def value_node(self, name: str, ctx: Ctx, stack: tuple[str, ...], raw: bool):
        x = self.m.measures[name]
        per = None
        if x.split:                        # each group's part of a ratio's change, added up over every group, the one without a value of `per` too
            ratio, own, shift, text, _ = split_of(self.m, x)
            inside = replace(ctx, whole=None, every=False, keep=None)
            parts = [(s, e, self.node(n, ms, inside, (*stack, name))) for s, e, n, ms in scan_refs(text, self.m.measures)]
            node = ("nest", (name, "sum", ", ".join(x.pers)), ctx, ("formula", text, parts))
            guard = self.m.measures[ratio].guard
            for mods in ([own, [*own, shift]] if guard and self.guards and not raw else []):         # shown where the change is
                cond = [(s, e, self.node(n, ms, self.apply(mods, ctx), (), True)) for s, e, n, ms in scan_refs(guard, self.m.measures)]
                node = ("guard", ("formula", guard, cond), node)
            return node
        if x.of is not None and (not (of := self.m.measures[x.of.split("@")[0]]).base or of.funnel or of.guard or x.per in GRAINS or x.per in self.steps or x.also
                                 or cohort_key(x.per)):
            # nested over a formula or another nested measure, per a calendar grain, a cohort key or several keys, or over a measure with a guard: `of` per group (an
            # inner answer by `per` too), then the agg. The inner answer is broken down by the kept keys and `per`: the
            # nested measure's @total and @by are done there (a key of `per` in @total still makes the groups)
            # a window over dates on it goes down to the base measures as any modifier: the groups are those of each row's window
            inner, *inner_mods = x.of.split("@")
            inside = replace(ctx, whole=None, every=False, keep=None)
            node = ("nest", (name, x.agg, ", ".join(x.pers)), ctx, self.node(inner, inner_mods, inside, (*stack, name)))
            if grains := per_grains(node):          # the windows written in the formula end at each group's period (SEMANTICS section 5)
                own = node if ctx.window is None else ("nest", node[1], replace(ctx, window=None), self.node(inner, inner_mods, replace(inside, window=None), (*stack, name)))
                if over_dates(own) and ctx.window is not None:
                    raise Refused("a window on a nested measure whose windows end at each of its groups' periods")
                if ctx.shift and any(split_by(g, ctx.shift) for g in grains) and (over_dates(own) and ctx.window is None or reads_states(self.m, own[3])):
                    if own_days(self.m, own) and ctx.window is None:       # evaluated without the shift, day by day
                        plain = self.node(inner, inner_mods, replace(inside, shift=None, parallel=False), (*stack, name))
                        if ctx.life or ctx.trim or ctx.cut or any(i.life or i.trim for i in deep(plain)):
                            raise Refused("days of a state or a window moved by a shift, with a life window or a trim")
                        return ("nest", node[1], ctx, plain)
                    raise Refused("windows that end at each group's period, or a state, shifted so that the periods are cut or merged")
            return node
        if x.of is not None:               # nested: the measure in `of` with its modifiers on top of this context
            inner, *inner_mods = x.of.split("@")
            ctx, per, name = self.apply(inner_mods, ctx), (name, x.agg, x.per), inner
            x = self.m.measures[name]
        if x.agg is not None:
            fact = self.m.facts[x.fact]
            if fact.unlinked == "whole" and self.request is not None:      # @total and @ignore of what it cannot reach
                far = [[d for d in ds if d in self.m.dimensions and not self.m.reachable(fact, self.m.dimensions[d])] for ds in self.request]
                ctx = replace(ctx, whole=merged(ctx.whole, frozenset(far[0])) if far[0] else ctx.whole, ignore=ctx.ignore | set(far[1]))
            if x.funnel and (ctx.life or ctx.trim or ctx.shift or ctx.window or ctx.cut):
                raise Refused("a funnel's step with a life window, a trim, a shift or a window")
            if not fact.date and (ctx.life or ctx.shift or ctx.window or ctx.cut):
                raise Refused("a fact without a date with a life window, a shift, a window, before or after")
            refuse_days(fact, ctx)
            if ctx.life is not None and not x.life:
                raise Refused("a life window on a measure counted by the event date")
            if ctx.anchor and EACH.fullmatch(ctx.anchor) and (not ctx.life or not fact.entity or x.on in STATES):
                raise Refused("a window around each event without a life window, of a fact without an entity, or of a state")
            if ctx.life is not None and len(ctx.life) == 3 and (not fact.entity or x.on in STATES):
                raise Refused("a life window in hours of a fact without an entity, or of a state")
            if ctx.life is not None and ctx.life[0] < 0 and (not fact.entity or x.on in STATES):
                raise Refused("a window before the anchor day on a fact without an entity, or of a state")
            if x.on in STATES and ctx.life and (ctx.shift or ctx.window or not fact.entity):
                raise Refused("a state in a life window with a shift or a window, or of a fact without an entity")
            if x.on in STATES and ctx.trim and ctx.window:
                raise Refused("a trim of a state in a window")
            if x.on in STATES and ctx.cut:
                raise Refused("a state with before or after")
            if x.on in STATES and ctx.window and (ctx.shift or x.on not in ("each_day", "touching", "duration") or (x.on == "duration" and x.agg != "sum") or (x.on == "touching" and x.agg not in ("count_distinct", "min", "max"))):
                raise Refused("a window on a state not read on days")
            trim = ctx.trim if ctx.trim and ranks_rows(self.m, fact, ctx.trim[0]) else None    # a fact without what it ranks: whole
            if trim and self.m.modifiers[trim[0]].kind == "cap" and name != self.m.modifiers[trim[0]].measure:
                trim = None                # a cap changes the values of its `measure` only
            if trim:                       # outliers are ranked in the same rows and filters as the measure is counted in
                rank = trim[1]
                by = self.m.measures[rank.measure]      # a state ranking in a window: on its last day, or over its days
                if ctx.window and (by.on in ("opening", "touching") or (by.on in ("each_day", "average", "duration") and rank.shift and rank.shift[1] not in FIXED)):
                    raise Refused("a trim by a state read opening or touching in a window, or read over days in a window shifted by months")
                trim = (trim[0], Inst(rank.measure, rank.filters, rank.life, None, rank.shift,       # with a window: ranked in it
                                      merged(rank.whole, ctx.whole), rank.every or ctx.every, rank.ignore | ctx.ignore, window=ctx.window,
                                      keep=met(rank.keep, ctx.keep), cut=rank.cut, parallel=rank.parallel, version=rank.version))
            return ("inst", Inst(name, ctx.filters, ctx.life, trim, ctx.shift, ctx.whole, ctx.every, ctx.ignore, per, ctx.window, ctx.keep, ctx.cut,
                                 ctx.anchor, ctx.parallel, version=ctx.version))
        if name in stack:
            raise Refused(f"{name} refers to itself")
        text = lived_formula(x.expr, self.m.measures)
        parts = [(s, e, self.node(n, ms, ctx, (*stack, name), raw)) for s, e, n, ms in scan_refs(text, self.m.measures)]
        return ("formula", text, parts)

    def apply(self, mods: list[str], ctx: Ctx) -> Ctx:
        filters, life, trim, shift, parallel = set(ctx.filters), ctx.life, ctx.trim, ctx.shift, ctx.parallel
        whole, every, ignore, window, keep, cut, anchor = ctx.whole, ctx.every, set(ctx.ignore), ctx.window, ctx.keep, ctx.cut, ctx.anchor
        new_trim, version = None, ctx.version
        for t in mods:
            if (vm := VERSION.fullmatch(t)):
                if version is not None and version != vm[1].lower():
                    raise Refused("two versions of a record")
                version = vm[1].lower()
                continue
            wm = PARALLEL.fullmatch(t)
            if wm:                         # whole periods (DAX's PARALLELPERIOD): a day is whole already, retail months differ
                s = (int(wm[1]), wm[2].lower())
                if s[1] == "day" or s[1] in UNSHIFTED:
                    raise Refused("parallel by days, or by retail months or quarters")
                if shift is not None and (shift, parallel) != (s, True):
                    raise Refused("two shifts")
                shift, parallel = s, True
                continue
            am = ANCHOR.fullmatch(t)
            if am:                         # lives counted from another of the entity's anchors (SEMANTICS section 2)
                ent = self.m.entity
                if ent is None or am[1] not in ent.anchors:
                    raise Refused(f"unknown anchor {am[1]}")
                if anchor is not None and anchor != am[1]:
                    raise Refused("two anchors")
                anchor = am[1]
                continue
            em = EACH.fullmatch(t)
            if em:
                if anchor is not None and anchor != f"each({em[1]})":
                    raise Refused("two anchors")
                anchor = f"each({em[1]})"
                continue
            cm = CUT.fullmatch(t)
            if cm:
                day = self.cut_day(cm[2])
                lo, hi = cut or (None, None)
                if cm[1].lower() == "before":
                    hi = min(hi or day - dt.timedelta(days=1), day - dt.timedelta(days=1))
                else:
                    lo = max(lo or day, day)
                if lo and hi and lo > hi:
                    raise Refused("before and after keep no day")
                cut = (lo, hi)
                continue
            lw, td = LAST.fullmatch(t), TO_DATE.fullmatch(t)
            if lw or td:
                w = ("last", int(lw[1]), lw[2].lower()) if lw else ("to_date", td[1].lower() if td[1] else None)
                if w[0] == "last" and w[2] in UNSHIFTED:
                    raise Refused("a window of retail months or quarters")
                if window is not None and window != w:
                    raise Refused("two windows")
                window = w
                continue
            sc = SCOPE.fullmatch(t)
            if sc:
                names = [n.strip() for n in sc[2].split(",")] if sc[2] is not None else None
                calendar = lambda n: (n in GRAINS or (n.startswith("cohort_") and n[7:] in GRAINS) or n in self.steps or n in STAGE or n in LIFECYCLE
                                      or n in self.m.axes or n in PARTS or n in CLOCKS)
                if sc[1].lower() == "total":
                    if names is None:
                        every = True
                    else:
                        if not all(n in self.m.dimensions or calendar(n) for n in names):
                            raise Refused("total of an unknown dimension")
                        whole = merged(whole, frozenset(names))
                elif sc[1].lower() == "by":       # broken down only by these: the others of the breakdown are dropped
                    if names is None or not all(n in self.m.dimensions or calendar(n) for n in names):
                        raise Refused("by without dimensions")
                    keep = frozenset(names) if keep is None else keep & frozenset(names)
                else:
                    if names is None or not all(n in self.m.dimensions or n == "period" or n in self.m.axes or n in PARTS or n in self.m.calendar.units for n in names):
                        raise Refused("ignore without dimensions of the model")
                    ignore |= set(names)
                continue
            sm, pm = SHIFT.fullmatch(t), PERIOD_SHIFT.fullmatch(t)
            if sm or pm:
                if pm and self.period is None:
                    raise Refused("a shift by the period without a period")
                if pm:          # whole calendar months: by months; else by days
                    a, b = self.period
                    months = a.day == 1 and (b + dt.timedelta(days=1)).day == 1
                    s = (int(pm[1]) * ((b.year - a.year) * 12 + b.month - a.month + 1 if months else (b - a).days + 1), "month" if months else "day")
                else:
                    s = (int(sm[1]), sm[2].lower())
                    if s[1] in UNSHIFTED:
                        raise Refused("a shift by retail months or quarters")
                if shift is not None and (shift, parallel) != (s, False):
                    raise Refused("two shifts")
                shift = s
                continue
            lm, lr = LIFE.fullmatch(t), LIFE_RANGE.fullmatch(t)
            if lm or lr:
                if lm:
                    if lm[3] and lm[1].upper() != "DAY":
                        raise Refused("only DAY n+ is open")
                    w = life_of(lm)
                else:
                    w = (int(lr[1]), int(lr[2]))
                    if w[0] > w[1]:
                        raise Refused("first day after the last")
                    if lr[3]:      # hours from the anchor's moment: the days they may lie on, for an anchor early or late in its day
                        more = (bool(self.m.row_zones) or self.m.timezone not in (None, "UTC") and any(self.m.zoned.values())) and w[1] >= 0   # a day of 25 hours
                        w = (w[0] // 24, (w[1] + 24 + more) // 24, w)
                if life is not None and life != w:
                    raise Refused("two life windows")
                life = w
            elif t not in self.m.modifiers:
                raise Refused(f"unknown modifier {t}")
            elif self.m.modifiers[t].kind == "filter":
                filters.add(t)
            else:
                current = trim[0] if trim else new_trim
                if current is not None and current != t:
                    raise Refused("two trims")
                if trim is None:
                    new_trim = t
        if parallel and (life or window):
            raise Refused("whole periods with a life window or a window over dates")
        if new_trim:
            if life is not None and not self.m.measures[self.m.modifiers[new_trim].measure].life:
                raise Refused("a life window on a ranking measure counted by the event date")
            trim = (new_trim, Inst(self.m.modifiers[new_trim].measure, frozenset(filters), life, None, shift, whole, every, frozenset(ignore), keep=keep, cut=cut,
                                   parallel=parallel, version=version))
        return Ctx(frozenset(filters), life, trim, shift, whole, every, frozenset(ignore), window, keep, cut, anchor, parallel, version)
