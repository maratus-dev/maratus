"""Formulas and aggregates over the cells, the rows the answer adds, and the answer itself."""
from __future__ import annotations

import datetime as dt
import itertools
import math
from dataclasses import replace
from typing import Any

from sqlglot import exp

from .contexts import _RETAIL_GRAINS, _Ctx, _Inst, _parse_formula
from .expressions import _and, _cmp, _eval_sql, _fn, _or, _round, _truth
from .periods import _start_of
from .values import NotCovered, _allowed, _passes, _plain


def _eval_formula_ast(node: exp.Expression, env: dict[str, Any]) -> Any:
    """SQL arithmetic of a formula: division by 0 or an empty operand gives an empty value."""
    match node:
        case exp.Paren():
            return _eval_formula_ast(node.this, env)
        case exp.Literal():
            return node.this if node.is_string else (float(node.this) if any(c in node.this.lower() for c in (".", "e")) else int(node.this))
        case exp.Boolean():
            return bool(node.this)
        case exp.Null():
            return None
        case exp.Column():
            if node.name in env:
                return env[node.name]
            raise NotCovered(f"column {node.name} in a formula")
        case exp.Neg():
            v = _eval_formula_ast(node.this, env)
            return None if v is None else -v
        case exp.Add() | exp.Sub() | exp.Mul() | exp.Div() | exp.IntDiv() | exp.Mod():
            a, b = _eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env)
            if a is None or b is None:
                return None
            if isinstance(node, exp.Div):
                return None if b == 0 else a / b
            if isinstance(node, exp.IntDiv):
                return None if b == 0 else (int(a / b) if isinstance(a, int) and isinstance(b, int) else a / b)
            if isinstance(node, exp.Mod):
                return None if b == 0 else math.fmod(a, b) if isinstance(a, float) or isinstance(b, float) else a % b
            if isinstance(node, exp.Add):
                return a + b
            if isinstance(node, exp.Sub):
                return a - b
            return a * b
        case exp.EQ() | exp.NEQ() | exp.LT() | exp.LTE() | exp.GT() | exp.GTE():
            return _cmp({"EQ": "=", "NEQ": "<>", "LT": "<", "LTE": "<=", "GT": ">", "GTE": ">="}[type(node).__name__],
                        _eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env))
        case exp.And():
            return _and(_eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env))
        case exp.Or():
            return _or(_eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env))
        case exp.Not():
            v = _eval_formula_ast(node.this, env)
            return None if v is None else not v
        case exp.Is():
            a, b = _eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env)
            return a is None if b is None else a == b
        case exp.Between():
            x, lo, hi = _eval_formula_ast(node.this, env), _eval_formula_ast(node.args.get("low"), env), _eval_formula_ast(node.args.get("high"), env)
            return _and(_cmp(">=", x, lo), _cmp("<=", x, hi))        # below the first bound: false, whatever an empty second one
        case exp.Case():
            subject = _eval_formula_ast(node.args["this"], env) if node.args.get("this") is not None else None
            for if_ in node.args.get("ifs", []):
                cond = _eval_formula_ast(if_.args["this"], env)
                hit = (subject is not None and cond is not None and subject == cond) if node.args.get("this") is not None else _truth(cond)
                if hit:
                    return _eval_formula_ast(if_.args["true"], env)
            return _eval_formula_ast(node.args["default"], env) if node.args.get("default") is not None else None
        case exp.Sqrt() | exp.Ln() | exp.Exp():         # empty outside the domain (SEMANTICS section 3)
            v = _eval_formula_ast(node.this, env)
            if v is None:
                return None
            if isinstance(node, exp.Sqrt):
                return math.sqrt(v) if v >= 0 else None
            if isinstance(node, exp.Ln):
                return math.log(v) if v > 0 else None
            return math.exp(v) if v < 701 else None
        case exp.Pow():
            a, b = _eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env)
            if a is None or b is None or (a < 0 and b != math.floor(b)) or (a == 0 and b < 0):
                return None
            return math.pow(a, b)
        case exp.Coalesce():
            return _fn("coalesce", [_eval_formula_ast(node.this, env), *[_eval_formula_ast(e, env) for e in node.expressions]])
        case exp.Nullif():
            return _fn("nullif", [_eval_formula_ast(node.this, env), _eval_formula_ast(node.expression, env)])
        case exp.Greatest() | exp.Least():
            return _fn("greatest" if isinstance(node, exp.Greatest) else "least",
                       [_eval_formula_ast(node.this, env), *[_eval_formula_ast(e, env) for e in node.expressions]])
        case exp.Abs():
            return _fn("abs", [_eval_formula_ast(node.this, env)])
        case exp.Round():
            dec = _eval_formula_ast(node.args["decimals"], env) if node.args.get("decimals") is not None else 0
            v = _eval_formula_ast(node.this, env)
            return None if v is None else float(_round(_round(float(v), int(dec) + 6), int(dec)))        # a half told to six places more (section 5)
        case exp.Cast():
            return _eval_sql(node, {**env})
        case exp.Anonymous():
            raise NotCovered(f"function {node.name} in a formula")
        case exp.In() | exp.Like():
            return _eval_sql(node, env)
    raise NotCovered(f"formula expression {type(node).__name__}")


