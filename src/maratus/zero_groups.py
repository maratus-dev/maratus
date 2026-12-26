"""The note NO_ROWS_NO_GROUP: a nested measure whose formula asks for what is 0 or empty (`CASE WHEN members = 0 THEN 1
ELSE 0 END` per entity), when the groups it asks for are the ones that are not there: a group is a value of `per` that a
measure of the formula has rows for (SEMANTICS section 5), so an organisation without members is none and is not counted."""
from __future__ import annotations

import operator
from collections.abc import Callable, Mapping
from dataclasses import replace
from itertools import product

from sqlglot import exp

from .builder import _Builder
from .model import ENTITY, PERIOD, Measure, Model
from .model.durations import COVERED
from .model.units import RUNS
from .notes import Note
from .resolve import Inst, _show

Value = float | bool | str | None
ZEROS = ("sum", "count", "count_distinct", COVERED)      # an aggregate over no rows that is 0, not empty
MUCH = 1e9              # what a measure that only gives values may have where the group is not there: nothing, or a lot
MOST = 4                # ... measures of that kind whose combinations are tried
COMPARED: dict[type[exp.Expr], Callable[[object, object], bool]] = {exp.EQ: operator.eq, exp.NEQ: operator.ne}
ORDERED: dict[type[exp.Expr], Callable[[float, float], bool]] = {exp.GT: operator.gt, exp.GTE: operator.ge, exp.LT: operator.lt, exp.LTE: operator.le}


class _Unknown(Exception):
    """The formula has a part this module does not evaluate: no note is made of a guess."""


def groups_note(model: Model, b: _Builder, x: Measure, formula: exp.Expr, insts: Mapping[Inst, str]) -> Note | None:
    """The note of a nested measure `x` whose `of` is `formula` over the columns of `insts`, in the inner statement of `b`:
    when the formula tests a measure, and is a value that counts (not 0, not empty) in a group no measure has rows for. A period that is no group
    ends a run too: `streak(orders = 0)` is asked by its condition alone."""
    runs = [n.expressions[0] for n in formula.find_all(exp.Anonymous) if n.name.lower() in RUNS]
    if not any(isinstance(n, (*COMPARED, *ORDERED, exp.Is, exp.Between)) and n.find(exp.Column) for n in formula.walk()):
        return None
    makers = [i for i in insts if b.makes_rows(i)]
    if any(_every(model, b, x, i) for i in makers):
        return None
    lifted = [i for i in insts if i not in makers and not _inside(b, i)]        # @ignore, @total: their values may be there where no group is
    zero: dict[str, Value] = {c: 0 if _aggregate(model, i) in ZEROS else None for i, c in insts.items()}
    tries = product((0, MUCH), repeat=len(lifted)) if len(lifted) <= MOST else [(v,) * len(lifted) for v in (0, MUCH)]
    try:
        if not any(_value(asked, {**zero, **dict(zip((insts[i] for i in lifted), some))}) for some in tries for asked in runs or [formula]):
            return None
    except _Unknown:
        return None
    rows = " or ".join(dict.fromkeys(_show(i) for i in makers or insts))
    return Note("NO_ROWS_NO_GROUP", f"{x.name}: a value of {', '.join(x.pers)} without rows of {rows} is no group, so it is not counted, though {x.of} is not 0 "
                f"{'there, and ends a run' if runs else 'there'}; {_advice(model, b, x)}")


def _inside(b: _Builder, i: Inst) -> bool:
    """Whether an instance that lifts `period` alone reads days inside it all the same (`x@ignore(period)@after(d)@before(e)`): it has a value
    only where a row of the period is, so where a group is."""
    p, cut = b.q.period, i.cut
    if p is None or cut is None or cut.first is None or PERIOD not in i.ignore or i.shift or i.life or i.windowed:
        return False
    return cut.first >= p[0] and min(cut.last or b.as_of, b.as_of) <= p[1] and b.makes_rows(replace(i, ignore=tuple(d for d in i.ignore if d != PERIOD)))


def _aggregate(model: Model, i: Inst) -> str:
    return i.per[1] if i.per else str(model.measures[i.measure].agg)


