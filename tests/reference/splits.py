"""A group's part of a ratio's change, `agg: mix` and `agg: rate` of a nested measure, as SEMANTICS section 5 words it: from the shares and the ratios
of a group and of the whole in the two periods, written here as a formula of the reference (the engine's is another one, in model/splits.py)."""
from __future__ import annotations

import re
from typing import Any

from .vocabulary import NAMED_COMPARE, Refused, scan_refs


def split_of(model: Any, x: Any) -> tuple[str, list[str], str, str, str]:
    """(the ratio's name, the modifiers on it, the shift, the text of one group's part, the text of its size) of a split."""
    ratio, *mods = str(x.of).split("@")
    delta = next((m for m in mods if (c := NAMED_COMPARE.fullmatch(m)) and c[1].lower() == "delta"), None)
    y = model.measures[ratio]
    fraction = re.fullmatch(r"(.+?)\s*/\s*(?:nullif\((.+),\s*0\)|([^/]+))", (y.expr or "").strip(), re.DOTALL | re.IGNORECASE) if y.agg is None else None
    if delta is None or fraction is None:
        raise Refused("a mix or a rate of what is not the change of a ratio")
    own = [m for m in mods if m != delta]
    shift = delta.lower().replace("delta", "shift")
    whole = f"total({', '.join(x.pers)})"

    def read(text: str, *more: str) -> str:
        out, last = [], 0
        for start, end, name, had in scan_refs(text, model.measures):
            out += [text[last:start], "@".join([name, *had, *own, *more])]
            last = end
        return f"({''.join(out)}{text[last:]})"
    a, b = fraction[1], fraction[2] or fraction[3]
    sides = []
    for when in ((), (shift,)):
        part, base, all_part, all_base = read(a, *when), read(b, *when), read(a, *when, whole), read(b, *when, whole)
        sides.append({"share": f"(coalesce({base}, 0) / nullif({all_base}, 0))", "ratio": f"({part} / nullif({base}, 0))", "all": f"({all_part} / nullif({all_base}, 0))",
                      # what it holds of the whole's ratio without a share of its base
                      "bare": f"(CASE WHEN coalesce({base}, 0) = 0 THEN coalesce({part}, 0) / nullif({all_base}, 0) ELSE 0 END)"})
    now, then = sides
    if x.split == "rate":
        text = (f"CASE WHEN {now['all']} IS NOT NULL AND {then['all']} IS NOT NULL THEN coalesce(({now['ratio']} - {then['ratio']}) * "
                f"({now['share']} + {then['share']}) / 2, 0) END")
        size = f"coalesce(abs({now['ratio']}) + abs({then['ratio']}), 0) * (abs({now['share']}) + abs({then['share']})) / 2"
    else:
        ratio_now, ratio_then = (f"coalesce({p['ratio']}, {q['ratio']}, 0)" for p, q in ((now, then), (then, now)))
        text = (f"({now['share']} - {then['share']}) * (({ratio_now} + {ratio_then}) / 2 - ({now['all']} + {then['all']}) / 2) + {now['bare']} - {then['bare']}")
        size = (f"(abs({now['share']}) + abs({then['share']})) * ((abs({ratio_now}) + abs({ratio_then})) / 2 + (abs({now['all']}) + abs({then['all']})) / 2) "
                f"+ abs({now['bare']}) + abs({then['bare']})")
    return ratio, own, shift, text, size


def added_up(parts: list[float | None], sizes: list[float | None]) -> float | None:
    """The groups' parts added up: 0 where they cancel, no more than 1e-10 of their sizes left (SEMANTICS section 5)."""
    held = [v for v in parts if v is not None]
    if not held:
        return None
    return 0.0 if abs(sum(held)) <= 1e-10 * sum(v for v in sizes if v is not None) else sum(held)
