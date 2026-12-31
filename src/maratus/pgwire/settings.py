"""A connection's settings and its transaction: SET, RESET, SHOW, set_config(), the parameters of the startup message,
BEGIN, COMMIT, ROLLBACK, SAVEPOINT.

One setting changes an answer: `as_of` (also written `semantic.as_of`), the day every request of the connection is
answered as of. The settings of PostgreSQL that drivers and tools send, none of which changes a number here, are kept
and shown; any other is refused, as PostgreSQL refuses a name it does not know: a setting taken and not used would let
a report show a number other than the one it asked for. As in PostgreSQL, SET inside a transaction that is rolled back
is undone, SET LOCAL lasts until the transaction ends, and RESET goes back to what the connection started with."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Literal

from ..request import REQUEST_KEYS
from ..request_periods import DATA
from .catalog import SERVER_VERSION, SPELLED, Catalog, Session
from .messages import Notice
from .reading import Refused

TxStatus = Literal["I", "T", "E"]
AS_OF = "as_of"
# Settings of PostgreSQL that change how it plans, waits, logs or writes, never what a request here counts.
TAKEN = re.compile(r"(enable|log|debug|track|geqo|jit|vacuum|tcp|lc|temp|parallel|min_parallel|max_parallel|effective|stats|default|transaction|idle|gin)_\w+|geqo|jit|"
                   r"\w+_timeout|\w+_mem|\w+_cost|\w+_collapse_limit|application_name|array_nulls|backend_flush_after|backslash_quote|bytea_output|"
                   r"check_function_bodies|client_encoding|client_connection_check_interval|client_min_messages|compute_query_id|constraint_exclusion|cursor_tuple_fraction|datestyle|"
                   r"escape_string_warning|extra_float_digits|intervalstyle|max_stack_depth|plan_cache_mode|quote_all_identifiers|row_security|search_path|"
                   r"session_replication_role|ssl_renegotiation_limit|standard_conforming_strings|synchronize_seqscans|synchronous_commit|timezone|xmlbinary|xmloption")
_NAME = r'(?:"[^"]+"|[\w$]+)(?:\s*\.\s*(?:"[^"]+"|[\w$]+))*'
_SET = re.compile(rf"(?is)set\s+(?:(session|local)\s+)?({_NAME})\s*(?:=|\bto\b)\s*(.+)")
_ZONE = re.compile(r"(?is)set\s+(?:(session|local)\s+)?time\s+zone\s+(.+)")
_WHO = re.compile(r"(?is)set\s+(?:(?:session|local)\s+)?(role|session\s+authorization)\s+(.+)")
_OTHER = re.compile(r"(?is)set\s+(?:session\s+characteristics\s+as\s+)?(?:transaction|constraints|names|schema)\b(?!\s+snapshot\b).*")


def settings(user: str, database: str, application: str) -> dict[str, str]:
    """The settings a session shows (SHOW, current_setting(), ParameterStatus), by lower-case name."""
    return {"server_version": SERVER_VERSION, "server_version_num": SERVER_VERSION.replace(".", "0") + "00", "server_encoding": "UTF8",
            "client_encoding": "UTF8", "datestyle": "ISO, MDY", "timezone": "UTC", "integer_datetimes": "on", "intervalstyle": "postgres",
            "standard_conforming_strings": "on", "is_superuser": "off", "session_authorization": user, "application_name": application,
            "default_transaction_read_only": "on", "transaction_read_only": "on", "in_hot_standby": "off", "search_path": '"$user", public',
            "transaction_isolation": "read committed", "default_transaction_isolation": "read committed", "max_identifier_length": "63",
            "lc_collate": "C", "lc_ctype": "C", "extra_float_digits": "1", "statement_timeout": "0", "max_index_keys": "32",
            "block_size": "8192", "pgwire.database": database}


@dataclass(slots=True)
class State:
    """A connection's state: who it is, its settings, its transaction, its catalog (made when first read)."""
    session: Session
    tx: TxStatus = "I"
    catalog: Catalog | None = None
    first: dict[str, str] = field(default_factory=dict)          # the settings the connection started with: what RESET gives back
    before: dict[str, str] | None = None                         # in a transaction: the settings before it, what ROLLBACK gives back
    kept: dict[str, str] = field(default_factory=dict)           # in a transaction: the settings COMMIT leaves (those of SET LOCAL left out)
    points: list[tuple[str, dict[str, str], dict[str, str]]] = field(default_factory=list)      # its savepoints

    def __post_init__(self) -> None:
        self.first = dict(self.session.settings)

    def open(self) -> None:
        """A transaction begins (once: BEGIN inside one changes nothing)."""
        if self.before is None:
            self.before, self.kept = dict(self.session.settings), dict(self.session.settings)

    def close(self, commit: bool) -> None:
        if self.before is not None:
            self._put(self.kept if commit else self.before)
        self.before = None
        self.points.clear()

    def savepoint(self, word: str, name: str) -> None:
        """SAVEPOINT keeps the settings, ROLLBACK TO gives them back, RELEASE forgets the savepoint; the later ones of a name first."""
        if word == "SAVEPOINT":
            self.points.append((name, dict(self.session.settings), dict(self.kept)))
            return
        i = next((i for i in range(len(self.points) - 1, -1, -1) if self.points[i][0] == name), None)
        if i is None:
            return
        if word == "ROLLBACK":
            self._put(self.points[i][1])
            self.kept = dict(self.points[i][2])
        del self.points[i + (word == "ROLLBACK"):]

    def _put(self, values: dict[str, str]) -> None:
        self.session.settings.clear()                # the catalog's functions read the same dictionary
        self.session.settings.update(values)

    def give(self, name: str, value: str | None, local: bool = False, zone: str = "UTC") -> tuple[Notice, ...]:
        """Set one setting (None: back to what the connection started with), with what the client should hear."""
        name = known(name)
        value = self.first.get(name) if value is None else checked(name, value)
        if local and self.before is None:
            return (Notice("25P01", "SET LOCAL can only be used in transaction blocks: nothing is set", severity="WARNING"),)
        for values in (self.session.settings, *([self.kept] if self.before is not None and not local else [])):
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
        if name == "timezone" and value is not None and value.lower() != zone.lower():
            return (Notice("01000", f"TimeZone does not change an answer: the days are those of the model's zone, {zone}", severity="WARNING"),)
        return ()

    def reset(self) -> None:
        """RESET ALL, DISCARD ALL (a driver's pool sends it before it hands the connection to another report)."""
        self._put(self.first)
        if self.before is not None:
            self.kept = dict(self.first)


