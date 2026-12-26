"""A like-for-like split (`mix_rate`, `drivers`): a measure written with `@same_entities(n, unit)`.

The two periods of a split are two requests. The one over `period` compares it with the period n units away, as the measure
says; the one over the period compared with has `period` as its other period, n units the other way: the same entities,
present in both. The shift the measure names must be the shift of the split (an entity present in two other periods is
not the one the split compares); the intervals of a split are not built for it."""
from __future__ import annotations

import re
from typing import Any

from .errors import Conflict
from .model import SAME

LIKE = re.compile(rf"@{SAME}\((-?[1-9]\d{{0,3}}), ([a-z_]+)\)", re.IGNORECASE)


def sides(common: dict[str, Any], moved: tuple[int, str], intervals: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The request of the period compared with and of `period`, their `@same_entities(n, unit)` as the split's shift says."""
    texts = [*common["measures"], *common.get("formulas", {}).values()]
    found = [m for t in texts if isinstance(t, str) for m in LIKE.finditer(t)]
    if not found:
        return common, common
    if intervals is not None:
        raise Conflict(f"mix_rate: intervals of a like-for-like split (@{SAME}) are not built: the noise of the entities present in both periods is not read")
    for m in found:
        if (int(m[1]), m[2].lower()) != moved:
            raise Conflict(f"mix_rate: {m[0]} names another period than the one compared with, {moved[0]} {moved[1]}: the entities present in both of "
                           f"these two periods are the ones the split compares")

    def back(text: Any) -> Any:
        return LIKE.sub(lambda m: f"@{SAME}({-int(m[1])}, {m[2]})", text) if isinstance(text, str) else text
    other = {**common, "measures": [back(t) for t in common["measures"]], "formulas": {k: back(v) for k, v in common.get("formulas", {}).items()}}
    return other, common
