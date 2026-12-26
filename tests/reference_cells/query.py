"""One request over one model and one Data: its state. The methods are the mixins, one per topic."""
from __future__ import annotations

import datetime as dt
from typing import Any

from maratus.model import Model

from .answers import _Answers
from .cells import _Cells
from .contexts import _Inst, _InstResult, _Ref
from .data import Data
from .keys import _Keys
from .periods import _Calendar, _parse_span
from .references import _References
from .values import Allowed, NotCovered, _allowed, _convert_allowed


class _Query(_Keys, _References, _Cells, _Answers):
    """One request over one model and one Data, evaluated by brute force."""

    def __init__(self, model: Model, data: Data, req: dict[str, Any]):
        self.m, self.data, self.req = model, data, req
        self.cal = _Calendar.of(model)
        self._check_keys()
        self.by: list[str] = list(req.get("by") or [])
        if len(set(self.by)) != len(self.by):
            raise NotCovered("a key listed twice in by")
        self.as_of = self._as_of()
        self.period = _parse_span(req.get("period"), self.as_of, self.cal)
        self.cohort = _parse_span(req.get("cohort"), self.as_of, self.cal)
        self._date_cache: dict[str, bool] = {}
        self.filters: list[tuple[str, Allowed]] = []
        asked = req.get("filters") or {}
        for d, spec in asked.items():
            if d in ("or", "and"):
                continue
            if d in model.parameters:
                raise NotCovered(f"parameter {d}")
            if d not in model.dimensions and d in model.calendar.units:
                raise NotCovered(f"a filter on a calendar key: {d}")
            a = _convert_allowed(_allowed(spec), self._date_dim(d))
            self.filters.append((d, a))
        self.joined = {k: parts for k, parts in asked.items() if k in ("or", "and")}       # the conditions over several dimensions
        self.formulas: dict[str, str] = dict(req.get("formulas") or {})
        self.guards = req.get("guards", True) is not False
        self.fill = req.get("fill", True) is not False
        self.fill_named = req["fill"] if isinstance(req.get("fill"), list) else []      # their declared values are rows too
        self.entities = model.entity
        self.request_anchor = self._req_anchor()
        self._dim_cache: dict[tuple[int, str, str], Any] = {}
        self._anchor_cache: dict[tuple[int, str, str], dt.date | None] = {}
        self._ref_cache: dict[str, _Ref] = {}
        self._results: dict[_Inst, _InstResult] = {}
        self._instances: list[_Inst] = []
        self._known = frozenset([*model.measures, *self.formulas])
        self._by_kinds = {name: self._key_kind(name) for name in self.by}
        self._filter_dims = frozenset([*(d for d, _ in self.filters), *self._joined_dims(self.joined)])