def known(name: str) -> str:
    """The setting's own name, refused when it is none of those the endpoint has."""
    name = ".".join(part.strip().strip('"') for part in name.split(".")).lower()
    name = SPELLED.get(name, name)
    if name == AS_OF or TAKEN.fullmatch(name):
        return name
    last = name.rsplit(".", 1)[-1]
    hint = "the setting that changes an answer is as_of: SET as_of = '2026-03-31'"
    if last in REQUEST_KEYS and last != AS_OF:
        hint = f"{last} is not a setting of a connection: ask for it in the SELECT, or for every request in the server's --request; {hint}"
    raise Refused(f'unrecognized configuration parameter "{name}": it would change nothing here', "42704", hint)


def checked(name: str, value: str) -> str:
    """The value a setting takes; a day is written YYYY-MM-DD whatever way it came."""
    if name == AS_OF:
        if value.lower() == DATA:                       # the last complete day of the data, as in a request
            return DATA
        try:
            return dt.date.fromisoformat(value).isoformat()
        except ValueError as e:
            raise Refused(f'invalid value for parameter "as_of": "{value}"', "22023", "a day, as '2026-03-31'; or 'data', the last complete day of the data") from e
    if name == "standard_conforming_strings" and value.lower() not in ("on", "true", "yes", "1"):
        raise Refused("standard_conforming_strings is always on: a backslash in a text is a backslash", "0A000")
    return value


def _value(text: str) -> str | None:
    """The value SET gives: the text inside its quotes, a bare word as it is, None for DEFAULT."""
    text = text.strip()
    if text.lower() == "default":
        return None
    if re.fullmatch(r"'(?:[^']|'')*'", text):
        return text[1:-1].replace("''", "'")
    return text[1:-1] if re.fullmatch(r'"[^"]*"', text) else text