def _quantile(sorted_values: list[Any], q: float) -> Any:
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


class _Answers:
    # ---- formula and measure values

    def _eval_ref(self, ref_text: str, ctx: _Ctx, row_key: tuple[Any, ...], guards: bool) -> Any:
        ref = self._parse_ref(ref_text)
        mods = ref.mods
        two = self._two_sides(ref_text, mods)
        if two is not None:
            kind, a, b = (two[0], *(self._eval_ref(self._text(ref.name, side), ctx, row_key, guards) for side in two[1:]))
            if a is None or b is None:
                return None
            if kind == "delta":
                return a - b
            return None if b == 0 else a / b if kind == "share" else (a - b) / b
        ctx2 = self._apply_mods(ctx, mods, ref.name)
        return self._eval_measure(ref.name, ctx2, row_key, guards)

    def _eval_measure(self, name: str, ctx: _Ctx, row_key: tuple[Any, ...], guards: bool) -> Any:
        if name in self.formulas:
            return self._eval_formula(self.formulas[name], ctx, row_key, guards)
        m = self.m.measures.get(name)
        if m is None:
            raise NotCovered(f"measure {name!r}")
        if m.base and not m.nested:
            self._check_base(m)
            inst = _Inst(name, ctx)
            res = self._result(inst)
            guard_ok = True
            if guards and self.guards and m.guard:
                g = self._eval_formula(m.guard, ctx, row_key, False)
                guard_ok = g is True
            if not guard_ok:
                return None
            if self._future_empty(inst, row_key):
                return None
            if res.empty:
                return None
            kept_idx = [i for i, d in enumerate(self.by) if d not in ctx.all_dims]
            key = tuple(row_key[i] for i in kept_idx)
            vals = res.cells.get(key)
            return self._aggregate(m, vals)
        if m.nested:
            raise NotCovered(f"nested measure {name!r}")
        if m.funnel is not None:
            raise NotCovered(f"funnel step {name!r}")
        if m.on is not None or m.at is not None or m.ended_by is not None:
            raise NotCovered(f"state measure {name!r}")
        value = self._eval_formula(m.expr or "", ctx, row_key, guards)
        if guards and self.guards and m.guard:
            g = self._eval_formula(m.guard, ctx, row_key, False)
            if g is not True:
                return None
        return value

    def _eval_formula(self, text: str, ctx: _Ctx, row_key: tuple[Any, ...], guards: bool) -> Any:
        ast, refs = _parse_formula(text, tuple(sorted(self._known)))
        env: dict[str, Any] = {}
        for ph, ref in refs:
            env[ph] = self._eval_ref(ref, ctx, row_key, guards)
        try:
            return _plain(_eval_formula_ast(ast, env))
        except NotCovered as e:
            raise NotCovered(f"formula {text!r}: {e}") from e

    def _aggregate(self, m: Any, vals: list[Any] | None) -> Any:
        agg = m.agg
        if vals is None:
            return 0 if agg in ("sum", "count", "count_distinct") else None
        base = agg.split("(")[0]
        if base == "sum":
            got = [v for v in vals if v is not None]
            return sum(got) if got else None
        if base == "count":
            return sum(1 for v in vals if v is not None)
        if base == "count_distinct":
            return len({v for v in vals if v is not None})
        got = sorted(v for v in vals if v is not None)
        if not got:
            return None
        if base == "min":
            return got[0]
        if base == "max":
            return got[-1]
        if base == "avg":
            return sum(got) / len(got)
        if base == "median":
            return _quantile(got, 0.5)
        if base == "quantile":
            q = float(agg[len("quantile("):-1])
            return _quantile(got, q)
        if base == "stddev":
            if len(got) < 2:
                return None
            mean = sum(got) / len(got)
            return math.sqrt(sum((x - mean) ** 2 for x in got) / (len(got) - 1))
        raise NotCovered(f"aggregation {agg!r}")

    # ---- request evaluation

    def answer(self) -> list[tuple[Any, ...]]:
        out: list[_Inst] = []
        for text in self.req["measures"]:
            if not isinstance(text, str):
                raise NotCovered(f"measure {text!r}")
            self._collect_ref(text, _Ctx(), (), out)
        self._instances = out
        self._lifted = (self.period is not None and bool(out) and all(self._by_kinds[n][0] == "model" for n in self.by)
                        and all(i.ctx.ignore_period for i in out))      # the rows of the request without `period`
        by_width = len(self.by)
        if by_width == 0:
            rows = [()]
        else:
            making = [i for i in out if not self._changes(i) and not self._result(i).empty]
            keys: set[tuple[Any, ...]] = set()
            if making:
                for inst in making:
                    keys |= self._result(inst).full_keys
            else:
                for inst in out:
                    norm = _Inst(inst.measure, replace(inst.ctx, all_dims=frozenset(), ignore=frozenset(), ignore_period=self._lifted))
                    if not self._instance_empty(norm):
                        keys |= self._result(norm).full_keys
            if self.fill:
                keys |= self._fill(keys)
            rows = sorted(keys, key=self._sort_key)
        answer: list[tuple[Any, ...]] = []
        for key in rows:
            vals = []
            for name in self.req["measures"]:
                vals.append(_plain(self._eval_ref(name, _Ctx(), key, True)))
            answer.append((*key, *vals))
        return answer

    def _changes(self, inst: _Inst) -> bool:
        ctx = inst.ctx
        if ctx.all_dims & frozenset(self.by):
            return True
        if ctx.ignore & self._filter_dims:
            return True
        return bool(ctx.ignore_period and self.period is not None and not self._lifted)

    def _sort_key(self, row: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple((v is None, v) for v in row)

    def _fill(self, keys: set[tuple[Any, ...]]) -> set[tuple[Any, ...]]:
        row_idx = [i for i, n in enumerate(self.by) if self._by_kinds[n][0] == "calendar"]
        coh_idx = [i for i, n in enumerate(self.by) if self._by_kinds[n][0] == "cohort"]
        # a date kind without a span is "other": its combinations are those found in the rows above
        row_span = self.period
        coh_span = self.cohort if self.cohort is not None else self.period
        row_exp = row_idx if row_span is not None else []
        coh_exp = coh_idx if coh_span is not None else []
        other_idx = [i for i in range(len(self.by)) if i not in row_exp and i not in coh_exp]
        out: set[tuple[Any, ...]] = set()
        row_tuples = self._expanded(row_exp, row_span) if row_exp else [()]
        coh_tuples = self._expanded(coh_exp, coh_span) if coh_exp else [()]
        other_tuples = {tuple(k[i] for i in other_idx) for k in keys} if other_idx else {()}
        listed = {pos: self._declared(self.by[i]) for pos, i in enumerate(other_idx) if self.by[i] in self.fill_named}
        for pos, values in listed.items():       # a declared value stands beside whatever stands beside a value found
            other_tuples |= {(*o[:pos], v, *o[pos + 1:]) for o in other_tuples for v in values}
        if listed and len(listed) == len(other_idx):
            other_tuples |= set(itertools.product(*listed.values()))
        if not row_tuples or not coh_tuples or not other_tuples:
            return out
        for rt in row_tuples:
            for ct in coh_tuples:
                for ot in other_tuples:
                    vals: list[Any] = [None] * len(self.by)
                    for pos, i in enumerate(row_exp):
                        vals[i] = rt[pos]
                    for pos, i in enumerate(coh_exp):
                        vals[i] = ct[pos]
                    for pos, i in enumerate(other_idx):
                        vals[i] = ot[pos]
                    out.add(tuple(vals))
        return out

    def _declared(self, d: str) -> list[Any]:
        """The declared values of d that the filters let some row have (what they say of other dimensions may hold)."""
        def may(node: Any, v: Any) -> bool:
            return (all(may(c, v) for c in node.get("and", [])) and ("or" not in node or any(may(c, v) for c in node["or"]))
                    and (d not in node or _passes(_allowed(node[d]), v)))
        return [v for v in self.m.dimensions[d].values if all(_passes(a, v) for f, a in self.filters if f == d) and may(self.joined, v)]

    def _expanded(self, idx: list[int], span: tuple[dt.date, dt.date] | None) -> list[tuple[Any, ...]]:
        if span is None or not idx:
            return []
        days = (span[1] - span[0]).days + 1
        if days > 10000:
            raise NotCovered("fill of a period over 10 000 days")
        grains = [self._by_kinds[self.by[i]][1] for i in idx]
        if any(g in _RETAIL_GRAINS for g in grains):
            raise NotCovered("fill of a retail calendar key")
        if any(g.startswith("retail") for g in grains):
            raise NotCovered("fill of a retail calendar key")
        out: set[tuple[Any, ...]] = set()
        for k in range(days):
            d = span[0] + dt.timedelta(days=k)
            out.add(tuple(_start_of(g, d, self.cal) for g in grains))
        if len(out) > 10000:
            raise NotCovered("fill of more than 10 000 periods")
        return list(out)
