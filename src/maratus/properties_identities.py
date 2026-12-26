"""The identities of the modifiers that compare, as properties of one request (properties.py).

A reference that ends in `@delta`, `@relative_change` or `@share` is a formula of two references (SEMANTICS section 3), so its
column is that formula of their two columns in every row of the answer, wherever `as_of` falls: both sides are counted
up to it (section 2). Until 16 Dec 2026 a plain measure counted its rows after `as_of` and the current side of `@delta`
did not: as of 10 February, by month, `revenue@delta(-1, month)` was not `revenue - revenue@shift(-1, month)`.

- a comparison = its two columns: for each measure m of the request, `m@delta(-1, U)` is `m - m@shift(-1, U)`
  and `m@relative_change(-1, U)` that over `m@shift(-1, U)` (empty where it is 0 or empty); U the request's first
  calendar key that is a plain unit, else a month;
- a share added = the part over the whole: for each measure `m@A…@X` of the request, `m@A…@share(X)` is `m@A…@X / m@A…`
  (empty where the whole is 0 or empty).

A measure the engine refuses so (a shift on a funnel's step, a second shift) is not checked, with a note; nor is a
comparison under a trim or a cap whose threshold is read over both sides together (the note `TRIM_POOLED`): its two
columns keep a threshold each.
"""
from __future__ import annotations

from typing import Any

from .formula import parse_reference
from .model import Model, compare_of, is_share
from .model.refs import inverse_said
from .properties_ask import Request, _Ask, _same, _show, _value
from .reconcile import Outcome

UNITS = ("day", "week", "month", "quarter", "year")


def compared(ask: _Ask, model: Model, request: Request, measures: list[str]) -> Outcome | None:
    """`m@delta(-1, U)` and `m@relative_change(-1, U)` against the columns m and `m@shift(-1, U)`, U the unit of the breakdown."""
    unit = next((k for k in request.get("by") or [] if k in UNITS), "month")
    shift, delta_, change_ = (f"@{word}(-1, {unit})" for word in ("shift", "delta", "relative_change"))
    problems: list[str] = []
    notes: list[str] = []
    rows = 0
    for r in measures:
        mods = _mods(model, r)
        if mods is None or any(is_share(m) or compare_of(m) or m.startswith(("shift(", "parallel(")) for m in mods):
            continue
        asked = ask({**request, "measures": [r, r + shift, f"{r}{delta_}", f"{r}{change_}"]})
        if asked.error:
            (notes if asked.refused else problems).append(f"{r}{delta_}: {'not checked, ' if asked.refused else ''}{asked.error}")
            continue
        if asked.compiled is not None and any(getattr(n, "code", "") == "TRIM_POOLED" for n in asked.compiled.notes):
            notes.append(f"{r}{delta_}: not checked, a comparison reads a trim's threshold over both sides, its two columns each their own (TRIM_POOLED)")
            continue
        rows += len(asked.rows)
        for k, v in asked.keyed().items():
            now, then = v[r], v[r + shift]
            delta = None if now is None or then is None else now - then
            change = None if delta is None or not then else delta / then
            problems += _unlike(f"{r}{delta_}", k, v[f"{r}{delta_}"], delta, f"{r} - {r}{shift}")
            problems += _unlike(f"{r}{change_}", k, v[f"{r}{change_}"], change, f"({r} - {r}{shift}) / {r}{shift}")
    return Outcome("", rows, tuple(problems), tuple(notes), 0.0, 0.0) if rows or problems or notes else None


def shares(ask: _Ask, model: Model, request: Request, measures: list[str]) -> Outcome | None:
    """`m@A…@share(X)` against the columns `m@A…@X` and `m@A…`."""
    problems: list[str] = []
    notes: list[str] = []
    rows = 0
    for r in measures:
        mods = _mods(model, r)
        if not mods or any(is_share(m) or compare_of(m) for m in mods) or mods[-1] in mods[:-1] or inverse_said(mods[-1]):
            continue
        whole = r[:r.rindex("@")]
        share = f"{whole}@share({mods[-1]})"
        asked = ask({**request, "measures": [r, whole, share]})
        if asked.error:
            (notes if asked.refused else problems).append(f"{share}: {'not checked, ' if asked.refused else ''}{asked.error}")
            continue
        rows += len(asked.rows)
        for k, v in asked.keyed().items():
            part, of = v[r], v[whole]
            problems += _unlike(share, k, v[share], None if part is None or not of else part / of, f"{r} / {whole}")
    return Outcome("", rows, tuple(problems), tuple(notes), 0.0, 0.0) if rows or problems or notes else None


def _mods(model: Model, ref: str) -> tuple[str, ...] | None:
    """The modifiers of a request's measure, in its order; None when it is not one reference."""
    parsed = parse_reference(ref, frozenset(model.measures))
    return None if parsed is None else parsed.mods


def _unlike(ref: str, key: tuple[Any, ...], have: Any, want: Any, formula: str) -> list[str]:
    return [] if _same(have, want) else [f"{ref}: row {_show(key)}: {_value(have)}, but {formula} is {_value(want)}"]
