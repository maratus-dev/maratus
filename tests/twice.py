"""The same request compiled twice, as it is and with what only saves work turned off (savings.py), and the rows of the two compared."""
from __future__ import annotations

import contextlib
import copy
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import rows_of

from maratus import Engine, ModelError, QueryError, savings


@contextlib.contextmanager
def without(*off: savings.Saving) -> Iterator[None]:
    """The compiler without these savings; without all of them when none is named."""
    before, savings.OFF = savings.OFF, frozenset(off or savings.ALL)
    try:
        yield
    finally:
        savings.OFF = before


def same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return bool(a == pytest.approx(b, rel=1e-9, abs=1e-9, nan_ok=True))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return bool(a == b)


def _place(row: tuple, width: int, flags: int) -> tuple:
    return (*(bool(f) for f in row[len(row) - flags:]), *((v is None, str(type(v)), v) for v in row[:width]))


def difference(engine: Engine, con: Any, req: dict[str, Any], *off: savings.Saving) -> str | None:
    """What differs between the two answers to a request, None where nothing does; "refused" and "same sql" are said by `compared`."""
    return compared(engine, con, req, *off)[1]


def compared(engine: Engine, con: Any, req: dict[str, Any], *off: savings.Saving) -> tuple[str, str | None]:
    """What became of the request ("refused", "alike": the same statement, "compared") and the difference, if there is one."""
    found = []
    for how in (contextlib.nullcontext(), without(*off)):
        with how:
            try:
                found.append(engine.compile(copy.deepcopy(req)))
            except (QueryError, ModelError) as e:
                found.append(f"{type(e).__name__}: {e}")
    one, two = found
    if isinstance(one, str) or isinstance(two, str):
        return "refused", None if one == two else f"refused by one only: {one if isinstance(one, str) else two}"
    if one.sql == two.sql:
        return "alike", None
    width, flags = len(one.keys), len(one.flags)
    first, second = (sorted(rows_of(con, c.sql), key=lambda r: _place(r, width, flags)) for c in (one, two))
    if one.columns != two.columns or len(first) != len(second):
        return "compared", f"{len(first)} rows and {len(second)} without savings: {first[:5]} ... {second[:5]}"
    for a, b in zip(first, second):
        if not same(a, b):
            return "compared", f"{a} and without savings {b}"
    return "compared", None


def watched(script: str, args: list[str]) -> int:
    """Run a field's check.py with every request it asks compared as above, over the data it reads. Exit 1 on a difference."""
    import runpy
    import sys
    import time
    from collections import Counter
    from pathlib import Path
    became, wrong, plain = Counter[str](), 0, Engine.run

    def run(self: Engine, *a: Any, **kw: Any) -> Any:
        nonlocal wrong
        answer = plain(self, *a, **kw)
        began = time.perf_counter()
        asked = dict(kw) if not a else {**a[0], **kw} if isinstance(a[0], dict) else {"measures": a[0], **kw}
        what, differs = compared(self, self.con, asked)
        became[what] += 1
        wrong += differs is not None
        print(f"  twice: {what}, {time.perf_counter() - began:.1f} s" + (f": DIFFERS {asked}\n    {differs}" if differs else ""), flush=True)
        return answer
    Engine.run = run            # type: ignore[method-assign]
    sys.path.insert(0, str(Path(script).resolve().parent))
    sys.argv = [script, *args]
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as e:
        print("exit of the check:", e.code)
    print(f"twice: {dict(became)}, {wrong} differ")
    return 1 if wrong else 0


if __name__ == "__main__":         # python tests/twice.py bench/staff/check.py ../data/staff q01 q02
    import sys
    sys.exit(watched(sys.argv[1], sys.argv[2:]))
