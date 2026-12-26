"""Golden numbers: a control whose rows come from outside (`expect`: a Stripe export, an investor update), and, when the
engine misses them, the variants of the control's measure that meet them (docs/design/difference.md, "Golden numbers").

A variant differs from the control's measure in one definition, as one step of a difference would: one of its modifiers
left out, one filter modifier of the model added, or another base measure of the same fact and aggregation in its place
(another expression, condition or date: net against gross, paid against created). The difference between the two has one
part, that difference, so the variant's words are the explanation. Nothing is chosen: the variants that meet the rows
are named, and the model stays as it is.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .formula import parse_reference
from .model import Model

MAX_VARIANTS = 24            # requests asked per missed control, at most


@dataclass(frozen=True, slots=True)
class Variant:
    reference: str           # the measure reference asked instead of the control's
    words: str               # what it changes, in words


def variants(model: Model, request: dict[str, Any]) -> list[Variant]:
    """The variants of a request's one measure, or none (several measures, formulas, a name that is no reference)."""
    measures = request.get("measures") or []
    if len(measures) != 1 or request.get("formulas") or not isinstance(measures[0], str):
        return []
    ref = parse_reference(measures[0], frozenset(model.measures))
    if ref is None:
        return []
    m = model.measures[ref.name]
    out = [Variant(_ref(ref.name, ref.mods[:i] + ref.mods[i + 1:]), f"without @{mod}") for i, mod in enumerate(ref.mods)]
    out += [Variant(_ref(ref.name, (*ref.mods, name)), f"with @{name}" + (f" ({mod.description})" if mod.description else ""))
            for name, mod in model.modifiers.items() if mod.kind == "filter" and name not in ref.mods]
    if m.base:
        out += [Variant(_ref(o.name, ref.mods), f"{o.name} in place of {ref.name}: {_what(o)}") for o in model.measures.values()
                if o.name != m.name and o.base and o.fact == m.fact and o.agg == m.agg and not o.funnel]
    return out[:MAX_VARIANTS]


def _ref(name: str, mods: tuple[str, ...]) -> str:
    return "@".join((name, *mods))


def _what(m: Any) -> str:
    """A base measure in words: its aggregation and expression, its condition, the date it follows."""
    out = f"{m.agg} of {m.expr or '*'}"
    out += f" where {m.where}" if m.where else ""
    return out + (f", dated by {m.date}" if m.date else "")


EMPTIED = ("NO_LINK", "AFTER_AS_OF")      # notes of a measure empty in every row: a request that answers nothing
MAX_EXAMPLES = 50


def examples(model: Model, passed: Mapping[str, bool], compile_: Callable[[dict[str, Any]], Any], search: str | None = None,
             limit: int = MAX_EXAMPLES) -> tuple[list[dict[str, Any]], list[str]]:
    """Worked requests for an assistant (docs/design/nearest.md, "Worked examples"): the controls that passed (`passed`:
    a control's name -> whether its rows equal the reference's on this database) and the saved requests whose compile
    empties no measure; `search` keeps those whose name, question or measures contain the text, case aside. With notes."""
    out: list[dict[str, Any]] = []
    for c in model.controls.values():
        if passed.get(c.name):
            checked = (f"its rows equal numbers from outside{': ' + c.source if c.source else ''}" if c.expect is not None
                       else "its rows equal a query written by hand")
            out.append({"name": c.name, "kind": "control", "question": c.description or c.name, "request": c.request, "checked": checked})
    for s in model.saved.values():
        if s.dates is not None:                # a feature table, not a request of `query`
            continue
        try:
            compiled = compile_(s.request)
        except Exception:  # noqa: BLE001, S112 — a saved request that no longer compiles here is no example
            continue
        if not any(getattr(n, "code", None) in EMPTIED for n in compiled.notes):
            out.append({"name": s.name, "kind": "saved", "question": s.description or s.name, "request": s.request, "checked": "saved in the model"})
    if search:
        t = search.lower()
        out = [e for e in out if t in e["name"].lower() or t in e["question"].lower() or any(t in str(m).lower() for m in e["request"].get("measures") or [])]
    notes = []
    left = sorted(n for n, ok in passed.items() if not ok)
    if left:
        notes.append(f"{len(left)} control(s) left out, their rows differ or their query failed on this database: {', '.join(left[:10])}")
    if len(out) > limit:
        notes.append(f"only the first {limit} of {len(out)}: narrow `search`")
    return out[:limit], notes
