"""The engine's state and its one way to the database: the model, the connection, the profile, the rollups built, a statement run."""
from __future__ import annotations

import copy
import datetime as dt
import math
import re
import sys
import time
import warnings
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from contextvars import Context
from importlib import metadata
from pathlib import Path
from typing import Any, Self

from .. import data_profile
from ..binds import Binds, Misfit, fault
from ..cache import Cache
from ..compiler import AS_OF_COMMENT, Compiled, rollup_built
from ..data_profile import Profile, fitted, read_profile, relations, sizes_now
from ..derived import relation
from ..dialect import DialectLike
from ..dialect import dialect as get_dialect
from ..errors import ModelWarning, QueryError
from ..join_types import joined_tables
from ..kept import Built, doubted, kept, repeating, said_once, untold
from ..model import Model, ModelError, build, load
from ..model.load import load_text
from ..model.private import every_name, names_one
from ..model.sources import relation as physical_relation
from ..noise_range import signed
from ..number_kinds import with_numbers
from ..one_row import with_repeats
from ..profile_catalog import database
from ..quack import opened
from ..request import entity_of, with_entity
from ..rollup_days import partition_days
from ..table_stamps import changed, stamps

PACKAGE = str(Path(__file__).resolve().parents[1])       # a warning names the caller's line
OPEN, ABORTED = 2, 3          # libpq's PQTRANS_INTRANS and PQTRANS_INERROR
PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")       # a table read by its name alone, from the current schema


RENEWED_AFTER = 300.0        # seconds between two readings of the profile by a server whose tables are written to all the time


def transaction_of(con: Any) -> int | None:
    """The state of a psycopg 3 connection's transaction (libpq's number); None for any other connection."""
    if not callable(getattr(con, "transaction", None)):      # Trino's is a property
        return None
    status = getattr(getattr(con, "info", None), "transaction_status", None)
    return None if status is None else int(status)


def _warn(text: str) -> None:
    """A ModelWarning on the caller's line, not on one of the package (`skip_file_prefixes` of warnings.warn needs Python 3.12)."""
    level, frame = 1, sys._getframe()
    while frame.f_back is not None and frame.f_code.co_filename.startswith(PACKAGE):
        level, frame = level + 1, frame.f_back
    warnings.warn(text, ModelWarning, stacklevel=level)


