"""Sessions of a fact's rows (`sessions: {visit: 30 minutes}`): a column the engine adds to the fact's table, the key of the
session a row is in, made by the pauses between the rows of one user, as Mixpanel and Amplitude make them; of a fact of intervals the
pause is counted from the latest end so far, so that a stay with a transfer, or a subscription renewed, is one. The rules are in
SEMANTICS.md, section 1, the design in docs/design/sessions.md, the SQL in derived_sessions.py."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from ..formula import FormulaError, columns_in, dimensions_of, qualify
from .facts import Fact, Session
from .keys import MODEL_KEYS, WITHIN_OF, _ident, _key_column, _mapping
from .objects import ModelError
from .tables import _own_table

PAUSE = re.compile(r"(0|[1-9]\d{0,4}) (minute|hour|day)s?")
# keys of a fact whose rows make no sessions
NOT_IN_SESSIONS = (("changes", "a value of a fact of changes holds until the next one: nothing parts its rows"),
                   ("until_next", "a row holds until the next one, so nothing parts them; a fact with `to` or `last_day` has pauses between its rows"),
                   ("latest_end", "an end that `latest_end` cuts is not read here: put the earlier of the two into `to` or `last_day` (to: least(ended, closed_on))"),
                   ("versions", "the rows of every version would make the sessions"))


def sessions_of(name: str, v: dict[str, Any]) -> tuple[Session, ...]:
    """`sessions: {visit: 30 minutes, day_visit: {pause: 30 minutes, per: device_id, where: "kind <> 'ping'", cut: day}}` of a fact."""
    if v.get("sessions") is None:
        return ()
    if given := next((why for k, why in NOT_IN_SESSIONS if v.get(k) is not None), None):
        raise ModelError(f"fact {name}: sessions: {given}")
    if v.get("date") is None and v.get("from") is None:
        raise ModelError(f"fact {name}: sessions: a session is made by the time between rows, and the fact has no `date`")
    return tuple(_session(name, n, spec, v) for n, spec in _mapping(v["sessions"], f"fact {name}: sessions").items())


def _session(fact: str, name: Any, spec: Any, v: dict[str, Any]) -> Session:
    what = f"fact {fact}: sessions.{name}"
    _ident(name, f"fact {fact}: sessions")
    s = _mapping(spec if isinstance(spec, dict) else {"pause": spec}, what, MODEL_KEYS["fact sessions"])
    m = PAUSE.fullmatch(str(s.get("pause", "")).strip().lower())
    if m is None:
        raise ModelError(f"{what}: pause is required: the longest time between two rows of one session, as '30 minutes' or '2 hours'"
                         f"{' (0 days: rows that overlap or touch)' if v.get('from') is not None else ''}, got {s.get('pause')!r}")
    if m.group(1) == "0" and v.get("from") is None:
        raise ModelError(f"{what}: a pause of 0 is for the rows of a fact of intervals, which may touch; rows at a moment need a longer one")
    per = s.get("per", v.get("entity"))
    if per is None:
        raise ModelError(f"{what}: per names the column whose rows make sessions (per: user_id); it is the fact's `entity` when it has one, and {fact} has none")
    if s.get("cut") not in (None, "day"):
        raise ModelError(f"{what}: cut: day ends a session at midnight too; leave it out for sessions that go on over midnight, got {s['cut']!r}")
    if s.get("cut") is not None and v.get("from") is not None:
        raise ModelError(f"{what}: cut: a row of a fact of intervals may hold over midnight, and it is in one session; leave `cut` out, and count the time of each day "
                         "by `read: each_day` or `read: duration`")
    if name in (per, v.get("entity"), v.get("date"), v.get("time"), v.get("from"), v.get("to"), v.get("last_day")):
        raise ModelError(f"{what}: {name} is a column of the fact's table; the sessions are a new one: give them another name")
    return Session(str(name), _key_column(per, f"{what}: per"), (int(m.group(1)), WITHIN_OF[m.group(2)]), "day" if s.get("cut") == "day" else None,
                   _where(s.get("where"), str(v.get("table", fact)), v, f"{what}: where"))


def _where(value: Any, table: str, v: dict[str, Any], what: str) -> str | None:
    """The condition of the rows that make sessions: SQL over the columns of the fact's table."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"{what} is a condition on the fact's rows, those that make sessions (class = 'inpatient'), got {value!r}")
    if read := dimensions_of(value):
        raise ModelError(f"{what}: reads {{{read[0]}}}: it reads the columns of {table} only")
    try:
        qualify(value, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(value, table, what, "put the column on the fact's table upstream")
    made = {str(n) for k in ("sessions", "previous", "next", "row_number", "pairs", "counters") for n in _mapping(v.get(k), what)}
    if after := next((c for c in columns_in(value) if c in made), None):
        raise ModelError(f"{what}: reads {after}, which the engine makes of the rows around the row; it reads the table's own columns")
    return value.strip()


def check_sessions(facts: Iterable[Fact], own: Iterable[str], columns: Mapping[str, tuple[str, ...]]) -> None:
    """The sessions of the facts on one table have a name each, not that of a column of a union or of a table given by SQL (`columns`); `own`: the tables whose rows
    are no events (groups, the entity's table)."""
    seen: dict[tuple[str, str], str] = {}
    refused = set(own)
    for f in facts:
        for s in f.sessions if f.of is None else ():
            if f.table in refused:
                raise ModelError(f"fact {f.name}: sessions: its table {f.table} is the entity's or a table of groups, a row per key; "
                                 "sessions are made of the rows of events: say them on that fact")
            if s.name in columns.get(f.table, ()):
                raise ModelError(f"fact {f.name}: sessions.{s.name}: {s.name} is a column of {f.table}; give the sessions another name")
            if (other := seen.setdefault((f.table, s.name), f.name)) != f.name:
                raise ModelError(f"fact {f.name}: sessions.{s.name}: the fact {other} on the same table {f.table} has sessions of that name, and its "
                                 "measures and dimensions may read them: say them once, or give these another name")
