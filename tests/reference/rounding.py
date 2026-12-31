"""A measure's `round` in the rows of an answer (SEMANTICS section 5, "Rounded values")."""
from __future__ import annotations

import decimal
import math
from typing import Any

from .vocabulary import SHARE_ARGS, _named_compare


def places(measures, ref: str) -> int | None:
    """The decimal places of a measure as a request or a formula names it; a share and a relative change have none."""
    name, *mods = ref.split("@")
    named = [_named_compare(m) for m in mods]
    if any(SHARE_ARGS.fullmatch(m) for m in mods) or any(c is not None and c[0] == "relative_change" for c in named):
        return None
    return measures[name].places if name in measures else None


def rounded(v: Any, n: int | None) -> Any:
    """v to n places, a half away from zero, the half told in v written to six places more; one so large that a double holds no such place (2^52 / 10^n) as it is."""
    if n is None or v is None or not math.isfinite(v) or (n >= 0 and abs(v) >= 2 ** 52 // 10 ** n):
        return v
    with decimal.localcontext(prec=400):
        fine = decimal.Decimal(repr(float(v))).quantize(decimal.Decimal(1).scaleb(-n - 6), decimal.ROUND_HALF_UP)
        return float(fine.quantize(decimal.Decimal(1).scaleb(-n), decimal.ROUND_HALF_UP)) + 0.0


def as_shown(measures, names: list[str], columns: list[list], ranged: bool) -> list[list]:
    """The columns of an answer with the measures `names` first, then (`ranged`) the low and the high end of each: rounded."""
    out = list(columns)
    for j, name in enumerate(names):
        if (n := places(measures, name)) is not None:
            for c in (j, *((len(names) + 2 * j, len(names) + 2 * j + 1) if ranged else ())):
                out[c] = [rounded(v, n) for v in columns[c]]
    return out