class EngineCore:
    """A model, its tables and a connection."""

    def __init__(self, model: Model, tables: dict[str, str] | None = None, con: Any = None, dialect: DialectLike = None,
                 rollups: dict[str, Any] | None = None, cache: Cache | None = None, check_keys: bool = True,
                 profile: Profile | None = None, profile_seconds: float | None = None):
        if not isinstance(model, Model):
            raise ModelError(f"Engine takes a Model, not a {type(model).__name__}: Engine.from_dict(model) for a model written as a dict, Engine.from_file(path) for "
                             "its YAML file, Engine.from_text(text) for YAML text")
        self.model, self.tables, self.dialect = model, dict(tables or {}), get_dialect(dialect)
        self._given, self._seconds, self._renewed, self._now = model, profile_seconds, -math.inf, False
        self.con = _opened(con) if isinstance(con, (str, Path)) else con
        if self.dialect.name == "duckdb":
            version = _duckdb_version(self.con)
            if self.con is not None and version is not None and (m := re.match(r"v?(\d+)\.(\d+)", version)) and (int(m[1]), int(m[2])) < (1, 5):
                raise ModelError(f"DuckDB {version.removeprefix('v')} is not supported, take 1.5 or later: a UNION beside a recursive CTE keeps repeated rows there, "
                                 "and a forecast then has some of its rows twice")
            self.dialect = self.dialect.of_version(version)
        elif self.dialect.name == "postgres" and self.con is not None:
            self.dialect = self.dialect.of_version(_postgres_version(self.con))
        self.rollups, self.cache, self.check_keys = rollups, cache, check_keys
        if profile is None and check_keys and transaction_of(self.con) == ABORTED:
            _warn("the transaction of the connection is aborted (a statement before the engine failed in it): neither the model nor the data was checked. "
                  "Roll it back (con.rollback()) and make the engine again")
        elif profile is None and check_keys and self.con is not None and (found := self.misfits(seconds=data_profile.SECONDS if profile_seconds is None else profile_seconds)):
            _warn("the model does not fit the database, and a request that reads this fails:\n- " + "\n- ".join(m.text for m in found))
        if profile is None and check_keys and self.con is not None:
            profile = self.read_profile(seconds=profile_seconds)
        elif profile is not None:      # a profile given: only what it read of these tables, on this database, counts
            def ask(sql: str) -> Sequence[Any]:
                return self._rows(sql, quiet=True)
            on = database(self.dialect.name, ask) if self.con is not None else None
            now = sizes_now(model, self._rel, self.dialect.name, ask) if self.con is not None else None
            profile = fitted(profile, model, self._rel, self.dialect.name, on, now, self._loaded(profile))
        self._take(profile)

    def _take(self, profile: Profile | None) -> None:
        """What the engine reads its tables by: the model it was given, with what the profile found of them."""
        model = self.model = self._given
        self.profile: Profile | None = profile
        if profile is not None:         # a table whose key the profile found to repeat is read one row per key from here on
            model = with_repeats(model, profile.repeats(), profile.types, self.dialect.name, profile.compared, profile.unsure())
            model = self.model = with_numbers(model, profile.types, self.dialect.name)
        self._ranged = signed(model, profile)      # the sums the profile found never negative marked so: their intervals kept at 0 or above

    def _loaded(self, profile: Profile, con: Any = None) -> dict[str, str]:
        """The tables that were written to since the profile read them, each with why: one statement over the catalog. Of one that has no stamp only a key
        joined by is taken for old, after a day: a note of a fact's rows says that it is the profile's."""
        con = con if con is not None else self.con
        if con is None or not profile.stamps and not profile.read_at:
            return {}
        were, joined = dict(profile.relations), joined_tables(self.model)
        read = {t: r for t, r in relations(self.model, {*joined, *were}, were).items() if self._rel(t) == r}
        then, now = dict(profile.stamps), stamps(self.dialect.name, read, lambda sql: self._rows(sql, con, quiet=True))
        keyed = relations(self.model, joined, were)
        return changed(then, profile.read_at, now, [t for t in read if self.model.inputs(t) is None and (t in then and t in now or t in keyed and t not in profile.enforced)])

    def as_loaded(self, con: Any = None) -> Self:
        """The engine for one answer on the data as it is now: itself, or a copy that no longer trusts the check of a table written to since, whose key it
        reads as one nobody checked: one row per key, the same number whatever was loaded, with KEYS_NOT_CHECKED (table_stamps.py). Nor does it say of such a
        table what the profile read: up to which day its data goes, its values, its rows without a date (PROFILE_NOT_CHECKED)."""
        if self._now or (p := self.profile) is None:
            return self
        if not (since := self._loaded(p, con) if self.cache is None or con is not None else self.cache.once((p.read_at, p.stamps), lambda: self._loaded(p))):
            return self
        out = copy.copy(self)
        out._take(fitted(p, self._given, self._rel, self.dialect.name, p.database, None, since))
        out._now = True
        return out

    def renewed(self) -> Self:
        """The engine a server that lives for days answers with next: itself, or, once a table of the model was written to, a copy with the data profile
        read again (its notes true again, its statements the plain ones); at most every RENEWED_AFTER seconds."""
        if self.as_loaded() is self or time.monotonic() - self._renewed < RENEWED_AFTER:
            return self
        out = copy.copy(self)
        out._take(self.read_profile(seconds=self._seconds))
        out._renewed = time.monotonic()
        return out

    @classmethod
    def from_file(cls, path: str | Path, tables: dict[str, str] | None = None, con: Any = None, dialect: DialectLike = None,
                  rollups: dict[str, Any] | None = None, cache: Cache | None = None, check_keys: bool = True,
                  profile: Profile | None = None, profile_seconds: float | None = None) -> Self:
        """The engine of a model's YAML file; the other arguments are Engine's."""
        if isinstance(path, str) and "\n" in path:
            raise ModelError("from_file takes the path of a file, and this is a text of several lines: for the model's YAML itself, Engine.from_text(text)")
        return cls(load(path), tables, con, dialect, rollups, cache, check_keys, profile, profile_seconds)

    @classmethod
    def from_text(cls, text: str, tables: dict[str, str] | None = None, con: Any = None, dialect: DialectLike = None,
                  rollups: dict[str, Any] | None = None, cache: Cache | None = None, check_keys: bool = True,
                  profile: Profile | None = None, profile_seconds: float | None = None) -> Self:
        """from_file with the YAML itself in place of a file's path; an `extends` of a file is looked for in the current folder."""
        return cls(load_text(text), tables, con, dialect, rollups, cache, check_keys, profile, profile_seconds)

    @classmethod
    def from_dict(cls, model: dict[str, Any], tables: dict[str, str] | None = None, con: Any = None, dialect: DialectLike = None,
                  rollups: dict[str, Any] | None = None, cache: Cache | None = None, check_keys: bool = True,
                  profile: Profile | None = None, profile_seconds: float | None = None) -> Self:
        """from_file with the model as a mapping, the one its YAML would give, in place of a file's path; an `extends` of a file is looked for in the current folder."""
        return cls(build(model), tables, con, dialect, rollups, cache, check_keys, profile, profile_seconds)

    def _picked(self, request: Any) -> Model:
        """The model of the entity a request (or a compiled one) picks: the engine's own when it names none."""
        return with_entity(self.model, request.entity if isinstance(request, Compiled) else entity_of(request))

    def misfits(self, con: Any = None, seconds: float | None = None) -> list[Misfit]:
        """What of the model the database cannot read: a table or a column not there, an expression of a wrong type, a date kept as text (binds.py). No row is
        read. `seconds`: a budget, for a database far away; what it leaves unasked is found by the request that reads it, or by `check`."""
        until = None if seconds is None else time.perf_counter() + seconds

        def error(sql: str) -> str | None:
            return fault(lambda: self._fetched(self.dialect.finish(sql), con, True)) if until is None or time.perf_counter() < until else None
        return Binds(self.model, self._rel, error, self.dialect.name).misfits

    def read_profile(self, con: Any = None, seconds: float | None = None, full: bool = False, previous: Profile | None = None) -> Profile:
        """The profile of the data on the connection (the engine's by default), read now and returned as a value: the
        catalog, then the exact checks that fit in `seconds` (0: the catalog only; None: the default budget, read at the
        call, `data_profile.SECONDS`). `full`: every check without a
        budget, rows repeated whole too (what the command `profile` runs); `previous`: an earlier full profile, whose
        results are taken for the tables whose version has not changed. The engine keeps the one it was made with; give
        this one to an engine (`profile=`), or write it with `save_profile`."""
        return read_profile(self.model, self._rel, self.dialect.finish, lambda sql: self._rows(sql, con, quiet=True), self.dialect.name, seconds, full,
                            previous)

    def built(self, con: Any = None) -> dict[str, Any] | None:
        """The rollups that may be read, each with the day it was built as of (None: not built): `rollups` given to the
        engine, else read from the database (nothing without a connection): from the comments of their tables
        (`__as_of=2026-03-19`, rollup_comment_sql) in one query, and from the column `__as_of` of a table without one."""
        if self.rollups is not None or not (self.model.rollups or self.model.samples):
            return self.rollups if not self.rollups else self._trusted(self.rollups, con)
        con = con if con is not None else self.con
        if con is None:
            return None
        tables = {r.name: self.tables.get(r.table, r.table) for r in self.model.rollups.values()}
        tables |= {n: self.tables.get(n, n) for s in self.model.samples.values() for n in s.tables}       # and of the stored samples
        said = self._comments([t for t in tables.values() if PLAIN_NAME.fullmatch(t)], con)
        out: dict[str, Any] = {}
        once = {name: said_once(said.get(table, said.get(table.lower()))) for name, table in tables.items()}
        for name, table in tables.items():
            if (r := self.model.rollups.get(name)) is not None and r.partition:      # a day per month, in the column of its rows: a comment holds one
                try:
                    out.update(partition_days(self.dialect, r, table, lambda sql: self._rows(sql, con, quiet=True)))
                except Exception:  # noqa: BLE001 — no such table yet: not built
                    out[name] = None
                continue
            comment = said.get(table, said.get(table.lower()))
            if comment and (m := AS_OF_COMMENT.search(comment)):
                out[name] = dt.date.fromisoformat(m[1])
                continue
            try:
                rows = self._rows(self.dialect.finish(f'SELECT "__as_of" FROM {table} LIMIT 1'), con, quiet=True)
            except Exception:  # noqa: BLE001 — no such table yet (any driver's error): not built, as Looker falls back to the base table
                rows = []
            out[name] = rows[0][0] if rows else None
        return self._trusted(out, con, once)

    def _trusted(self, days: dict[str, Any], con: Any, said: dict[str, frozenset[str]] | None = None) -> Built:
        """The rollups with what is thought of the keys each was built by, found when an answer comes to read one: nothing where every key was counted unique. `said`:
        what the comment of each says it read one row per key; None: the days were given, so a comment is read when it is asked for."""
        checks = self.profile.repeats() if self.profile is not None else None

        def once(name: str) -> frozenset[str]:
            if said is not None:
                return said.get(name, frozenset())
            table = self.tables.get(self.model.rollups[name].table, self.model.rollups[name].table)
            at = con if con is not None else self.con
            comments = self._comments([table], at) if at is not None and PLAIN_NAME.fullmatch(table) else {}
            return said_once(comments.get(table, comments.get(table.lower())))

        def read(name: str) -> frozenset[str]:          # apart from what the statement compiled now records
            return Context().run(rollup_built, self.model, name, None, self.tables, self.dialect)[1]
        if checks is None:
            return Built(days, told=lambda name: untold(self.model, name, read(name), once(name), self._rel))
        if not self.model.repeats and not any(checks.values()):
            return Built(days)
        return Built(days, lambda name: doubted(self.model, read(name), once(name), checks), lambda name: repeating(self.model, read(name)))

    def _keeping(self) -> Self:
        """The engine for a statement that is kept: each table it joins by its key read one row per key, whatever today's check says (kept.py)."""
        out, p = copy.copy(self), self.profile
        out.model = kept(self._given, self._rel, self.dialect.name, *(() if p is None else (p.repeats(), p.types, p.compared, p.enforced)))
        out._ranged = signed(out.model, p)
        return out

    def _comments(self, names: list[str], con: Any) -> dict[str, str]:
        """Table name -> its comment, for the tables of these names the database has (with a comment); empty when its
        catalog cannot be read."""
        if not names:
            return {}
        try:
            rows = self._rows(self.dialect.comments(sorted(set(names))), con, quiet=True)
        except Exception:  # noqa: BLE001 — a catalog this connection cannot read: each table's column is read instead
            return {}
        return {str(n): str(c) for n, c in rows if c}

    def _rows(self, sql: str, con: Any = None, quiet: bool = False) -> list[Any]:
        """Rows of a statement (_fetched); the database's words of a failure are the caller's own, but where they may hold a private value."""
        with self._unquoted(sql):
            return self._fetched(sql, con, quiet)

    @contextmanager
    def _unquoted(self, sql: str) -> Iterator[None]:
        """A database's error may quote a value of a row (`Could not convert string 'ann@x.org'`): of a statement that reads a private column it is not repeated."""
        try:
            yield
        except Exception as e:
            if self.model.private and names_one(sql, every_name(self.model)):
                raise QueryError(f"the database failed on the statement ({type(e).__name__}); its words are not repeated, for they may quote a private column "
                                 "of the model (`private`): the model's owner runs the statement to read them") from None
            raise

    def _fetched(self, sql: str, con: Any, quiet: bool) -> list[Any]:
        """Rows of a statement already in this database's SQL. `quiet`: a statement that may fail (a table not built
        yet) runs in a savepoint on PostgreSQL, so that its failure does not abort the caller's transaction. A statement that is not has one too where
        the caller's transaction is open, and is rolled back where it opened one itself: a failure leaves the connection as it was. In a
        transaction aborted already nothing runs, and a savepoint there is one more error, printed by psycopg."""
        con = con if con is not None else self.con
        if self.dialect.name == "duckdb":
            cur = con.cursor() if con is not None else _duckdb().connect()
            return list(cur.execute(sql).fetchall())
        if con is None:
            raise ValueError(f"running a {self.dialect.name} query needs `con`: a connection to that database")
        if hasattr(con, "query") and hasattr(con, "command"):          # clickhouse-connect client
            return self.dialect.texts(list(con.query(sql).result_rows))
        state = transaction_of(con)
        if state != ABORTED and (quiet and callable(getattr(con, "transaction", None)) or state == OPEN and not self.dialect.setting):      # psycopg 3
            with con.transaction():
                return list(con.execute(sql).fetchall())
        setting = self.dialect.setting
        if setting and state != ABORTED:                                                     # pg_duckdb: on for this statement only
            if not hasattr(con, "transaction"):
                raise ValueError(f"{self.dialect.name} needs a psycopg 3 connection")
            with con.transaction():
                old = con.execute(f"SELECT current_setting('{setting}')").fetchone()[0]
                con.execute(f"SET LOCAL {setting} = true")
                rows = list(con.execute(sql).fetchall())
                con.execute(f"SET LOCAL {setting} = {'true' if old == 'on' or old == 'true' else 'false'}")
            return rows
        cur = con.cursor()                                              # a DB-API connection (psycopg, oracledb and others)
        try:
            cur.execute(sql)
        except Exception as e:
            if state is not None and state not in (OPEN, ABORTED) and not getattr(con, "autocommit", True):
                con.rollback()
            if (plain := self.dialect.unhinted(sql, e)) is None:
                raise
            cur = con.cursor()
            cur.execute(plain)
        return self.dialect.fetch(cur)

    def _command(self, sql: str, con: Any) -> None:
        """Run a statement that returns no rows (DDL) on this database."""
        if self.dialect.name == "duckdb":
            if con is None:
                raise ValueError("materializing a view or a table needs `con`: a DuckDB connection opened for writing")
            con.execute(sql)
            return
        if con is None:
            raise ValueError(f"materializing on {self.dialect.name} needs `con`: a connection to that database")
        if hasattr(con, "query") and hasattr(con, "command"):          # clickhouse-connect client
            con.command(sql)
            return
        cur = con.cursor()
        cur.execute(sql)
        if not getattr(con, "autocommit", True):
            con.commit()

    def _rel(self, t: str) -> str:
        """What stands in FROM for a model table; a fact of changes' table derived from its source's."""
        if (derived := relation(self.model, t, self._rel, self.dialect, self.tables)) is not None:
            return derived
        return physical_relation(self.model, t, self.tables)


def _postgres_version(con: Any) -> str | None:
    """The version of the server, as psycopg (3 and 2) read it when it connected; None: a driver that does not tell, taken for the newest."""
    number = getattr(getattr(con, "info", None), "server_version", None) or getattr(con, "server_version", None)
    return str(number // 10_000) if isinstance(number, int) else None


def _duckdb_version(con: Any) -> str | None:
    """The version of the DuckDB that will run the statements: the connection's, without one that of the package installed; None: neither."""
    if con is not None:
        with suppress(Exception):               # a proxy that takes its own statements only: the package tells
            return str(con.cursor().execute("SELECT version()").fetchone()[0])
    try:
        return metadata.version("duckdb")
    except metadata.PackageNotFoundError:
        return None


def _opened(con: str | Path) -> Any:
    _duckdb()                                  # the message that tells to install it
    return opened(con)


def _duckdb() -> Any:
    try:
        import duckdb
    except ImportError as e:
        raise RuntimeError("running queries needs DuckDB: pip install duckdb (compiling SQL works without it)") from e
    return duckdb
