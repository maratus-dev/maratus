"""The intervals of a difference's rows from the rows of its statement that hold the noise (`__step` -1): by the delta method
(difference_noise.py, a row's variances; difference_split_noise.py, a split's pieces) or by the Poisson bootstrap
(difference_boot.py, a row's replicates)."""
from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from typing import Any

from . import difference_noise
from .difference_boot import Bounds, Draws
from .difference_noise import DifferenceNoise
from .difference_split import Terms, Value
from .difference_split_noise import formula_variances, mix_variances

Key = tuple[Any, ...]


class Spreads:
    """Each number's and each piece's interval in a row. `rows`: the noise rows, (row key, the columns after its flags);
    `cells`: each row's steps' values (the measure, its terms); `present`: whether a step has the row; `splits`: the
    split rows' pieces."""

    def __init__(self, noise: DifferenceNoise, k: int, parts: Sequence[int], terms: Terms | None, rows: Sequence[tuple[Key, Sequence[Any]]],
                 cells: dict[Key, list[tuple[Value, ...]]], present: dict[Key, list[bool]], splits: dict[Key, list[list[Fraction]]], width: int):
        self.noise, self.k, self.parts, self.terms, self.cells, self.width = noise, k, list(parts), terms, cells, width
        self.variances: dict[Key, tuple[Any, ...]] = {}
        self.draws: Draws | None = None
        self.numbers: dict[Key, list[Bounds]] = {}
        if noise.replicates is not None:
            drawn: dict[Key, dict[int, Sequence[Any]]] = {}
            for key, extra in rows:
                drawn.setdefault(key, {})[int(extra[0])] = extra[1:]
            self.draws = Draws(noise, k, parts, drawn, cells, present)
        else:
            self.variances = {key: tuple(extra) for key, extra in rows}
        self.pieces, self.split_why = self._pieces(splits) if terms is not None else ({}, None)

    def number(self, key: Key, c: int, value: float | None) -> Bounds:
        """Number c's interval in the row (the start, each part, the end, the whole difference)."""
        if self.draws is not None:
            if value is None:
                return None, None
            if key not in self.numbers:
                self.numbers[key] = self.draws.numbers(key)
            return self.numbers[key][c]
        got = self.variances.get(key)
        return difference_noise.interval(value, 0.0 if got is None else got[c], self.noise, c)

    def _pieces(self, splits: dict[Key, list[list[Fraction]]]) -> tuple[dict[Key, list[list[Bounds]]], str | None]:
        """Per split row, each piece's interval, and why the rows have none when that is known only from the rows (an
        entity in two groups of a mix, by the delta method)."""
        assert self.terms is not None
        if self.noise.split_why is not None:
            return {}, self.noise.split_why
        groups = [key for key in self.cells if not any(key[self.width:])]
        if self.draws is not None:
            return {key: got for key in splits if (got := self.draws.pieces(self.terms, key, groups)) is not None}, None
        variances = self._variances(splits, groups)
        if isinstance(variances, str):
            return {}, variances
        out: dict[Key, list[list[Bounds]]] = {}
        for key, split in splits.items():
            if (v := variances.get(key)) is not None:
                out[key] = [[difference_noise.spread(float(x), v[i][j], self.noise.level) for j, x in enumerate(row)] for i, row in enumerate(split)]
        return out, None

    def _variances(self, splits: dict[Key, list[list[Fraction]]], groups: list[Key]) -> dict[Key, list[list[float | None]]] | str:
        """By the delta method, each split row's pieces' variances (difference_split_noise.py), or why there are none."""
        assert self.terms is not None
        out: dict[Key, list[list[float | None]]] = {}
        if self.terms.mode == "formula":
            for key in splits:
                got = formula_variances(self.terms, [list(c[1:]) for c in self.cells[key]], self.parts, self.noise, self.variances.get(key), self.k)
                if got is not None:
                    out[key] = got
            return out
        for key in splits:          # the totals row
            mixed, why = mix_variances([([(x[1], x[2]) for x in self.cells[g]], self.variances.get(g)) for g in groups], self.variances.get(key),
                                       self.parts, self.noise, self.k)
            if why is not None:
                return why
            if mixed is not None:
                out[key] = mixed
        return out
