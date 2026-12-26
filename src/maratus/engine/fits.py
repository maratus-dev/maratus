"""Engine: the fits over an answer's aggregates (lifetime_request.py)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..errors import QueryError
from ..lifetime import FitError
from ..lifetime_request import Unit, answer, histories, request_of
from ..notes import Note
from ..result import Result
from .answers import Answers
from .dated import as_loaded


class Fits(Answers):
    """A model fitted to what one request says of each entity."""

    @as_loaded
    def lifetime(self, measure: str, days: int, by: Sequence[str] = (), filters: dict[str, Any] | None = None, as_of: Any = None,
                 money: str | None = None, unit: Unit = "week", con: Any = None) -> Result:
        """How many more purchases the entities will make in the next `days`, and how many are still alive: BG/NBD fitted
        to each entity's history of `measure`'s rows (a base measure of a fact of events: its `where` says what a
        purchase is), one row per group of `by` with the entities, those with a repeat purchase, their expected purchases
        and the mean probability of being alive; with `money` (a sum over the same fact) the expected value too
        (Gamma-Gamma). The database counts the histories (one statement, `result.sql`); the fit reads those counts only.
        `filters` and `by` are of dimensions, as in a request; the parameters are one fit over all the entities read, in
        `notes`."""
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise QueryError("lifetime: days: how many days ahead, a whole number, at least 1")
        if unit not in ("day", "week"):
            raise QueryError(f"lifetime: unit: day or week, not {unit!r}")
        model, body = request_of(self.model, measure, by, filters, as_of, money)
        inner = type(self)(model, self.tables, self.con, self.dialect.name, {}, self.cache, check_keys=False, profile=self.profile)
        got = inner.run(body, con)
        assert got.dates is not None
        found = histories(got.rows, len(by), got.dates["as_of"], unit, money is not None)
        try:
            fitted = answer(found, by, days, unit, money is not None)
        except FitError as e:
            raise QueryError(f"lifetime: {e}") from e
        said = fitted.notes
        if by and self.model.min_group:
            said = (*said, Note("GUARD_OFF", f"the model's min_group ({self.model.min_group}) is not applied to the groups of a fit: "
                                                   "small groups are shown as they are"))
        return Result(fitted.columns, fitted.rows, (*got.notes, *said), got.sql, tuple(by), None, got.dates, got.snapshot)
