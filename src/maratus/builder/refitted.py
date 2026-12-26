"""A forecast, a projection, a survival curve or the value expected(x, n) under the bootstrap, fitted again to every replicate's rows (`intervals` with
`bootstrap`; docs/design/noise.md, step 21).

Their windows, sums and fits are computed over the answer's rows in steps of their own, which the replicates' formulas do
not read. Here the steps are written once more, as one WITH, over the rows of every replicate (`ba`: the answer's rows R
times, each instance its value in the replicate, the replicate's number a key every window restarts on), and `be` holds
each measure's value per row and replicate. A score, its flag and band (zscore, anomaly, expected_low, expected_high) and a backtest's
error are not among them: they
measure how far a value is from what was expected, and a replicate moves its values by the draw's noise once more, so it
finds larger distances (and wider spreads) than the answer's: the replicates lie to one side of the value."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlglot import exp

from ..calc_words import _calc
from .noise_kinds import BOOT, NOTHING_READ, READ_BEFORE

REPLICATE = "__r"
SCORED = ("a score, its flag or band, or a backtest's error measures how far values are from what was expected: a replicate's values hold the draw's noise "
          "once more, so its distances and spreads are not the answer's")
FITTED = ("forecast", "projected", "survival", "expected")
BESIDE = ("running", "first", "rank", "previous", "next", "average", "complete", "elapsed")


@dataclass(frozen=True, slots=True)
class RowsAgain:
    """The measures' formulas before their windows over the rows, the columns of those rows, and the windows written over
    another CTE of them: (measures, CTE) -> (their CTEs, the last one's name, whether one is recursive, the formulas over it)."""
    formulas: dict[str, exp.Expr]
    have: list[str]
    run: Callable[[list[str], str], tuple[list[exp.CTE], str, bool, dict[str, exp.Expr]]]

    def _kinds(self, measure: str) -> set[str]:
        e = self.formulas.get(measure)
        calls = [c for n in e.walk() if (c := _calc(n)) is not None] if e is not None else []
        return {"expected" if c.anomaly is not None and c.anomaly.kind == "expected" else c.kind for c in calls}

    def fits(self, measure: str) -> bool:
        """Whether the measure holds a fit computed again per replicate, and beside it only calculations that can be."""
        kinds = self._kinds(measure)
        return any(k in FITTED for k in kinds) and all(k in FITTED or k in BESIDE for k in kinds)

    def forecast(self, measure: str) -> bool:
        """Whether the measure is asked for periods to come: its interval is the fit's, not that of the value to come."""
        return bool(self._kinds(measure) & {"forecast", "projected"})

    def projected(self, measure: str) -> bool:
        """Whether the measure is a projection, whose total rows are sums of its rows (projected_totals.py)."""
        return "projected" in self._kinds(measure)

    def why(self, measure: str, why: str) -> str:
        """Why a measure whose steps are not read has no interval, more closely than `why` says it (READ_BEFORE; NOTHING_READ where
        the formula holds nothing else)."""
        if not why.startswith((READ_BEFORE, NOTHING_READ)):
            return why
        if self._kinds(measure) & {"anomaly", "backtest"}:
            return SCORED
        return f"a forecast, a projection, a survival curve or an expected value: fitted to the rows a step before; {BOOT}" if self.fits(measure) else why
