"""What the statement `run` sends counts beside the answer for a note of what its numbers are easily read for (docs/design/warnings.md):
each a sub-select of one row in the probe (probe.py), written by statement_warned.py, and the note its counts give."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from string import ascii_lowercase
from typing import Any, Literal, TypeAlias, assert_never

from sqlglot import exp

from .model.facts import Reset
from .notes import Note, Unsaid

EMPTY_SHARE = 0.05       # empty values below this share are not said: a mean moves little by them (Schafer 1999: 5 % or less is inconsequential)
APART = 0.05             # a group is named when the part of its rows with a value is less than the whole answer's by more than this
BEYOND = 1000            # the rows after `limit` looked at for those equal to its last one: the database still keeps the first rows only

End: TypeAlias = Literal["drop_above", "drop_below", "drop_largest"]            # what a trim leaves out


@dataclass(frozen=True, slots=True)
class Summed:
    """A nested sum of a distinct count (`players` per day, added up). Counts: its values over the rows of the breakdown added up, and those of
    the distinct count itself in the same rows."""
    measure: str
    of: str
    per: tuple[str, ...]
    keyed: bool                # in several rows, by the keys of the breakdown
    counts: int = field(default=2, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        added, distinct = values
        if added is None or distinct is None or not added > distinct:
            return None
        per = " and ".join(self.per)
        return Note("DISTINCT_SUMMED", f"{self.measure}: {added:,}{' in the rows of the breakdown together' if self.keyed else ''}, where {self.of} itself counts {distinct:,}: one met in several "
                                       f"values of {per} is added once for each of them, so this is no distinct count; ask {self.of} for that")


@dataclass(frozen=True, slots=True)
class Skipped:
    """An average, a median or a quantile whose rows may have no value. Counts: the rows it reads, and those of them with a value.
    Any measure of a column with codes of missing answers (`codes`), its rows without a value said however few."""
    measure: str
    agg: str
    fact: str
    codes: str = ""            # -88, -99 of spend
    keys: tuple[str, ...] = ()       # of a breakdown: then also the groups with a value, those with one in less than half of their rows, and of the
                                     # least covered group its rows, those with a value and its keys

    @property
    def counts(self) -> int:
        return 6 + len(self.keys) if self.keys else 2

    def note(self, values: Sequence[Any]) -> Note | None:
        rows, valued = (int(v or 0) for v in values[:2])
        empty = rows - valued
        if not empty or empty < EMPTY_SHARE * rows and not self.codes:
            return None
        return Note("EMPTY_SKIPPED", f"{self.measure}: {empty:,} of the {rows:,} rows of {self.fact} it reads ({share(empty, rows)}) have no value{no_answer(self.codes)}: "
                                     f"the {self.agg} is over the {valued:,} that have one, and an empty value is not a 0{self.least(rows, valued, values[2:])}")

    def least(self, rows: int, valued: int, group: Sequence[Any]) -> str:
        """The group whose value stands for the smallest part of its rows, where that is less than the answer's by APART."""
        if not group or group[2] is None:
            return ""
        groups, under, own, known = (int(v or 0) for v in group[:4])
        if groups < 2 or known / own > valued / rows - APART:
            return ""
        named = ", ".join(f"{k} {'without a value' if v is None else v}" for k, v in zip(self.keys, group[4:], strict=True))
        half = f"; of the {groups:,} groups with a value {under:,} {'has' if under == 1 else 'have'} one in less than half of {'its' if under == 1 else 'their'} rows" if under else ""
        return f"; the least covered group is {named}: {known:,} of its {own:,} rows ({share(known, own)}) have a value{half}"


