"""The notes of a share of a total (`revenue@share(category)`, `revenue / revenue@total(category)`) that is another number than it seems.

SHARE_OF_FILTERED: a measure divided by its own total over a dimension (`revenue / revenue@total(category)`) in a request that filters
that dimension. The total is one of the answer: it is counted under the request's filters as every measure is, so the share is of the
categories the filter keeps (1 when it keeps one), where DAX's ALL lifts the filter too. Both are questions people ask, and the number does
not say which one it answers; @ignore(category) asks the other. Not said of an experiment's lift: it divides by the control's own value, and the
filter on the variant is the experiment's list of its variants, not a part the reader asked for.

SHARE_ALWAYS_ONE: a share of a dimension the answer is not broken down by: a row is its own total."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlglot import exp

from .builder import _Builder
from .model import EVERY
from .notes import Note
from .resolve import Inst, _show


def _cut(b: _Builder, i: Inst) -> dict[str, str]:
    """The dimensions whose request filters cut the instance (not those its @ignore lifts), each with the filter in words."""
    out = {d: a.text(d) for d, a in (*b.filters(i), *b.on_axes(i), *b.on_parts(i))}
    for _, w in b.filter_trees(i):
        for d in w.dims():
            out.setdefault(d, f"a condition of `where` on {d}")
    return out


def _over(b: _Builder, part: Inst, whole: Inst) -> list[str]:
    """The dimensions `whole` is the total over and `part`, the same measure, is not: those it names, or with a bare @total the keys of `by`."""
    if part.measure != whole.measure or part.per != whole.per or not whole.whole:
        return []
    named = b.q.by if whole.whole == (EVERY,) else whole.whole
    return [d for d in named if d not in part.whole and part.whole != (EVERY,)]


def filtered_total_notes(b: _Builder, exprs: Sequence[tuple[str, exp.Expr]], insts: Mapping[Inst, str]) -> None:
    """One note per share and dimension, whatever stands around the division (a formula of the request or of the model, nullif, a guard)."""
    read = {a: i for i, a in insts.items()}
    variant = None if b.m.trial is None else b.m.trial.name
    for name, e in exprs:
        said: set[tuple[Inst, str]] = set()
        for division in e.find_all(exp.Div):
            parts = [read[c.name] for c in division.this.find_all(exp.Column) if c.name in read]
            for whole in (read[c.name] for c in division.expression.find_all(exp.Column) if c.name in read):
                cut = _cut(b, whole) if whole.whole else {}
                for d in dict.fromkeys(d for part in parts for d in _over(b, part, whole) if d in cut and d != variant):
                    if (whole, d) in said:
                        continue
                    said.add((whole, d))
                    b.notes.append(Note("SHARE_OF_FILTERED", f"{name}: a share of {_show(whole)}, and the request filters {d} ({cut[d]}): the total "
                                        f"counts only what that filter keeps, not every {d}; for the share of all divide by {_show(whole)}@ignore({d})"))


def own_total_notes(b: _Builder, shares: Mapping[str, tuple[str, ...]]) -> None:
    """`shares`: each @share(...) of dimensions as written, with them (Resolver.shares)."""
    for word, dims in shares.items():
        if not any(d in b.q.by for d in dims):
            b.notes.append(Note("SHARE_ALWAYS_ONE", f"{word}: always 1, because the answer is not broken down by {', '.join(dims)}: a row is its own total"))
