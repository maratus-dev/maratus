"""The notes added to a compiled statement's answer when it is run: the noise, the data profile's, the keys of the tables read."""
from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from .. import rows_differ
from ..builder.noise import within_noise
from ..calcs_along import along
from ..calcs_chosen import factors_note
from ..chart import counted
from ..compiler import Compiled, Query
from ..data_notes import data_notes, hour_notes, uncounted_notes
from ..hierarchy_checks import hierarchy_notes
from ..model import Hop
from ..noise_range import clipped
from ..notes import Note
from ..orphans import uncounted
from ..profile_notes import profile_notes
from ..repeated import key_notes, keyed, proven, read_keyed
from ..request import _intervals
from ..request_keys import answer_key
from ..row_notes import NO_CHECKS, met, row_notes
from ..undeclared import undeclared_notes
from ..version_rows import version_row_notes
from ..young_notes import there
from .core import EngineCore

# of the rows an answer lost, first; what is said of nearly every answer over a large file, after what is known of the numbers
ORDER = {rows_differ.CODE: 0, "PROFILE_NOT_CHECKED": 2}


class Noted(EngineCore):
    """The notes of an answer."""

    def _level(self, c: Compiled, query: Any) -> float | None:
        return (c.experiment.level if c.experiment is not None else query.intervals if isinstance(query, Query)
                else _intervals(query.get("intervals"))[0] if isinstance(query, dict) else None)

    def _chart(self, query: Any) -> int | None:
        """The width of the plot of a request with `chart`."""
        return query.chart if isinstance(query, Query) else query["chart"]["width"] if isinstance(query, dict) and query.get("chart") else None

    def _reads_rows(self, c: Compiled, query: Any) -> bool:
        """Whether a note of the answer is decided from its rows."""
        return c.checks != NO_CHECKS or self._level(c, query) is not None or any(col.endswith(("__alpha", "__method")) for col in c.columns) or self._chart(query) is not None

    def _noted(self, c: Compiled, query: Any, columns: tuple[str, ...], rows: tuple[tuple[Any, ...], ...],
               absent: Sequence[Note]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """(columns, notes) of an answer run: the compiled notes, the noise's, the data profile's, the probe's."""
        level = self._level(c, query)
        noted: tuple[str, ...] = (*c.notes, *within_noise(self._picked(c), level, columns, rows)) if level is not None else c.notes
        if level is not None and not (isinstance(query, Query) and query.bootstrap is not None or isinstance(query, dict) and isinstance(query.get("intervals"), dict)
                                      and "bootstrap" in query["intervals"]):
            noted = (*noted, *clipped(columns, rows))     # the delta method's low bounds kept at the measure's range
        noted, more = self._static(c, query, noted)
        noted = (*there(self.profile, met(noted, columns, rows, c.flags)), *more, *absent, *row_notes(c.checks, columns, rows, c.flags))
        if (width := self._chart(query)) is not None:
            noted = counted(noted, width, columns, rows)
        if any(col.endswith(("__alpha", "__method")) for col in columns) and any(getattr(n, "code", None) == "FORECAST" for n in c.notes):   # the factors or method chosen (`auto`)
            keys = [k for k in c.keys if k not in self.model.parameters]
            j = along([answer_key(self._picked(c), k) for k in keys], self._picked(c).calendar)
            noted = (*noted, *factors_note(columns, c.keys, rows, keys[j] if j is not None else None))
        return columns, tuple(sorted(noted, key=lambda n: ORDER.get(getattr(n, "code", ""), 1)))

    def _static(self, c: Compiled, query: Any, noted: tuple[str, ...]) -> tuple[tuple[str, ...], list[Note]]:
        """(the compiled notes, the notes of the data profile) of a compiled statement, from nothing run: the keys of the
        tables it reads, its facts, its columns' types, the orphans it does not count. An ORPHANS_NOT_COUNTED whose
        joins the profile counted over all history is left out of the first."""
        facts = {f for f, _ in c.reads} | {*c.lookups}
        more: list[Note] = list(self._key_notes(c.joins, [f.table for f in self._picked(c).facts.values() if f.name in facts]))     # a key that repeats, or was not checked, in a table the statement reads
        p = self.profile
        more += undeclared_notes(self._picked(c), p.types if p is not None else (), c.own_dated)
        if p is None:
            return noted, more
        noted = there(p, hour_notes(self._picked(c), p, noted))
        more += profile_notes(self.model, p, c)     # the facts it reads: data that ends before the period does, rows without a date or an entity
        given = bool(query.get("as_of")) if isinstance(query, dict) else getattr(query, "as_of", None) is not None
        more += data_notes(self._picked(c), p, c, given)
        if c.uncounted:
            said, known = uncounted_notes(self._picked(c), p, c.uncounted, self.dialect.counts_orphans)
            more += said
            if known and not self.dialect.counts_orphans:
                noted = tuple(n for n in noted if getattr(n, "code", None) != "ORPHANS_NOT_COUNTED")
        return noted, more

    def _key_notes(self, joins: Sequence[str], read: Collection[str] = ()) -> tuple[Note, ...]:
        """KEY_READ_ONCE, KEY_REPEATED, KEYS_NOT_CHECKED of the keyed tables an answer reads (none of one whose query makes its key unique), HIERARCHY_BROKEN, HIERARCHY_NOT_CHECKED of the
        hierarchies: every way of asking that returns numbers adds them (recorded.py records the tables its statements read)."""
        if not joins and not read:
            return ()
        p, why = self.profile, "check_keys=False" if not self.check_keys else "the engine was made without a connection"
        skipped = {k: {u.subject: u.why for u in p.unchecked if u.kind == k} if p is not None else {} for k in ("keys", "joins", "hierarchies", "versions")}
        sure = {t for t, k in keyed(self.model) if t in joins and proven(self.model, t, k, self._rel)}
        compared = p.compared if p is not None else ()
        joins = [*joins, *(t for t in skipped["joins"] if t in read and t not in joins)]         # a fact whose entity's column a join converts, not counted
        sure -= skipped["joins"].keys()          # unique by its query as it is kept, not as a join compares it
        repeats = {t: n for t, n in (p.repeats() or {}).items() if t not in skipped["joins"]} if p is not None and p.keys is not None else None
        differing = p.differing if p is not None else ()
        return (*rows_differ.notes(self.model, joins, differing),
                *key_notes(self.model, [t for t in joins if t not in sure], repeats, why, {**skipped["joins"], **skipped["keys"]}, compared, lambda t: rows_differ.differ_said(t, differing)),
                *hierarchy_notes(self.model, joins, p.hierarchies if p is not None else None, why, skipped["hierarchies"]),
                *version_row_notes(self.model, joins, dict(p.version_rows) if p is not None else None, why, skipped["versions"]))

    def _read(self, read: set[str], joins: Sequence[tuple[str, Hop]] = ()) -> tuple[Note, ...]:
        """The notes of the tables a statement read (recorded.py) and the joins it made (orphans.counted_joins): its
        orphans are not counted by it, so the profile's say them."""
        keys = self._key_notes(read_keyed(self.model, read), read)
        if self.profile is None or not joins:
            return keys
        return (*keys, *uncounted_notes(self.model, self.profile, uncounted(self.model, joins, ()), True)[0])