@dataclass(frozen=True, slots=True)
class Unanswered:
    """A key of the breakdown that reads codes of missing answers. Counts: the rows read of the fact, and those of them with a value of the key."""
    key: str
    fact: str
    measure: str               # whose rows they are
    codes: str
    counts: int = field(default=2, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        rows, valued = (int(v or 0) for v in values)
        if not (empty := rows - valued):
            return None
        return Note("MISSING_CODES", f"{self.key}: {empty:,} of the {rows:,} rows of {self.fact} {self.measure} reads ({share(empty, rows)}) have no value{no_answer(self.codes)}: "
                                     f"they are in the row without a value of {self.key}, and in a total")


def share(part: int, whole: int) -> str:
    percent = 100 * part / whole
    return f"{percent:.0f} %" if percent >= 1 else "under 1 %"


def no_answer(codes: str) -> str:
    return f" (empty, or a code of a missing answer: {codes})" if codes else ""


@dataclass(frozen=True, slots=True)
class Tied:
    """A trim whose cut falls between units (entities, values of its `per`) of one score. Counts: the groups with such a tie, the units tied there,
    those of them that a cut by rank alone would have put on the other side (`drop_largest`: those left out), and the groups ranked."""
    modifier: str
    measure: str
    units: str
    end: End
    at: str                    # the quantile, or the number of `drop_largest`
    counts: int = field(default=4, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        groups, tied, moved, ranked = (int(v or 0) for v in values)
        if not groups:
            return None
        where = "" if ranked == 1 else f" in {groups:,} of the {ranked:,} groups it ranks in"
        head = f"{self.modifier}: {tied:,} {self.units} have the same {self.measure} as others at its cut{where}: "
        match self.end:
            case "drop_above" | "drop_below":
                beyond = "above" if self.end == "drop_above" else "below"
                text = (f"a quantile leaves out only what is {beyond} its threshold, so they are all kept, {moved:,} more than "
                        f"{self.end}: {self.at} keeps when no two are equal")
            case "drop_largest":
                text = f"{moved:,} of them left out and {tied - moved:,} kept, by the order of their keys, not by {self.measure}"
            case _:
                assert_never(self.end)
        return Note("TIED_AT_CUT", head + text)


@dataclass(frozen=True, slots=True)
class LimitTied:
    """`limit` that cuts between rows equal in the columns of `sort`. Counts: the rank by `sort` alone of the last row shown (equal rows have one), and
    the rows equal to it, looked for among the BEYOND rows after the limit."""
    limit: int
    sort: tuple[str, ...]
    values: tuple[str, ...]      # the measures among them
    rest: tuple[str, ...]        # the keys of `by` that decide between equal rows
    counts: int = field(default=2, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        if values[0] is None:
            return None          # fewer rows than the limit, or a last one without a value: its place among the others without one says nothing
        rank, tied = int(values[0]), int(values[1])
        hidden = rank + tied - 1 - self.limit
        if hidden <= 0:
            return None
        least = "at least " if hidden >= BEYOND else ""
        return Note("TIED_AT_CUT", f"limit: {least}{tied:,} rows are equal in {', '.join(self.sort)} where the first {self.limit:,} end: {tied - hidden:,} of them shown and "
                                   f"{least}{hidden:,} not, by the order of {', '.join(self.rest)}, not by {', '.join(self.sort)}")


@dataclass(frozen=True, slots=True)
class Alone:
    """A measure of the version before the last. Counts: the records its last version counts, and those of them with one version only."""
    measure: str
    base: str
    counts: int = field(default=2, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        records, alone = (int(v or 0) for v in values)
        if not alone:
            return None
        return Note("VERSION_ALONE", f"{self.measure}: {alone:,} of the {records:,} {'record' if records == 1 else 'records'} read {'has' if alone == 1 else 'have'} one version "
                                     f"only, so nothing before it to count: {self.base} - {self.measure} takes the whole of {'it' if alone == 1 else 'them'} for a change")


@dataclass(frozen=True, slots=True)
class Fell:
    """A measure of a counter's growth. Counts: the readings among its rows with one known before, and those of them below it."""
    measure: str
    reading: str
    reset: Reset
    falls: str                 # the measure that counts them
    counts: int = field(default=2, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        read, fell = (int(v or 0) for v in values)
        if not fell:
            return None
        match self.reset:
            case "restart":
                text = "taken for a counter begun again from 0, so each of them adds the reading itself; what it grew by after its last reading before that is not known"
            case "ignore":
                text = "taken for wrong readings, so they add nothing, and the next reading adds what it is above them"
            case "refuse":
                text = "which the model says must not happen, so a value over any of them is empty"
            case _:
                assert_never(self.reset)
        return Note("COUNTER_FELL", f"{self.measure}: {fell:,} of the {read:,} readings of {self.reading} it compares with the one before {'is' if fell == 1 else 'are'} below it: {text} ({self.falls} counts them)")


@dataclass(frozen=True, slots=True)
class NotRanked:
    """The rows a trim or a cap does not rank, among those the answer reads. Counts: them. Without any the compiled note (`said`) is not true of this answer; with total
    rows only their being there is told, for a total may read rows the breakdown does not (a guest's order is in no cohort)."""
    said: str
    whole: bool                # the rows counted are all the answer reads
    counts: int = field(default=1, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        return Note("NOT_RANKED", self.said) if values[0] else Unsaid("NOT_RANKED", self.said) if self.whole else None


@dataclass(frozen=True, slots=True)
class LeftUnits:
    """The units an experiment exposed and counts in no variant: those in two of them (`mixed`), those the entity table does not hold (`unknown`). Counts: them, beside the
    answer, since an answer all of whose units are such has no row to hold the number."""
    experiment: str
    why: Literal["mixed", "unknown"]
    counts: int = field(default=1, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        return units_note(self.experiment, self.why, int(values[0] or 0))


def units_note(experiment: str, why: Literal["mixed", "unknown"], n: int) -> Note | None:
    """VARIANTS_MIXED and UNITS_UNKNOWN: how many units exposed an experiment counts nowhere, and why."""
    if not n:
        return None
    match why:
        case "mixed":
            return Note("VARIANTS_MIXED", f"{experiment}: {n} units were exposed to two variants or more up to as_of: they are counted "
                                          f"in none (as GrowthBook and Eppo leave them out); a share that grows says the assignment leaks")
        case "unknown":
            return Note("UNITS_UNKNOWN", f"{experiment}: {n} units exposed are not rows of the entity table: no measure counts them, "
                                         f"not even as units; the entity table should hold every unit (the users, not the buyers)")
        case _:
            assert_never(why)


@dataclass(frozen=True, slots=True)
class Crossed:
    """A measure of a counter's growth, read now and then. Counts: the readings with a growth, those that grew since before the eve of their period, what these add,
    and the keys last read in the request's period before its last day."""
    measure: str
    reading: str
    key: str                   # what tells the counters apart
    period: str                # whose first day the growth of a reading may reach over
    end: str                   # the last day of the request's period
    counts: int = field(default=4, init=False)

    def note(self, values: Sequence[Any]) -> Note | None:
        read, over, last = (int(values[k] or 0) for k in (0, 1, 3))
        said = []
        if over:
            grew = f"{round(float(values[2]), 6):,f}".rstrip("0").rstrip(".")
            said.append(f"{over:,} of the {read:,} readings of {self.reading} it reads the growth of {'follows' if over == 1 else 'follow'} a gap that began before {self.period}: the {grew} "
                        f"that grew there {'is' if over == 1 else 'are'} since the reading before, in part before {self.period}")
        if last:
            said.append(f"{last:,} {'counter' if last == 1 else 'counters'} (by {self.key}) {'was' if last == 1 else 'were'} last read before {self.end}, the last day of the period: "
                        f"what {'it' if last == 1 else 'they'} grew by after that reading is not here")
        return Note("COUNTER_GAP", f"{self.measure}: {'; '.join(said)}. Growth counts on the day of the reading that shows it") if said else None


Plain: TypeAlias = Summed | Skipped | Unanswered | Tied | LimitTied | Alone | Fell | LeftUnits | Crossed | NotRanked


@dataclass(frozen=True, slots=True)
class OfValue:
    """What is counted in the answer for one value of a parameter of `by` (per_value.py), one of `among`: said once where every value's says the same."""
    what: Plain
    at: str                    # click_window 7
    among: int

    @property
    def counts(self) -> int:
        return self.what.counts

    def note(self, values: Sequence[Any]) -> Note | None:
        return self.what.note(values)


Warned: TypeAlias = Plain | OfValue


@dataclass(frozen=True, slots=True)
class Counting:
    """A sub-select of one row, its columns named by `names`, and what its counts say."""
    select: exp.Select
    what: Warned


def names(j: int, what: Warned) -> list[str]:
    """The columns of the j-th counting in the probe's row."""
    return [f"__probe_w{j}{c}" for c in ascii_lowercase[:what.counts]]


def warned_names(warned: Sequence[Warned]) -> list[str]:
    return [n for j, w in enumerate(warned) for n in names(j, w)]


def warned_notes(warned: Sequence[Warned], values: Sequence[Any]) -> list[Note]:
    """The notes the counts give (`values`: each counting's, in order)."""
    said, at = dict[Note, list[OfValue]](), 0
    for w in warned:
        note = w.note(values[at:at + w.counts])
        at += w.counts
        if note is not None:
            said.setdefault(note, []).extend([w] if isinstance(w, OfValue) else [])
    return [note if not of or len(of) >= of[0].among else Note(note.code, f"{'; '.join(w.at for w in of)}: {note}") for note, of in said.items()]