def command(word: str, text: str, state: State, zone: str) -> tuple[str, tuple[Notice, ...]]:
    """SET, RESET, DISCARD and the commands that change nothing here: the command tag and what the client should hear."""
    if word == "SET":
        return "SET", _set(text, state, zone)
    if word == "RESET":
        what = re.sub(r"(?is)^reset\s+", "", text).strip()
        if what.lower() == "all":
            state.reset()
        elif re.sub(r"\s+", " ", what.lower()) not in ("role", "session authorization"):
            state.give(re.sub(r"(?i)^time\s+zone$", "timezone", what), None)
        return "RESET", ()
    if word == "DISCARD":
        what = text.split()[-1].upper()
        if what == "ALL":
            state.reset()
        return f"DISCARD {what}", ()
    return {"CLOSE": "CLOSE CURSOR"}.get(word, word), ()


def _set(text: str, state: State, zone: str) -> tuple[Notice, ...]:
    if m := _ZONE.fullmatch(text):
        return state.give("timezone", None if m[2].strip().lower() == "local" else _value(m[2]), (m[1] or "").lower() == "local", zone)
    if m := _WHO.fullmatch(text):
        who = _value(m[2])
        if who is not None and who.lower() != "none" and who != state.session.user:       # its rights would not hold: every user reads the same rows
            raise Refused(f"{' '.join(m[1].upper().split())} cannot be changed: every user of the endpoint reads the same rows", "0A000")
        return ()
    if _OTHER.fullmatch(text):
        return ()
    if m := _SET.fullmatch(text):
        return state.give(m[2], _value(m[3]), (m[1] or "").lower() == "local", zone)
    raise Refused(f"syntax error: {text[:100]}: a setting is given as SET name = value", "42601")


def transaction(word: str, text: str, state: State) -> str:
    """BEGIN, COMMIT, ROLLBACK, SAVEPOINT, RELEASE: the command tag. The endpoint only reads, so what a transaction holds is its settings."""
    match word:
        case "BEGIN" | "START":
            state.tx = "T"
            state.open()
            return "BEGIN" if word == "BEGIN" else "START TRANSACTION"
        case "COMMIT" | "END":
            commit = state.tx != "E"
            state.tx = "I"
            state.close(commit)
            return "COMMIT" if commit else "ROLLBACK"
        case "ROLLBACK" | "ABORT":
            if re.search(r"(?i)\bto\b", text):
                state.tx = "T" if state.tx != "I" else "I"
                state.savepoint("ROLLBACK", _point(text))
            else:
                state.tx = "I"
                state.close(False)
            return "ROLLBACK"
        case _:
            state.savepoint(word, _point(text))
            return word


def _point(text: str) -> str:
    name = text.split()[-1]
    return name.strip('"') if name.startswith('"') else name.lower()


def startup(params: dict[str, str]) -> dict[str, str]:
    """The settings a client gives as it connects: parameters of the startup message (JDBC's TimeZone, asyncpg's server_settings) and `options`
    (libpq's `options='-c as_of=2026-03-31'`). Those that change nothing are read and left: the client is told what is in force instead."""
    given = {k: v for k, v in params.items() if k not in ("user", "database", "options", "replication") and not k.startswith("_pq_.")}
    words = [re.sub(r"\\(.)", r"\1", w) for w in re.findall(r"(?:\\.|[^\s\\])+", params.get("options", ""))]
    while words:
        word = words.pop(0)
        if word == "-c" and words:
            word = "-c" + words.pop(0)
        m = re.fullmatch(r"(-c|--)([^=]+)=(.*)", word, re.DOTALL)
        if m is None:
            raise Refused(f"options: {word}: a setting is given as -c name=value", "42601")
        given[m[2].replace("-", "_") if m[1] == "--" else m[2]] = m[3]
    taken = {known(k): v for k, v in given.items()}
    return {AS_OF: checked(AS_OF, taken[AS_OF])} if AS_OF in taken else {}
