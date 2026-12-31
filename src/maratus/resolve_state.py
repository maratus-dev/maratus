"""What a Resolver holds (the model, the instances found, the notes) and the method its mixins call on the class above them."""
from __future__ import annotations

import datetime as dt

from sqlglot import exp

from .model import Model
from .notes import Note
from .resolve_inst import Inst, _Ctx


class ResolverState:
    """What a Resolver holds, and what its mixins call on each other."""

    def __init__(self, model: Model, guards: bool = True, period: tuple[dt.date, dt.date] | None = None,
                 request: tuple[tuple[str, ...], tuple[str, ...]] | None = None):
        """`period`: the request's, the length of shift(n, period); `request`: the dimensions of its breakdown and of
        its filters, which a fact with `unlinked: whole` takes whole (@total, @ignore) where it cannot reach them."""
        self.model, self.guards, self.period, self.request = model, guards, period, request
        self.names = frozenset(model.measures)
        self.insts: dict[Inst, str] = {}
        self.notes: list[Note] = []
        self.shares: dict[str, tuple[str, ...]] = {}      # each share of dimensions as written -> them (filtered_totals.own_total_notes)
        self.compares: dict[str, exp.Expr] = {}   # each comparison as written -> its shifted side (idle_shifts.py)
        self.unit_checked: set[str] = set()       # the formulas whose units were checked (UNITS_MIXED)

    def alias(self, inst: Inst) -> str:
        return self.insts.setdefault(inst, f"c{len(self.insts)}")

    def _ref(self, name: str, mods: list[str], ctx: _Ctx, stack: tuple[str, ...], raw: bool = False) -> exp.Expr:
        """The measure's expression in a context (resolve.Resolver)."""
        raise NotImplementedError
