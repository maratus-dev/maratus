"""Shared part of the second ways of counting: read a few columns, loop in Python, compare with the SQL answer."""

import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from hand import connect, data_path

DATA = data_path(sys.argv[1])


def rows(columns: str, where: str) -> Iterator[tuple]:
    con = connect()
    result = con.execute(f"SELECT {columns} FROM read_parquet('{DATA}/flights_2024.parquet') WHERE {where}")
    while batch := result.fetchmany(20000):
        yield from batch
    con.close()


def minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[2:])


def sched_arrival(dep: str, arr: str, elapsed: float) -> int:
    """Scheduled arrival, minutes after the flight date's midnight in the destination's clock."""
    d, a, e = minutes(dep), minutes(arr), int(elapsed)
    offset = (a - d - e + 720) % 1440 - 720
    return d + e + offset


def compare(name: str, mine: Sequence[Sequence]) -> None:
    con = connect()
    theirs = con.execute((HERE / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", DATA)).fetchall()
    con.close()

    def same(a: object, b: object) -> bool:
        if isinstance(a, float) or isinstance(b, float):
            return a is not None and b is not None and abs(float(a) - float(b)) <= 0.0101
        return a == b

    equal = len(mine) == len(theirs) and all(len(m) == len(t) and all(map(same, m, t)) for m, t in zip(mine, theirs, strict=True))
    print(f"{name}: {'EQUAL' if equal else 'DIFFERENT'} ({len(mine)} rows against {len(theirs)})")
    if not equal:
        for m, t in zip(mine, theirs, strict=False):
            if not all(map(same, m, t)):
                print(" second", tuple(m), "\n sql   ", t)
                break
