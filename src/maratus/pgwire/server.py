"""The server: one asyncio task per connection, speaking PostgreSQL's wire protocol 3 (startup, a password in clear text,
the simple query protocol and the extended one: Parse, Bind, Describe, Execute, Sync). A statement runs in a thread of
the endpoint's own pool, one thread per connection allowed, so that a long query holds no other connection up.

What a client may take is bounded by limits.py: connections at once, seconds and bytes before its password is checked,
bytes of a message after it. A wrong user and a wrong password get the same answer, as PostgreSQL's; a message that
breaks the protocol ends the connection with SQLSTATE 08P01, its traceback logged at DEBUG, never printed; text that is
not UTF-8 is an error of its statement (22021), as in PostgreSQL, and the connection goes on."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

from .answer import Failed, Outcome, Responder
from .catalog import Session
from .limits import Limits
from .messages import (
    BIND_COMPLETE,
    CANCEL_REQUEST,
    CLOSE_COMPLETE,
    EMPTY_QUERY,
    GSS_REQUEST,
    NO_DATA,
    PARSE_COMPLETE,
    PORTAL_SUSPENDED,
    PROTOCOL_3,
    SSL_REQUEST,
    Notice,
    ProtocolError,
    Reader,
    authentication,
    backend_key,
    command_complete,
    data_row,
    formats,
    notice,
    parameter_description,
    parameter_status,
    read_message,
    read_startup,
    ready,
    row_description,
    startup_parameters,
)
from .pgtypes import BY_OID, TEXT, BadEncoding, BadParameter, read_parameter
from .reading import Refused
from .settings import State, settings, startup

LOG = logging.getLogger(__name__)
SHOWN = ("server_version", "server_encoding", "client_encoding", "DateStyle", "TimeZone", "integer_datetimes", "IntervalStyle",
         "standard_conforming_strings", "is_superuser", "session_authorization", "application_name", "default_transaction_read_only",
         "in_hot_standby")


@dataclass(frozen=True, slots=True)
class Access:
    """Who may connect: a password (none: anyone who reaches the port), and optionally the one user name accepted."""
    password: str | None = None
    user: str | None = None


def loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(slots=True)
class Statement:
    sql: str
    types: list[int]


@dataclass(slots=True)
class Portal:
    statement: Statement
    params: list[Any]
    formats: list[int]
    outcome: Outcome | None = None
    sent: int = 0


@dataclass(slots=True)
class Endpoint:
    """What the connections share: the responder, who may connect, the limits, the threads statements run in (one per
    connection allowed: a connection runs one statement at a time, so none waits for a thread), the connections open."""
    responder: Responder
    access: Access
    limits: Limits
    pool: ThreadPoolExecutor
    open: int = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.open >= self.limits.connections:
            await self._refuse(reader, writer)
            return
        self.open += 1
        try:
            await Connection(self.responder, self.access, reader, writer, self.limits, self.pool).run()
        finally:
            self.open -= 1

    async def _refuse(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One connection too many: its startup read (TLS declined), then SQLSTATE 53300, as PostgreSQL answers, so that
        the driver shows why; a client that does not send it within a few seconds is closed without a word."""
        try:
            async with asyncio.timeout(5):
                code = SSL_REQUEST
                while code in (SSL_REQUEST, GSS_REQUEST):
                    code, _ = await read_startup(reader, self.limits.startup_message)
                    if code in (SSL_REQUEST, GSS_REQUEST):
                        writer.write(b"N")
                        await writer.drain()
            if code != CANCEL_REQUEST:
                await _say(writer, Notice("53300", "sorry, too many clients already", severity="FATAL"))
        except (asyncio.IncompleteReadError, OSError, TimeoutError, ProtocolError):
            pass
        finally:
            writer.close()


async def _say(writer: asyncio.StreamWriter, n: Notice) -> None:
    """An error to a client that may not read it: given up after a few seconds."""
    try:
        writer.write(notice(n))
        async with asyncio.timeout(5):
            await writer.drain()
    except (OSError, TimeoutError):
        pass


