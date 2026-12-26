"""The messages of PostgreSQL's wire protocol, version 3 (the PostgreSQL manual, "Frontend/Backend Protocol"): what the
server writes, and the reading of what a client sends."""
from __future__ import annotations

import asyncio
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .pgtypes import PgType, binary_out, text_out, utf8

PROTOCOL_3 = 196608
SSL_REQUEST, GSS_REQUEST, CANCEL_REQUEST = 80877103, 80877104, 80877102


class ProtocolError(Exception):
    """The client broke the protocol: the connection is closed."""


@dataclass(frozen=True, slots=True)
class Field:
    """A column of an answer: its name and type."""
    name: str
    type: PgType


@dataclass(frozen=True, slots=True)
class Notice:
    """An error or a notice: SQLSTATE, the message, and optionally a detail and a hint."""
    code: str
    message: str
    detail: str = ""
    hint: str = ""
    severity: str = "ERROR"


@dataclass(slots=True)
class Reader:
    """Reads the fields of one message's body in order."""
    data: bytes
    pos: int = field(default=0)

    def int16(self) -> int:
        v: int = struct.unpack_from("!h", self.data, self.pos)[0]
        self.pos += 2
        return v

    def int32(self) -> int:
        v: int = struct.unpack_from("!i", self.data, self.pos)[0]
        self.pos += 4
        return v

    def cstring(self) -> str:
        end = self.data.index(b"\x00", self.pos)
        s = utf8(self.data[self.pos:end])          # BadEncoding: the message is read, the connection goes on
        self.pos = end + 1
        return s

    def take(self, n: int) -> bytes:
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def byte(self) -> str:
        return utf8(self.take(1))


async def read_startup(reader: asyncio.StreamReader, limit: int) -> tuple[int, bytes]:
    """The first message of a connection, which has no type byte: (code, body); at most `limit` bytes."""
    n = struct.unpack("!i", await reader.readexactly(4))[0]
    if not 8 <= n <= limit:
        raise ProtocolError(f"a startup message of {n} bytes")
    body = await reader.readexactly(n - 4)
    return struct.unpack("!i", body[:4])[0], body[4:]


async def read_message(reader: asyncio.StreamReader, limit: int, idle: float | None = None, rest: float | None = None) -> tuple[str, bytes]:
    """(type, body) of the next message, of at most `limit` bytes: its first byte within `idle` seconds, the rest within
    `rest` seconds after it (None: no limit); TimeoutError past them."""
    async with asyncio.timeout(idle):
        kind = await reader.readexactly(1)
    async with asyncio.timeout(rest):
        n = struct.unpack("!i", await reader.readexactly(4))[0]
        if not 4 <= n <= limit:
            raise ProtocolError(f"a message of {n} bytes")
        body = await reader.readexactly(n - 4)
    return kind.decode("latin-1"), body


def startup_parameters(body: bytes) -> dict[str, str]:
    parts = body.split(b"\x00")
    return {parts[i].decode(): parts[i + 1].decode() for i in range(0, len(parts) - 1, 2) if parts[i]}


def _msg(tag: bytes, body: bytes = b"") -> bytes:
    return tag + struct.pack("!i", len(body) + 4) + body


def _cstr(s: str) -> bytes:
    return s.encode() + b"\x00"


def authentication(code: int) -> bytes:
    """0: ok; 3: send the password in clear text."""
    return _msg(b"R", struct.pack("!i", code))


def parameter_status(name: str, value: str) -> bytes:
    return _msg(b"S", _cstr(name) + _cstr(value))


def backend_key(pid: int, secret: int) -> bytes:
    return _msg(b"K", struct.pack("!ii", pid, secret))


def ready(status: str) -> bytes:
    return _msg(b"Z", status.encode())


def row_description(fields: Sequence[Field], formats: Sequence[int]) -> bytes:
    body = struct.pack("!h", len(fields))
    for f, fmt in zip(fields, formats):
        body += _cstr(f.name) + struct.pack("!ihihih", 0, 0, f.type.oid, f.type.length if f.type.length > 0 else -1, -1, fmt)
    return _msg(b"T", body)


def data_row(values: Sequence[Any], fields: Sequence[Field], formats: Sequence[int]) -> bytes:
    body = struct.pack("!h", len(values))
    for v, f, fmt in zip(values, fields, formats):
        if v is None:
            body += struct.pack("!i", -1)
            continue
        b = binary_out(f.type, v) if fmt else text_out(f.type, v)
        body += struct.pack("!i", len(b)) + b
    return _msg(b"D", body)


def command_complete(tag: str) -> bytes:
    return _msg(b"C", _cstr(tag))


def notice(n: Notice) -> bytes:
    """An ErrorResponse (severity ERROR or FATAL) or a NoticeResponse."""
    body = b"S" + _cstr(n.severity) + b"V" + _cstr(n.severity) + b"C" + _cstr(n.code) + b"M" + _cstr(n.message)
    body += (b"D" + _cstr(n.detail) if n.detail else b"") + (b"H" + _cstr(n.hint) if n.hint else b"") + b"\x00"
    return _msg(b"E" if n.severity in ("ERROR", "FATAL") else b"N", body)


def parameter_description(oids: Sequence[int]) -> bytes:
    return _msg(b"t", struct.pack(f"!h{len(oids)}i", len(oids), *oids))


PARSE_COMPLETE, BIND_COMPLETE, CLOSE_COMPLETE = _msg(b"1"), _msg(b"2"), _msg(b"3")
NO_DATA, EMPTY_QUERY, PORTAL_SUSPENDED = _msg(b"n"), _msg(b"I"), _msg(b"s")


def formats(codes: Sequence[int], n: int) -> list[int]:
    """The format of each of n values from the codes a Bind gives: none: all text; one: all alike; else one each."""
    if not codes:
        return [0] * n
    if len(codes) == 1:
        return [codes[0]] * n
    if len(codes) != n:
        raise ProtocolError(f"{len(codes)} format codes for {n} values")
    return list(codes)
