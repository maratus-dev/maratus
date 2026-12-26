"""A measure reference read into instances with their contexts."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from typing import Any

from .contexts import _AGGS, _ANCHOR, _CUT, _SCOPE, _SHIFT, _Ctx, _FilterMod, _Inst, _life, _parse_formula, _Ref
from .values import NotCovered, _add_months, _allowed, _convert_allowed


class _References:
    # ---- references, contexts, formulas

    def _parse_ref(self, text: str) -> _Ref:
        cached = self._ref_cache.get(text)
        if cached is not None:
            return cached
        s = text.strip()
        m = re.match(r"[A-Za-z_][A-Za-z0-9_.]*", s)
        if not m or m.group(0) not in self._known:
            raise NotCovered(f"reference {text!r}")
        name = m.group(0)
        i, mods = len(name), []
        while i < len(s):
            if s[i] != "@":
                raise NotCovered(f"reference {text!r}")
            i += 1
            start = i
            while i < len(s) and (s[i].isalnum() or s[i] in "_+"):
                i += 1
            if i < len(s) and s[i] == "(":
                depth = 1
                i += 1
                while i < len(s) and depth:
                    if s[i] == "(":
                        depth += 1
                    elif s[i] == ")":
                        depth -= 1
                    i += 1
            mods.append(s[start:i].strip())
        ref = _Ref(name, tuple(mods))
        self._ref_cache[text] = ref
        return ref

    def _apply_token(self, ctx: _Ctx, token: str, name: str) -> _Ctx:
        mod = self.m.modifiers.get(token)
        if mod is not None:
            if mod.kind != "filter":
                raise NotCovered(f"{mod.kind} modifier {token!r}")
            fields = tuple((d, _convert_allowed(_allowed(a), self._date_dim(d))) for d, a in mod.filters)
            return replace(ctx, filters=(*ctx.filters, _FilterMod(token, fields, mod.where)))
        low = token.lower()
        if low.startswith("life(") or re.match(r"(?i)^(D|DAY)\d", token):
            life = _life(token)
            if ctx.life is not None and ctx.life != life:
                raise NotCovered(f"two life windows in reference to {name!r}")
            return ctx if ctx.life == life else replace(ctx, life=life)
        m = _SHIFT.match(token)
        if m:
            n, unit = int(m.group(1)), m.group(2).lower()
            if unit == "period":
                if self.period is None:
                    raise NotCovered(f"shift by period without a period ({name!r})")
                a, b = self.period
                if a.day == 1 and b == _add_months(a.replace(day=1), 1) - dt.timedelta(days=1):
                    months = (b.year - a.year) * 12 + b.month - a.month + 1
                    n, unit = n * months, "month"
                else:
                    n, unit = n * ((b - a).days + 1), "day"
            elif unit not in ("day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year", "retail_week"):
                raise NotCovered(f"shift unit {unit!r}")
            sh = (n, unit)
            if ctx.shift is not None and ctx.shift != sh:
                raise NotCovered(f"two time shifts in reference to {name!r}")
            return ctx if ctx.shift == sh else replace(ctx, shift=sh)
        m = _SCOPE.match(token)
        if m:
            kind, args = m.group(1).lower(), [a.strip() for a in m.group(2).split(",")]
            if not args or any(not a for a in args):
                raise NotCovered(f"modifier {token!r}")
            if kind == "total":
                return replace(ctx, all_dims=ctx.all_dims | frozenset(args))
            if kind == "by":
                return replace(ctx, all_dims=ctx.all_dims | (frozenset(self.by) - frozenset(args)))
            ign = frozenset(a for a in args if a != "period")
            return replace(ctx, ignore=ctx.ignore | ign, ignore_period=ctx.ignore_period or "period" in args)
        if low == "total":
            return replace(ctx, all_dims=ctx.all_dims | frozenset(self.by))
        if low in ("by", "ignore"):
            raise NotCovered(f"modifier @{token}: names are needed")
        if _ANCHOR.match(token):
            raise NotCovered(f"reference modifier {token!r}")
        m = _CUT.match(token)
        if m:
            d = dt.date.fromisoformat(m.group(2))
            start, end = ctx.cut if ctx.cut is not None else (None, None)
            if m.group(1).lower() == "before":
                end = min(end, d - dt.timedelta(days=1)) if end is not None else d - dt.timedelta(days=1)
            else:
                start = max(start, d) if start is not None else d
            if start is not None and end is not None and start > end:
                raise NotCovered(f"cut {token!r} keeps no day")
            return replace(ctx, cut=(start, end))
        if low.startswith(("last(", "to_date")):
            raise NotCovered(f"window over dates {token!r}")
        if low.startswith("parallel("):
            raise NotCovered(f"modifier {token!r}")
        if low.startswith("same_entities"):
            raise NotCovered(f"modifier {token!r}")
        raise NotCovered(f"modifier {token!r}")

    def _apply_mods(self, ctx: _Ctx, mods: tuple[str, ...], name: str) -> _Ctx:
        for token in mods:
            ctx = self._apply_token(ctx, token, name)
        return ctx

    def _collect_ref(self, ref_text: str, ctx: _Ctx, stack: tuple[str, ...], out: list[_Inst]) -> None:
        ref = self._parse_ref(ref_text)
        mods = ref.mods
        two = self._two_sides(ref_text, mods)
        if two is not None:
            for side in two[1:]:
                self._collect_ref(self._text(ref.name, side), ctx, stack, out)
            return
        ctx2 = self._apply_mods(ctx, mods, ref.name)
        self._collect_measure(ref.name, ctx2, stack, out)

    def _two_sides(self, ref_text: str, mods: tuple[str, ...]) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
        """(share | delta | relative_change, the modifiers of its first side, of its second) of a reference with one of them; None without. The
        first side is the part, or the measure now; the second the whole, or the measure shifted."""
        marks = [k for k, m in enumerate(mods) if m.split("(")[0].strip().lower() in ("share", "delta", "relative_change")]
        if not marks:
            return None
        k = marks[0]
        kind, _, rest = mods[k].partition("(")
        kind, arg = kind.strip().lower(), rest.rstrip()[:-1].strip()
        if len(marks) > 1 or not rest or not arg:
            raise NotCovered(f"{mods[k]!r} in {ref_text!r}: one share or comparison, with brackets")
        others = (*mods[:k], *mods[k + 1:])
        if kind != "share":
            return kind, others, (*others, f"shift({arg})")
        if re.match(r"(?i)(total|by)\s*(\(|$)", arg):
            raise NotCovered(f"{mods[k]!r} in {ref_text!r}: refused, the total over the row")
        names = [n.strip() for n in arg.split(",")]
        plain = all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n) for n in names)
        modifier = len(names) == 1 and (arg in self.m.modifiers or arg.lower() in ("to_date", "same_entities") or re.fullmatch(r"(?i)(D|DAY|W|M)\d+", arg))
        if plain and not modifier:
            return kind, others, (*others, f"total({', '.join(names)})")       # the row's part of the total over these dimensions
        if arg in others:
            at = others.index(arg)
            return kind, others, (*others[:at], *others[at + 1:])
        return kind, (*others, arg), others

    @staticmethod
    def _text(name: str, mods: tuple[str, ...]) -> str:
        return "@".join([name, *mods])

    def _collect_measure(self, name: str, ctx: _Ctx, stack: tuple[str, ...], out: list[_Inst]) -> None:
        if name in stack:
            raise NotCovered(f"measure {name!r} refers to itself")
        if name in self.formulas:
            self._collect_formula(self.formulas[name], ctx, (*stack, name), out)
            return
        m = self.m.measures.get(name)
        if m is None:
            raise NotCovered(f"measure {name!r}")
        if m.base and not m.nested:
            self._check_base(m)
            inst = _Inst(name, ctx)
            if inst not in out:
                out.append(inst)
            return
        if m.nested:
            raise NotCovered(f"nested measure {name!r}")
        if m.funnel is not None:
            raise NotCovered(f"funnel step {name!r}")
        self._collect_formula(m.expr or "", ctx, (*stack, name), out)
        if m.guard and self.guards:      # guards off: the measures inside one are not read, and make no rows
            self._collect_formula(m.guard, ctx, (*stack, name), out)

    def _collect_formula(self, text: str, ctx: _Ctx, stack: tuple[str, ...], out: list[_Inst]) -> None:
        _, refs = _parse_formula(text, tuple(sorted(self._known)))
        for _, ref in refs:
            self._collect_ref(ref, ctx, stack, out)

    def _check_base(self, m: Any) -> None:
        if m.funnel is not None:
            raise NotCovered(f"funnel step {m.name!r}")
        if m.nested:
            raise NotCovered(f"nested measure {m.name!r}")
        if m.on is not None or m.at is not None or m.ended_by is not None:
            raise NotCovered(f"state measure {m.name!r}")
        if m.agg is None or m.agg.split("(")[0] not in _AGGS:
            raise NotCovered(f"measure {m.name!r} with aggregation {m.agg!r}")
        fact = self.m.facts[m.fact]
        if fact.interval:
            raise NotCovered(f"fact of intervals {fact.name!r}")
        if fact.changes is not None:
            raise NotCovered(f"fact of changes {fact.name!r}")
        if fact.ahead:
            raise NotCovered(f"fact dated ahead {fact.name!r}")
        if fact.versions is not None:
            raise NotCovered(f"fact with several versions of a record {fact.name!r}")
        if fact.stored_totals or fact.needs_one:
            raise NotCovered(f"fact with rows of several kinds {fact.name!r}")
        if fact.watermark is not None:
            raise NotCovered(f"watermark of fact {fact.name!r}")
        if fact.grain is not None:
            raise NotCovered(f"grain of fact {fact.name!r}")
        if fact.gaps != "zero":
            raise NotCovered(f"gaps of fact {fact.name!r}")
        if fact.unlinked != "empty":
            raise NotCovered(f"unlinked fact {fact.name!r}")
        if not fact.date:
            raise NotCovered(f"fact without a date {fact.name!r}")
        if fact.table in self.m.zoned or fact.zoned or self.m.zones_in(fact.table):
            raise NotCovered(f"zoned column of fact {fact.name!r}")
