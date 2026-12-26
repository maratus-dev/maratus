"""Compare the engine's answers to the spec's requests with another calculation's, request by request.

    python bench/store/compare.py ENGINE_DIR OTHER_DIR [--only q01 ...] [--tolerance 1e-6] [--show 5]

Both directories hold one CSV per request (SPEC.md section 4). Rows are matched by the request's keys (its `by`, and
`is_total`); a number agrees when the relative difference is within the tolerance (sums of floats added in another
order differ in the last places), an empty value only with an empty one, any other value as text. Prints one line per
request and the first differing rows, then the verdict; exit 1 when a request differs or is missing.
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run import REQUESTS  # the request ids and their keys


def read(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


def number(v: str) -> float | None:
    try:
        return float(v)
    except ValueError:
        return None


def same(a: str, b: str, tol: float) -> bool:
    if a == b:
        return True
    if a == "" or b == "":
        return False
    x, y = number(a), number(b)
    if x is None or y is None:
        return a.strip().lower() == b.strip().lower()
    if math.isnan(x) or math.isnan(y):
        return False
    return abs(x - y) <= tol * max(abs(x), abs(y), 1e-12)


def key_of(row: list[str], idx: list[int]) -> tuple[str, ...]:
    out = []
    for i in idx:
        v = row[i]
        n = number(v)
        out.append(repr(n) if n is not None and v != "" else v.lower())   # 3 and 3.0, true and True are one key
    return tuple(out)


def compare(rid: str, mine: Path, other: Path, tol: float, show: int) -> bool:
    if not other.exists():
        print(f"{rid:36} MISSING in {other.parent}")
        return False
    h1, r1 = read(mine)
    h2, r2 = read(other)
    if h1 != h2:
        print(f"{rid:36} COLUMNS differ: {h1} against {h2}")
        return False
    base = REQUESTS[rid][0]
    keys = [*base.get("by", []), *(["is_total"] if base.get("totals") else [])]
    idx = [h1.index(k) for k in keys]
    a = {key_of(r, idx): r for r in r1}
    b = {key_of(r, idx): r for r in r2}
    bad = []
    for k in sorted(a.keys() | b.keys()):
        if k not in a or k not in b:
            bad.append(f"  row {k}: only in {'the engine' if k in a else 'the other'}")
            continue
        cols = [h1[j] for j in range(len(h1)) if j not in idx and not same(a[k][j], b[k][j], tol)]
        if cols:
            bad.append(f"  row {k}: " + ", ".join(f"{c} {a[k][h1.index(c)]!r} / {b[k][h1.index(c)]!r}" for c in cols))
    print(f"{rid:36} {'ok' if not bad else f'{len(bad)} rows differ'} ({len(r1)} rows / {len(r2)})")
    for line in bad[:show]:
        print(line)
    return not bad


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("engine", type=Path)
    ap.add_argument("other", type=Path)
    ap.add_argument("--only", nargs="+")
    ap.add_argument("--tolerance", type=float, default=1e-6)
    ap.add_argument("--show", type=int, default=5)
    a = ap.parse_args()
    bad, n = [], 0
    for rid in REQUESTS:
        if a.only and not any(rid.startswith(o) for o in a.only):
            continue
        n += 1
        mine = a.engine / f"{rid}.csv"
        if not mine.exists():
            print(f"{rid:36} MISSING in {a.engine}")
            bad.append(rid)
        elif not compare(rid, mine, a.other / f"{rid}.csv", a.tolerance, a.show):
            bad.append(rid)
    # the verdict is the last line too, so that it survives a pipe (whose exit code is the last command's)
    print(f"DIFFER: {len(bad)} of {n} requests ({', '.join(bad)}); exit 1" if bad else f"SAME: all {n} requests; exit 0")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
