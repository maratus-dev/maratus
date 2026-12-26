"""The cells of one instance: which rows of its fact each answer row counts, and when it is empty."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .contexts import _Ctx, _Inst, _InstResult
from .expressions import _eval_sql, _parse_sql, _prepare_sql
from .periods import _move, _start_of
from .values import NotCovered, _plain


def _forward(ctx: _Ctx) -> bool:
    """Shifted to later dates: a life window reads the rows' own dates, not the moved ones (SEMANTICS section 4)."""
    return ctx.shift is not None and ctx.shift[0] > 0


def _moved_last(d: dt.date, n: int, unit: str) -> dt.date:
    """The last day of a piece of dates moved n units: a month's last day to the other month's last."""
    here, after = _move(d, n, unit), _move(d + dt.timedelta(days=1), n, unit)
    assert here is not None and after is not None
    return max(here, after - dt.timedelta(days=1))


class _Cells:
    # ---- future emptiness and row values

    def _life_b(self, life: tuple[int, int | None]) -> int:
        a, b = life
        return b if b is not None else a

    def _display_cutoff(self, inst: _Inst) -> dt.date | None:
        if inst.ctx.life is None:
            return None
        last = self.as_of - dt.timedelta(days=max(self._life_b(inst.ctx.life), 0))
        base = last
        if self.period is not None and not inst.ctx.ignore_period:
            base = min(base, self.period[1])
        if inst.ctx.shift is not None:
            n, unit = inst.ctx.shift
            base = _move(base, n, unit) or base
        return base

    def _moved_cutoff(self, inst: _Inst) -> dt.date | None:
        if inst.ctx.life is None:
            return None
        last = self.as_of - dt.timedelta(days=max(self._life_b(inst.ctx.life), 0))
        if self.period is not None and not inst.ctx.ignore_period:
            return min(last, self.period[1])
        return last

    def _later_empty(self, inst: _Inst, row_key: tuple[Any, ...]) -> bool:
        """A life window shifted forward, judged by the rows' own dates (SEMANTICS section 4): the later dates an answer
        row shows start after the last cohort day old enough."""
        ctx = inst.ctx
        assert ctx.life is not None and ctx.shift is not None
        n, unit = ctx.shift
        old = self.as_of - dt.timedelta(days=max(self._life_b(ctx.life), 0))
        starts = [self.cohort[0]] if self.cohort is not None else []
        if self.period is not None and not ctx.ignore_period:
            starts.append(_move(self.period[0], n, unit) or self.period[0])
            latest = min(old, _moved_last(self.period[1], n, unit))
        else:
            latest = old
        for i, name in enumerate(self.by):
            v = row_key[i]
            if name in ctx.all_dims or not isinstance(v, dt.date):
                continue
            kind, _ = self._by_kinds[name]
            if kind == "cohort":
                starts.append(v)
                if v > latest:
                    return True
            elif kind == "calendar":
                starts.append(_move(v, n, unit) or v)
        return any(s > old for s in starts)

    def _future_empty(self, inst: _Inst, row_key: tuple[Any, ...]) -> bool:
        ctx = inst.ctx
        m = self.m.measures[inst.measure]
        fact = self.m.facts[m.fact]
        role_entity = bool(fact.entity and m.life)
        if _forward(ctx) and ctx.life is not None:
            return self._later_empty(inst, row_key)
        if ctx.life is not None:
            moved_cut = self._moved_cutoff(inst)
            display_cut = self._display_cutoff(inst)
            if self.period is not None and not ctx.ignore_period and moved_cut is not None and self.period[0] > moved_cut:
                return True
            if self.cohort is not None:
                cut = display_cut if role_entity else moved_cut
                if cut is not None and self.cohort[0] > cut:
                    return True
            if ctx.cut is not None and ctx.cut[0] is not None and ctx.cut[0] > self.as_of:
                return True
            for i, name in enumerate(self.by):
                if name in ctx.all_dims:
                    continue
                kind, _ = self._by_kinds[name]
                v = row_key[i]
                if not isinstance(v, dt.date):
                    continue
                if kind == "cohort" and display_cut is not None and v > display_cut:
                    return True
                if kind == "calendar" and moved_cut is not None and v > moved_cut:
                    return True
            return False
        if self.period is not None and not ctx.ignore_period:
            if self.period[0] > self.as_of:
                return True
            if ctx.shift is not None and ctx.shift[0] > 0:
                first = _move(self.period[0], ctx.shift[0], ctx.shift[1])
                if first is not None and first > self.as_of:
                    return True
        if self.cohort is not None and self.cohort[0] > self.as_of:
            return True
        if ctx.cut is not None and ctx.cut[0] is not None and ctx.cut[0] > self.as_of:
            return True
        for i, name in enumerate(self.by):
            if name in ctx.all_dims:
                continue
            kind, _ = self._by_kinds[name]
            if kind not in ("calendar", "cohort"):
                continue
            v = row_key[i]
            if not isinstance(v, dt.date):
                continue
            if v > self.as_of:
                return True
            if kind == "calendar" and ctx.shift is not None and ctx.shift[0] > 0:
                first = _move(v, ctx.shift[0], ctx.shift[1])
                if first is not None and first > self.as_of:
                    return True
        return False

    # ---- base measure evaluation

    def _needed_dims(self, inst: _Inst) -> list[str]:
        ctx = inst.ctx
        m = self.m.measures[inst.measure]
        out: list[str] = []
        for name in self.by:
            if self._by_kinds[name][0] == "model" and name not in ctx.all_dims:
                out.append(name)
        for d, _ in self.filters:
            if d not in ctx.ignore:
                out.append(d)
        for d in self._joined_dims(self.joined):
            if d not in ctx.ignore:
                out.append(d)
        out += self._placeholders(m.where)
        for f in ctx.filters:
            out += [d for d, _ in f.fields]
            out += self._placeholders(f.where)
        return list(dict.fromkeys(out))

    def _instance_empty(self, inst: _Inst) -> bool:
        m = self.m.measures[inst.measure]
        fact = self.m.facts[m.fact]
        if inst.ctx.life is not None and not m.life:
            raise NotCovered(f"life window on a measure with life: false ({inst.measure!r})")
        if inst.ctx.life is not None and inst.ctx.life[0] < 0 and not fact.entity:
            raise NotCovered(f"life window before the anchor on fact {fact.name!r} without an entity")
        for d in self._needed_dims(inst):
            if d in self.m.parameters:
                raise NotCovered(f"parameter {d}")
            if d == "day":
                raise NotCovered("state placeholder {day}")
            if self._dim_spec(fact, d) is None:
                return True
        return False

    def _result(self, inst: _Inst) -> _InstResult:
        if inst in self._results:
            return self._results[inst]
        m = self.m.measures[inst.measure]
        self._check_base(m)
        fact = self.m.facts[m.fact]
        ctx = inst.ctx
        if self._instance_empty(inst):
            res = _InstResult(True, {}, set())
            self._results[inst] = res
            return res
        kept_idx = [i for i, name in enumerate(self.by) if name not in ctx.all_dims]
        cells: dict[tuple[Any, ...], list[Any]] = {}
        full_keys: set[tuple[Any, ...]] = set()
        has_expr = m.expr is not None
        by_cohort = any(self._by_kinds[name][0] == "cohort" and name not in ctx.all_dims for name in self.by)
        role_entity = bool(fact.entity and m.life)
        if role_entity and self._anchor_col(ctx) is None and (ctx.life is not None or self.cohort is not None or by_cohort):
            raise NotCovered("a life of an entity without an anchor")
        anchor_name = ctx.anchor or self.request_anchor
        is_anchor_fact = self.m.is_anchor_fact(fact, anchor_name)
        a_eff, _b_eff = ctx.life if ctx.life is not None else (None, None)
        for row in self.data.rows(fact.table):
            d_orig = self._fact_date(fact, row)
            if d_orig is not None and d_orig > self.as_of:
                continue
            if self.filters or self.joined:
                if any(d not in ctx.ignore and not self._dim_ok(fact, row, d, a) for d, a in self.filters):
                    continue
                if not self._joined_holds(fact, row, self.joined, ctx.ignore):
                    continue
            if m.where and not self._eval_where_text(fact, row, m.where):
                continue
            if any(any(not self._dim_ok(fact, row, d, a) for d, a in f.fields)
                   or (f.where is not None and not self._eval_where_text(fact, row, f.where))
                   for f in ctx.filters):
                continue
            anchor_orig = self._anchor_of(fact, row, ctx) if role_entity else None
            if ctx.shift is not None:
                n, unit = ctx.shift
                d_moved = _move(d_orig, -n, unit)
                anchor_moved = _move(anchor_orig, -n, unit)
            else:
                d_moved, anchor_moved = d_orig, anchor_orig
            day_of_life = (d_orig - anchor_orig).days if d_orig is not None and anchor_orig is not None else None      # by the row's own dates
            if role_entity:
                eligible_orig = d_orig is not None and anchor_orig is not None and d_orig >= anchor_orig
                if ctx.life is not None and a_eff is not None and a_eff < 0 and day_of_life is not None and day_of_life >= a_eff:
                    eligible_orig = eligible_orig or (d_orig is not None and anchor_orig is not None)
                cohort_key_date = anchor_orig if eligible_orig else None
                cohort_filter_date = anchor_orig if eligible_orig else None
                life_date = anchor_moved
                life_eligible = eligible_orig
            else:
                cohort_key_date = d_orig
                cohort_filter_date = d_orig
                life_date = d_moved
                life_eligible = d_moved is not None
            if d_moved is not None and d_moved > self.as_of and not (role_entity and ctx.life is not None and ctx.life[1] is not None):       # a cohort old enough: whole
                continue
            if ctx.life is not None:
                a, b = ctx.life
                if not life_eligible:
                    continue
                if by_cohort and cohort_key_date is None:
                    continue
                period = None if ctx.ignore_period else self.period
                if period is not None and (life_date is None or not period[0] <= life_date <= period[1]):
                    continue
                if self.cohort is not None and (cohort_filter_date is None or not self.cohort[0] <= cohort_filter_date <= self.cohort[1]):
                    continue
                last = self.as_of - dt.timedelta(days=max(self._life_b(ctx.life), 0))
                read = life_date if not _forward(ctx) else anchor_orig if role_entity else d_orig
                if read is None or read > last or (_forward(ctx) and d_orig is not None and d_orig > self.as_of):
                    continue
                if role_entity and not is_anchor_fact:
                    if day_of_life is None:
                        continue
                    if b is None:
                        if day_of_life < a:
                            continue
                    elif not (a <= day_of_life <= b):
                        continue
                if ctx.cut is not None and (life_date is None or not self._in_cut(life_date, ctx.cut)):
                    continue
            else:
                period = None if ctx.ignore_period else self.period
                if period is not None and (d_moved is None or not period[0] <= d_moved <= period[1]):
                    continue
                if self.cohort is not None:
                    if cohort_filter_date is None or not self.cohort[0] <= cohort_filter_date <= self.cohort[1]:
                        continue
                elif role_entity and by_cohort and cohort_key_date is None:
                    continue
                if ctx.cut is not None and (d_moved is None or not self._in_cut(d_moved, ctx.cut)):
                    continue
            vals: list[Any] = []
            for i, name in enumerate(self.by):
                kind, grain = self._by_kinds[name]
                if kind == "model":
                    vals.append(self._dim_value(fact, row, name))
                elif kind == "cohort":
                    cd = cohort_key_date
                    vals.append(_start_of(grain, cd, self.cal) if cd is not None else None)
                elif kind == "calendar":
                    if ctx.life is not None:
                        cd = life_date
                        vals.append(_start_of(grain, cd, self.cal) if cd is not None else None)
                    else:
                        vals.append(_start_of(grain, d_moved, self.cal) if d_moved is not None else None)
                else:
                    raise AssertionError
            full = tuple(vals)
            full_keys.add(full)
            cell = tuple(full[i] for i in kept_idx)
            if has_expr:
                text = m.expr or ""
                extra = self._dim_values_for_text(fact, row, text)
                try:
                    v = _eval_sql(_parse_sql(_prepare_sql(text)[0]), {**row, **{f"__ph_{k}": x for k, x in extra.items()}})
                except NotCovered as e:
                    raise NotCovered(f"measure {m.name!r}: {e}") from e
                v = _plain(v)
            else:
                v = 1
            cells.setdefault(cell, []).append(v)
        res = _InstResult(False, cells, full_keys)
        self._results[inst] = res
        return res

    @staticmethod
    def _in_cut(d: dt.date, cut: tuple[dt.date | None, dt.date | None]) -> bool:
        lo, hi = cut
        return (lo is None or d >= lo) and (hi is None or d <= hi)
