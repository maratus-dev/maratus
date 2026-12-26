"""Whether enough entities stand behind the interval of a nested measure (docs/design/noise.md, step 25).

An average or a sum over groups has the normal interval of a sum of its entities' pulls. How often it holds the truth is a
matter of how many entities there are in the row, all of its groups together, and hardly of how many are in each: 200 groups
of two hold it as 20 groups of twenty do, 12 groups of two do not. Below SMALL entities the interval is kept, and a note
names the measure and the rows (INTERVAL_FEW_ENTITIES, counted in the statement `run` sends: probe.py), or, where the
statement does not count them, the note NOISE says the rule once."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .model import Model
from .notes import Note

SMALL = 100
ALONE = 5          # a count of values or of groups: how many of them one entity alone holds, at least (step 29)
EACH = 30          # ... and how many entities to a value say that all of them are found, where none is held by one alone
GIVEN = "of such intervals of a cap in the formula stated at 95 % 82 to 87 % held the truth in simulations, 0.7 to 0.8 as wide as it takes"
LONE = ("nearly every value has been found, and nearly nothing moves the number in this draw, though the next may find one more: of such intervals stated at 95 % 87 to 100 % held in "
        "simulations")
BARE = ("what another draw would add or lose cannot be read from this one: an interval of no width held the expected number in none of the simulations where a value was missing, and "
        "nothing in the draw tells them from the others")
TIED = ("of such intervals stated at 95 % as few as 33 % held the truth in simulations of 400 entities, whether trimmed or capped, by the delta method and by the bootstrap alike, "
        "beside a wide gap as few as 5 %, and in a comparison with another period 94 % or more, both sides cut at one threshold")
HELD = "of such intervals stated at 95 % as few as 82 % held the truth with 20 of them in simulations of skewed values, 89 % with 60, 90 % with 100, 93 % with 600"


@dataclass(frozen=True, slots=True)
class Small:
    """A measure whose rows are looked at in the statement `run` sends: its column of the answer's own statement that is 1 in
    a row with fewer than SMALL entities behind it (`alone`: with fewer than ALONE values, or groups, on one entity alone; `bare`: with none, and no interval; `tied`: whose trim's threshold sits between tied scores, builder/noise_tied.py),
    and what the note says of it."""
    measure: str
    column: str
    entities: str
    level: float
    what: Literal["few", "alone", "bare", "tied"] = "few"


def small_words(model: Model, measures: Sequence[str], replicates: bool = False) -> list[str]:
    """What NOISE says of the measures over groups when the statement does not count the entities behind their rows."""
    if not measures:
        return []
    entities = model.entity.table if model.entity else "entities"
    alone = "; by the bootstrap an average of a formula also where the groups have about one each: 86 to 90 %, however many the groups" if replicates else ""
    return [(f"{', '.join(measures)}: over groups; in a row with fewer than {SMALL} {entities} behind it, all of its groups together, the interval may be "
             f"too narrow ({HELD}{alone}); this answer does not count them")]


def alone_words(measures: Sequence[str]) -> list[str]:
    """What NOISE says of the counts of values and of groups when the statement does not count those that one entity alone holds."""
    return [(f"{', '.join(measures)}: both ends empty in a row where none of the values (or groups) counted stands on one unit alone, there are fewer than {EACH} units to a value and nothing "
             f"else moves the measure ({BARE}); where fewer than {ALONE} do the interval may be too narrow ({LONE}); this answer does not count them")] if measures else []


def small_notes(small: Sequence[Small], values: Sequence[Any]) -> list[Note]:
    """INTERVAL_FEW_ENTITIES (INTERVAL_FEW_ALONE, INTERVAL_TIED_THRESHOLD) per measure with such rows (`values`: per measure, their number and that of its rows with an interval; `bare`:
    with a value)."""
    out = []
    for j, s in enumerate(small):
        few, rows = int(values[2 * j] or 0), int(values[2 * j + 1] or 0)
        if few and s.what == "tied":
            out.append(Note("INTERVAL_TIED_THRESHOLD", f"{s.measure}: its {s.level * 100:g} % interval may be far too narrow in {few} of {rows} rows: the threshold of its trim or "
                            f"cap sits there between scores that many {s.entities} share, or near a gap in them, and jumps from one to the next with another draw of them ({TIED})"))
        elif few and s.what == "alone":
            out.append(Note("INTERVAL_FEW_ALONE", f"{s.measure}: its {s.level * 100:g} % interval may be too narrow in {few} of {rows} rows: fewer than {ALONE} of the values "
                            f"(or groups) it counts stand on one of {s.entities} alone there ({LONE})"))
        elif few and s.what == "bare":
            out.append(Note("INTERVAL_FEW_ALONE", f"{s.measure}: no {s.level * 100:g} % interval in {few} of {rows} rows, both ends empty: none of the values (or groups) it counts stands on one "
                            f"of {s.entities} alone there, and there are fewer than {EACH} {s.entities} to a value ({BARE})"))
        elif few:
            out.append(Note("INTERVAL_FEW_ENTITIES", f"{s.measure}: its {s.level * 100:g} % interval may be too narrow in {few} of {rows} rows: fewer than {SMALL} "
                            f"{s.entities} stand behind the value there, all of its groups together ({HELD})"))
    return out
