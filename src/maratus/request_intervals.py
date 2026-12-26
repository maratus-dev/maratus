"""The `intervals` key of a request: the level, the bootstrap's replicates, the scale."""
from __future__ import annotations

from typing import Any

from .errors import QueryError
from .renamed import key_now

MAX_REPLICATES = 1000         # the Poisson bootstrap's replicates: each multiplies the rows of the entities' totals


def _level(spec: Any) -> float:
    if spec is True:
        return 0.95
    if isinstance(spec, (int, float)) and not isinstance(spec, bool) and 0.5 <= spec <= 0.999:
        return float(spec)
    raise QueryError("intervals: expected true (95 % intervals from the entities' own totals), a level from 0.5 to 0.999 (0.9: 90 %), "
                     "{\"level\": 0.9, \"bootstrap\": 200} (the Poisson bootstrap), or false")


def _intervals(spec: Any) -> tuple[float | None, int | None]:
    """`intervals`: (level, replicates). True (95 %), the level (0.9: 90 %, from 0.5 to 0.999), or a mapping of `level`
    (95 % when absent) and `bootstrap` (the Poisson bootstrap, 20 to 1000 replicates; the delta method when absent);
    false or none: no intervals."""
    if spec is None or spec is False:
        return None, None
    if not isinstance(spec, dict):
        return _level(spec), None
    if extra := [k for k in spec if k not in ("level", "bootstrap", "scale")]:
        if now := key_now("intervals", str(extra[0])):
            raise QueryError(f"intervals: {now}")
        raise QueryError(f"intervals: unknown key {extra[0]!r}: `level` (0.95 when absent), `bootstrap` (the Poisson bootstrap) and `scale` "
                         "(\"log\": the delta method on the logarithm)")
    r = spec.get("bootstrap")
    if r is not None and (isinstance(r, bool) or not isinstance(r, int) or not 20 <= r <= MAX_REPLICATES):
        raise QueryError(f"intervals.bootstrap: a whole number from 20 to {MAX_REPLICATES} (200 is common), the replicates of the Poisson bootstrap")
    return _level(spec.get("level", True)), r


def _log_scale(spec: Any) -> bool:
    """`intervals: {scale: log}`: the interval taken on the logarithm of the measure (noise_log.py); `value`, the normal
    interval, when absent."""
    scale = spec.get("scale", "value") if isinstance(spec, dict) else "value"
    if scale not in ("value", "log"):
        raise QueryError(f"intervals.scale: \"value\" (the normal interval, the default) or \"log\" (taken on the logarithm: above 0 by itself, its "
                         f"longer side upwards), got {scale!r}")
    if scale == "log" and spec.get("bootstrap") is not None:
        raise QueryError("intervals: `scale` is the delta method's; the bootstrap's interval is its replicates' own values, in the measure's range by itself")
    return scale == "log"