def _every(model: Model, b: _Builder, x: Measure, i: Inst) -> bool:
    """Whether the instance reads the table that has a row for every value of `per`: the entity's, the dimension's."""
    if len(x.pers) != 1 or b.nest(i):
        return False
    return b.fact(i).table == _table(model, x.pers[0])


def _table(model: Model, per: str) -> str | None:
    if per == ENTITY:
        return model.entity.table if model.entity else None
    return model.dimensions[per].table if per in model.dimensions else None


def _advice(model: Model, b: _Builder, x: Measure) -> str:
    """What to write instead: a count of the table that has every value; under a `period`, one that lifts it beside a window."""
    table = _table(model, x.pers[0]) if len(x.pers) == 1 else None
    if table is None:
        return "a value without rows has to come from a measure that has rows for it"
    count = next((n for n, m in model.measures.items() if m.agg == "count" and m.fact and not m.where and model.facts[m.fact].table == table), None)
    if count is None:
        return f"add to its formula a measure of the table {table}, a count of its rows (`{table} > 0 AND ...`)"
    if b.q.period is None:
        return f"add to its formula a measure of the table {table} (`{count} > 0 AND ...`)"
    return (f"add to its formula a measure of the table {table}: `{count} > 0 AND ...` without `period`; with one, `{count}@ignore(period) > 0 AND ...` "
            "beside a window over dates (`@last(n, day)`), whose groups `period` does not choose")


# ---- the formula over given values, as SQL has it: an empty value is neither true nor false

def _value(e: exp.Expr, given: Mapping[str, Value]) -> Value:
    match e:
        case exp.Column() if e.name in given:
            return given[e.name]
        case exp.Literal():
            return str(e.this) if e.is_string else float(e.this)
        case exp.Null():
            return None
        case exp.Boolean():
            return bool(e.this)
        case exp.Paren() | exp.Cast():
            return _value(e.this, given)
        case exp.Case():
            for branch in e.args["ifs"]:
                test = exp.EQ(this=e.this.copy(), expression=branch.this.copy()) if e.this else branch.this
                if _value(test, given):
                    return _value(branch.args["true"], given)
            return _value(e.args["default"], given) if e.args.get("default") else None
        case exp.If():
            return _value(e.args["true"] if _value(e.this, given) else e.args.get("false") or exp.Null(), given)
        case exp.Coalesce():
            return next((v for part in (e.this, *e.expressions) if (v := _value(part, given)) is not None), None)
        case exp.Nullif():
            a = _value(e.this, given)
            return None if a == _value(e.expression, given) else a
        case exp.Not():
            v = _value(e.this, given)
            return None if v is None else not v
        case exp.And() | exp.Or():
            a, b = _value(e.this, given), _value(e.expression, given)
            decides = isinstance(e, exp.Or)
            if any(v is not None and bool(v) is decides for v in (a, b)):
                return decides
            return None if a is None or b is None else not decides
        case exp.Is():
            return _value(e.this, given) is _value(e.expression, given)
        case exp.Neg():
            return None if (v := _value(e.this, given)) is None else -_number(v)
        case exp.Between():
            v, low, high = (_value(part, given) for part in (e.this, e.args["low"], e.args["high"]))
            return None if v is None or low is None or high is None else _number(low) <= _number(v) <= _number(high)
        case exp.Add() | exp.Sub() | exp.Mul() | exp.Div():
            return _arithmetic(e, _value(e.this, given), _value(e.expression, given))
        case _ if type(e) in COMPARED or type(e) in ORDERED:
            a, b = _value(e.this, given), _value(e.expression, given)
            if a is None or b is None:
                return None
            return COMPARED[type(e)](a, b) if type(e) in COMPARED else ORDERED[type(e)](_number(a), _number(b))
    raise _Unknown


def _arithmetic(e: exp.Expr, a: Value, b: Value) -> Value:
    if a is None or b is None or (isinstance(e, exp.Div) and not b):
        return None
    x, y = _number(a), _number(b)
    return x + y if isinstance(e, exp.Add) else x - y if isinstance(e, exp.Sub) else x * y if isinstance(e, exp.Mul) else x / y


def _number(v: Value) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    raise _Unknown