@dataclass(slots=True)
class Connection:
    responder: Responder
    access: Access
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    limits: Limits = field(default_factory=Limits)
    pool: ThreadPoolExecutor | None = None
    state: State | None = None
    statements: dict[str, Statement] = field(default_factory=dict)
    portals: dict[str, Portal] = field(default_factory=dict)
    skipping: bool = False                  # after an error in the extended protocol: until Sync

    async def run(self) -> None:
        try:
            async with asyncio.timeout(self.limits.auth_timeout):
                started = await self._start()
            if started:
                await self._loop()
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError):
            pass                                        # the client went away, or was too slow: nothing to say
        except ProtocolError as e:
            await _say(self.writer, Notice("08P01", f"protocol violation: {e}", severity="FATAL"))
        except Exception:
            LOG.debug("a connection ended by a malformed message", exc_info=True)
            await _say(self.writer, Notice("08P01", "invalid message format", severity="FATAL"))
        finally:
            self.writer.close()

    async def _start(self) -> bool:
        body = b""
        while True:
            code, body = await read_startup(self.reader, self.limits.startup_message)
            if code in (SSL_REQUEST, GSS_REQUEST):       # no TLS: the client goes on in clear, or gives up
                self.writer.write(b"N")
                await self.writer.drain()
                continue
            if code == CANCEL_REQUEST:
                return False
            if code != PROTOCOL_3:
                await self._fatal("08P01", f"protocol {code >> 16}.{code & 0xFFFF} is not supported: 3.0 only")
                return False
            break
        params = startup_parameters(body)
        user, database = params.get("user", ""), params.get("database") or params.get("user", "")
        if self.access.password is not None:            # the user and the password checked together: one answer for both
            self.writer.write(authentication(3))
            await self.writer.drain()
            kind, body = await read_message(self.reader, self.limits.auth_message)
            given = body.split(b"\x00", 1)[0] if kind == "p" else b""     # bytes, as PostgreSQL compares them: not UTF-8 is a wrong password
            right = hmac.compare_digest(given, self.access.password.encode())
            if self.access.user is not None:
                right = hmac.compare_digest(user.encode(), self.access.user.encode()) and right
            if not right:
                await self._fatal("28P01", f'password authentication failed for user "{user}"')
                return False
        elif self.access.user is not None and user != self.access.user:
            await self._fatal("28000", f'role "{user}" is not allowed to connect')
            return False
        try:
            asked = startup(params)
        except Refused as e:
            await self._say_fatal(replace(e.notice, severity="FATAL"))
            return False
        session = Session(user, database, settings(user, database, params.get("application_name", "")) | asked)
        self.state = State(session)
        out = authentication(0)
        names = {n.lower(): n for n in SHOWN}
        for k, v in session.settings.items():
            if k in names:
                out += parameter_status(names[k], v)
        out += backend_key(os.getpid() & 0x7FFFFFFF, secrets.randbits(31)) + ready("I")
        self.writer.write(out)
        await self.writer.drain()
        return True

    async def _fatal(self, code: str, message: str) -> None:
        await self._say_fatal(Notice(code, message, severity="FATAL"))

    async def _say_fatal(self, n: Notice) -> None:
        self.writer.write(notice(n))
        await self.writer.drain()

    async def _loop(self) -> None:
        while True:
            kind, body = await read_message(self.reader, self.limits.message, self.limits.idle_timeout, self.limits.message_timeout)
            if kind == "X":
                return
            if self.skipping and kind != "S":
                continue
            match kind:
                case "Q":
                    try:
                        text = Reader(body).cstring()
                    except BadEncoding as e:
                        self._error(Notice("22021", str(e)))
                        self.writer.write(ready(self._tx()))
                        await self.writer.drain()
                        continue
                    await self._simple(text)
                case "P" | "B" | "D" | "E" | "C":
                    try:
                        await self._extended(kind, Reader(body))
                    except Failed as e:
                        self._error(e.notice)
                        self.skipping = True
                    except BadEncoding as e:
                        self._error(Notice("22021", str(e)))
                        self.skipping = True
                case "S":
                    self.skipping = False
                    self.portals.pop("", None)
                    self.writer.write(ready(self._tx()))
                    await self.writer.drain()
                case "H":
                    await self.writer.drain()
                case _:
                    self._error(Notice("08P01", f"message {kind!r} is not supported (COPY and function calls are not)"))
                    self.writer.write(ready(self._tx()))
                    await self.writer.drain()

    def _tx(self) -> str:
        return self.state.tx if self.state is not None else "I"

    def _error(self, n: Notice) -> None:
        if self.state is not None and self.state.tx == "T":
            self.state.tx = "E"
        self.writer.write(notice(n))

    async def _answer(self, sql: str, params: list[Any], describe: bool = False) -> Outcome:
        assert self.state is not None
        return await asyncio.get_running_loop().run_in_executor(self.pool, self.responder.answer, sql, params, self.state, describe)

    async def _simple(self, text: str) -> None:
        """A query of the simple protocol: its statements one after another, rows in text; an error stops them. Several statements are one
        transaction, as in PostgreSQL: SET LOCAL holds to their end, and an error undoes the settings given among them."""
        assert self.state is not None
        statements = [s for s in _split(text) if s.strip()]
        right = True
        if not statements:
            self.writer.write(EMPTY_QUERY)
        for sql in statements:
            if len(statements) > 1:
                self.state.open()
            try:
                outcome = await self._answer(sql, [])
            except Failed as e:
                self._error(e.notice)
                right = False
                break
            self._send(outcome, None, 0)
            await self.writer.drain()
        if self.state.tx == "I":
            self.state.close(right)
        self.writer.write(ready(self._tx()))
        await self.writer.drain()

    def _send(self, o: Outcome, codes: list[int] | None, limit: int, portal: Portal | None = None, describe: bool = True) -> bool:
        """Notices, the row description, rows (at most `limit` when it is not 0) and the command tag; False when the portal
        is suspended with rows left."""
        if o.empty:
            self.writer.write(EMPTY_QUERY)
            return True
        start = portal.sent if portal is not None else 0
        if start == 0:
            for n in o.notices:
                self.writer.write(notice(n))
        if o.fields is None:
            self.writer.write(command_complete(o.tag))
            return True
        fmts = formats(codes or [], len(o.fields))
        if describe:
            self.writer.write(row_description(o.fields, fmts))
        end = len(o.rows) if not limit else min(len(o.rows), start + limit)
        for r in o.rows[start:end]:
            self.writer.write(data_row(r, o.fields, fmts))
        if portal is not None:
            portal.sent = end
        if end < len(o.rows):
            self.writer.write(PORTAL_SUSPENDED)
            return False
        self.writer.write(command_complete(f"SELECT {len(o.rows)}" if o.tag.startswith("SELECT") else o.tag))
        return True

    async def _extended(self, kind: str, r: Reader) -> None:
        match kind:
            case "P":
                name, sql = r.cstring(), r.cstring()
                types = [r.int32() for _ in range(r.int16())]
                self.statements[name] = Statement(sql, types)
                self.writer.write(PARSE_COMPLETE)
            case "B":
                self._bind(r)
                self.writer.write(BIND_COMPLETE)
            case "D":
                await self._describe(r.byte(), r.cstring())
            case "E":
                name, limit = r.cstring(), r.int32()
                p = self._portal(name)
                if p.outcome is None:
                    p.outcome = await self._answer(p.statement.sql, p.params)
                self._send(p.outcome, p.formats, limit, p, describe=False)
            case "C":
                what, name = r.byte(), r.cstring()
                (self.statements if what == "S" else self.portals).pop(name, None)
                self.writer.write(CLOSE_COMPLETE)

    def _bind(self, r: Reader) -> None:
        portal, name = r.cstring(), r.cstring()
        st = self.statements.get(name)
        if st is None:
            raise Failed(Notice("26000", f'prepared statement "{name}" does not exist'))
        codes = [r.int16() for _ in range(r.int16())]
        n = r.int16()
        values = []
        for _ in range(n):
            size = r.int32()
            values.append(None if size < 0 else r.take(size))
        fmts = formats(codes, n)
        try:
            params = [read_parameter(st.types[i] if i < len(st.types) else 0, bool(fmts[i]), v) for i, v in enumerate(values)]
        except BadEncoding as e:
            raise Failed(Notice("22021", str(e))) from e
        except BadParameter as e:
            raise Failed(Notice("22P02", str(e))) from e
        result = [r.int16() for _ in range(r.int16())]
        self.portals[portal] = Portal(st, params, result)

    async def _describe(self, what: str, name: str) -> None:
        if what == "S":
            st = self.statements.get(name)
            if st is None:
                raise Failed(Notice("26000", f'prepared statement "{name}" does not exist'))
            n = _parameters(st.sql)
            types = [(st.types[i] if i < len(st.types) and st.types[i] else TEXT.oid) for i in range(n)]
            self.writer.write(parameter_description([t if t in BY_OID else TEXT.oid for t in types]))
            outcome = await self._answer(st.sql, [None] * n, describe=True)
            self._describe_rows(outcome, [])
            return
        p = self._portal(name)
        if p.outcome is None:
            p.outcome = await self._answer(p.statement.sql, p.params)
        self._describe_rows(p.outcome, p.formats)

    def _describe_rows(self, o: Outcome, codes: list[int]) -> None:
        if o.fields is None or o.empty:
            self.writer.write(NO_DATA)
            return
        self.writer.write(row_description(o.fields, formats(codes, len(o.fields))))

    def _portal(self, name: str) -> Portal:
        p = self.portals.get(name)
        if p is None:
            raise Failed(Notice("34000", f'portal "{name}" does not exist'))
        return p


def _parameters(sql: str) -> int:
    """How many parameters ($1, $2, ...) a statement has: the largest number outside quotes."""
    n = 0
    for part in _unquoted(sql):
        for i in range(len(part) - 1):
            if part[i] == "$" and part[i + 1].isdigit():
                j = i + 1
                while j < len(part) and part[j].isdigit():
                    j += 1
                n = max(n, int(part[i + 1:j]))
    return n


def _unquoted(sql: str) -> list[str]:
    """The pieces of a statement outside '...' and "..." quotes."""
    out, buf, quote = [], "", ""
    for ch in sql:
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "'\"":
            out.append(buf)
            buf, quote = "", ch
            continue
        buf += ch
    return [*out, buf]


def _split(text: str) -> list[str]:
    """The statements of a simple query: split on semicolons outside quotes and comments."""
    out, buf, i, quote = [], [], 0, ""
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif text.startswith("--", i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            buf.append(text[i:end])
            i = end
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i)
            end = len(text) if end < 0 else end + 2
            buf.append(text[i:end])
            i = end
            continue
        elif ch == ";":
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return out
