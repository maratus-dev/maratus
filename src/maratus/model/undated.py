"""A fact without a date (`accounts: {table: account, entity: client_id}`): its rows are on no day
(docs/design/undated-facts.md). What a model would read on a row's day is refused here, when the model is read."""
from __future__ import annotations

from typing import Any

from .objects import ModelError

# the keys of a fact that read its rows' day, and why
READS_THE_DAY = (("time", "a time of day is a moment of a day"), ("dates", "another date of a row is a date of a dated row"),
                 ("previous", "the previous row is the one before it in time"), ("next", "the next row is the one after it in time"),
                 ("ties", "it orders the rows of one moment"),
                 ("row_number", "the rows are numbered in time"), ("counters", "a counter grows in time"), ("watermark", "the last day of the data is the day of its latest row"), ("loaded_at", "a late row is late for its day"),
                 ("freshness", "the freshness is that of the rows of its days"), ("needs_period", "a period keeps none of its rows"))


def _undated(name: str, v: dict[str, Any]) -> None:
    """Refuse a key of the fact that reads its rows' day: it has none."""
    for key, why in READS_THE_DAY:
        if v.get(key) not in (None, False):
            raise ModelError(f"fact {name}: a fact without `date` has no day: `{key}` ({why}) needs one; give the fact `date` or drop `{key}`")


def no_day(what: str, fact: str, why: str) -> ModelError:
    """The refusal of something that reads a row's day, on a fact without a date."""
    return ModelError(f"{what}: {fact} has no date ({why}); a fact without `date` has rows on no day")
