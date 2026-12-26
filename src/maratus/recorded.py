"""The model tables a statement reads, recorded where the builder writes each one's relation (builder/core.py `rel`): a
table joined by its key, a lookup's or a dimension's table read in an inner query, the entity's table read as a fact.
The answer's key notes (repeated.py) name the keyed tables among them; searching the statement's text for its joins
missed the ones an inner query reads (the review of 20 Dec 2026, R1 finding 3).

A recording lasts while one call compiles (`with recording() as read:`), so every builder that call makes, inner
statements too, adds to it; nothing is kept after the call (the engine holds no state between calls). A recording
inside another adds to the outer one as well."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_READ: ContextVar[set[str] | None] = ContextVar("tables_read", default=None)


@contextmanager
def recording() -> Iterator[set[str]]:
    """The model tables read by the statements compiled inside the block."""
    outer, read = _READ.get(), set[str]()
    token = _READ.set(read)
    try:
        yield read
    finally:
        _READ.reset(token)
        if outer is not None:
            outer |= read


@contextmanager
def recording_apart() -> Iterator[set[str]]:
    """The model tables read inside the block, not recorded outside it: whoever writes them says it when the statement is sure to read them."""
    read = set[str]()
    token = _READ.set(read)
    try:
        yield read
    finally:
        _READ.reset(token)


@contextmanager
def recording_but(name: str) -> Iterator[None]:
    """What is read inside the block, recorded but for `name`: a table whose reader makes its rows one per key itself."""
    outer, read = _READ.get(), set[str]()
    token = _READ.set(read)
    try:
        yield
    finally:
        _READ.reset(token)
        if outer is not None:
            outer |= read - {name}


def record(table: str) -> None:
    """A model table a statement reads (nothing when no recording is open)."""
    if (read := _READ.get()) is not None:
        read.add(table)
