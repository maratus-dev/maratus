"""The note of an answer as of a past day that reads a table given by SQL (model/queries.py): as_of cuts the rows such a table
gives when a fact dates them, and does not reach inside its query, whose sums hold what came later too."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection

from .model import Model
from .notes import Note


def made_now(model: Model, read: Collection[str], as_of: dt.date) -> Note | None:
    """The note of the tables given by SQL among those a statement reads (recorded.py) whose rows are each made of several, for an
    answer as of a day before the last complete one; none for a query that takes the rows of one table as they are."""
    made = sorted({q.table for t in read if (q := model.queried(t)) is not None and q.gathers})
    if not made or as_of >= model.default_as_of():
        return None
    return Note("SQL_AS_OF_NOW", f"{', '.join(made)}: {'made' if len(made) == 1 else 'each made'} by the model's SQL from everything its tables hold now: as_of ({as_of}) "
                "does not reach inside the query, so its values hold what came after that day too; `groups` makes a table of the rows known by as_of")
