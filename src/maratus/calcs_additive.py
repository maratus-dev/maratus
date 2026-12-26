"""Whether a calculation that adds the answer's values up along its rows (running, payback) adds up something that adds up: a sum or a
count of rows, or sums and differences of them. A distinct count, a state (a stock read on a day), a ratio, a median or a quantile
over the rows so far is not the sum of their values over each row; the note names the measure that is (a window over dates)."""
from __future__ import annotations

from sqlglot import exp

from .builder import _Builder
from .model.durations import LONGEST
from .notes import Note
from .resolve import Inst


def _columns(node: exp.Expr) -> set[str]:
    return {c.name for c in node.find_all(exp.Column)}


def _nonlinear(x: exp.Expr, constant: set[str]) -> bool:
    """A quotient whose denominator, or a product whose two sides, read a measure that changes along the rows: a ratio of sums, not a sum.
    What is constant along the rows (a cohort's size along its weeks of life: `arpu` summed over weeks is the cumulative revenue per customer)
    may divide or multiply."""
    for node in x.walk():
        if isinstance(node, exp.Div) and not _columns(node.expression) <= constant:
            return True
        if isinstance(node, exp.Mul) and not (_columns(node.this) <= constant or _columns(node.expression) <= constant):
            return True
    return False


def not_additive(b: _Builder, kind: str, x: exp.Expr, insts: dict[Inst, str], constant: set[str]) -> Note | None:
    """RUNNING_NOT_ADDITIVE for `kind`(x) over the instances x reads, when its values do not add up along the rows; `constant`: the columns of
    the measures that do not change along them."""
    why: list[str] = []
    for i, alias in insts.items():
        if alias in constant:
            continue
        m = b.m.measures[i.measure]
        if m.on == "duration" and m.agg != "max" and m.agg != LONGEST and i.per is None:     # time of one day and time of the next add up
            continue
        if b.state(i):
            why.append(f"{i.measure} is a state (read: {m.on}), a stock on a day")
        elif m.agg not in ("sum", "count"):
            why.append(f"{i.measure} is a {str(m.agg).replace('_', ' ')}, which does not add up over rows")
        elif i.per is not None:
            why.append(f"{i.measure} is a nested measure (its values come from groups of an inner statement)")
    if not why and _nonlinear(x, constant):
        why.append("the formula is not a sum or a difference of sums and counts (a ratio, a product of measures that change along the rows)")
    if not why:
        return None
    names = list(dict.fromkeys(i.measure for i, alias in insts.items() if alias not in constant))
    over = (f"{names[0]}@to_date" if len(names) == 1 else f"the formula over {', '.join(n + '@to_date' for n in names)}")
    return Note("RUNNING_NOT_ADDITIVE", f"{kind}(...) adds up the values of its rows, and {'; '.join(dict.fromkeys(why))}: the sum of the rows' values is "
                f"not the measure over the rows so far; that is {over} (a window over dates up to each row's last day)")
