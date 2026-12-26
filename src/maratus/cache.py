"""An optional cache of answers, in the process, for one database: the same statement on the same data is answered
without running it.

    cache = Cache(version=lambda: os.stat("shop.duckdb").st_mtime_ns)          # or the DuckLake snapshot in use
    engine = Engine.from_file("model.yaml", con="shop.duckdb", cache=cache)

The key is the statement's text and the data version, which the caller supplies: a function called once per request
(a DuckLake snapshot number, a file's time, the id of the last load). The cache never decides that data changed: a new
version makes the old entries unreachable, and they leave as the least recently used. The engine keeps no state; the
cache is the caller's object, created and passed by them, as the connection is. Bounded by entries and by the rows of
one answer; safe for threads.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass

from .result import Result


@dataclass(frozen=True, slots=True)
class CacheInfo:
    """What the cache did so far, as functools.lru_cache's cache_info() says it."""
    hits: int
    misses: int
    entries: int
    max_entries: int


class Cache:
    """Answers kept by (statement, data version). `version`: called once per request, returns anything hashable that
    changes when the data does (none of it is read from the database by the cache itself). `max_entries`: the most answers
    kept, the least recently used leave first. `max_rows`: an answer with more rows is not kept (it would push out many
    small ones)."""

    def __init__(self, version: Callable[[], Hashable], max_entries: int = 256, max_rows: int = 100_000):
        if not callable(version):
            raise TypeError("Cache(version=...): a function that returns the version of the data (a snapshot number, a file's time)")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("Cache(max_entries=...): a whole number from 1")
        if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 0:
            raise ValueError("Cache(max_rows=...): a whole number from 0")
        self.version, self.max_entries, self.max_rows = version, max_entries, max_rows
        self._items: OrderedDict[tuple[str, Hashable], Result] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = self._misses = 0
        self._asked: tuple[Hashable, dict[str, str]] | None = None

    def key(self, sql: str) -> tuple[str, Hashable]:
        """The key of a statement on the data as it is now: its text and the version the caller's function gives."""
        return sql, self.version()

    def get(self, key: tuple[str, Hashable]) -> Result | None:
        """The answer kept under the key, or None."""
        with self._lock:
            value = self._items.get(key)
            if value is None:
                self._misses += 1
                return None
            self._items.move_to_end(key)
            self._hits += 1
            return value

    def put(self, key: tuple[str, Hashable], value: Result) -> None:
        """Keep an answer, unless it has more than max_rows rows."""
        if len(value.rows) > self.max_rows:
            return
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def once(self, what: Hashable, read: Callable[[], dict[str, str]]) -> dict[str, str]:
        """What the engine asks of the data as it is now, asked once a version: which tables were written to since its profile (table_stamps.py)."""
        key = (what, self.version())
        with self._lock:
            if self._asked is not None and self._asked[0] == key:
                return self._asked[1]
        found = read()
        with self._lock:
            self._asked = key, found
        return found

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._asked = None

    def info(self) -> CacheInfo:
        with self._lock:
            return CacheInfo(self._hits, self._misses, len(self._items), self.max_entries)
