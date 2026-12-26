"""Ask the twenty questions of the engine and compare with the hand-written SQL: python check.py DATA_DIR [qNN ...]."""

import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
DATA = "C:/unused"
FILES = [
    "attendance_2015_2018", "attendance_2018_2019", "demographics_2011_2016", "demographics_2013_2018", "demographics_2017_2022",
    "math_2013_2023", "ela_2013_2023",
]


def connect(data: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    tmp = HERE.parents[1] / ".slot" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{tmp.as_posix()}'")
    for name in FILES:
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{data}/{name}.parquet')")
    return con



def pick(row: dict, *names: str) -> tuple:
    return tuple(row[n] for n in names)


def table(rows: list, keys: tuple, values: tuple) -> dict:
    out = {}
    for row in rows:
        key = pick(row, *keys)
        assert key not in out, f"two rows for {key}"
        out[key] = pick(row, *values)
    return out


def engine_rows(rows: list, keys: tuple, total: str | None) -> list:
    """The totals row gets the hand answer's label in its first key."""
    for row in rows:
        if total is not None and (row.get("is_total") or row.get(f"is_total_{keys[-1]}")):
            row[keys[-1]] = total
    return rows


def same(a: object, b: object, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b)
    return abs(float(a) - float(b)) <= tol + 1e-9


def compare(hand: dict, got: dict, tols: tuple, ordered: bool) -> list:
    problems = []
    if set(hand) != set(got):
        problems.append(f"keys: only hand {sorted(set(hand) - set(got), key=str)[:5]}, only engine {sorted(set(got) - set(hand), key=str)[:5]}")
    elif ordered and list(hand) != list(got):
        problems.append("order differs")
    for key in set(hand) & set(got):
        for i, (a, b, tol) in enumerate(zip(hand[key], got[key], tols, strict=True)):
            if not same(a, b, tol):
                problems.append(f"{key} value {i}: hand {a}, engine {b}")
    return problems


def main() -> None:
    from questions_requests import QUESTIONS

    from maratus import Engine

    data = Path(sys.argv[1])
    data = (data / "parquet" if (data / "parquet").is_dir() else data).as_posix()
    con = connect(data)
    engine = Engine.from_file(str(HERE / "model.yaml"), con=con)
    wanted = [a for a in sys.argv[2:] if not a.startswith("--")] or sorted(QUESTIONS)
    for name in wanted:
        q = QUESTIONS[name]
        start = time.perf_counter()
        cursor = con.execute((HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data))
        columns = [d[0] for d in cursor.description]
        hand_rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        hand_seconds = time.perf_counter() - start
        if q.request is None:
            print(f"{name} NOT SAID ({len(hand_rows)} hand rows, hand {hand_seconds:.2f} s): {q.why}")
            continue
        start = time.perf_counter()
        answer = engine.run(q.request)
        engine_seconds = time.perf_counter() - start
        got_rows = [dict(zip(answer.columns, row, strict=True)) for row in answer.rows]
        got_rows = engine_rows(got_rows, q.keys, q.total)
        if q.reshape:
            hand_rows = q.reshape(hand_rows)
        if "--break" in sys.argv:
            # prove the comparison can fail: one hand number of the first row is changed by one
            column = q.hand_values[-1]
            hand_rows[0] = {**hand_rows[0], column: float(hand_rows[0][column] or 0) + 1}
        hand = table(hand_rows, q.hand_keys, q.hand_values)
        got = table([r for r in got_rows if q.keep(r)], q.keys, q.values)
        got = {tuple(q.key(v) for v in k): v for k, v in got.items()}
        hand = {tuple(q.key(v) for v in k): v for k, v in hand.items()}
        tols = q.tols if isinstance(q.tols, tuple) else (q.tols,) * len(q.values)
        problems = compare(hand, got, tols, q.ordered)
        cells = len(hand) * len(q.values)
        verdict = q.verdict if not problems else f"DIFFERS in {len(problems)} values"
        if problems and q.why:
            verdict = f"{q.verdict}, {verdict} ({q.why})"
        print(f"{name} {verdict}: {len(hand)} hand rows, {len(got)} engine rows, {cells} values, engine {engine_seconds:.2f} s, hand {hand_seconds:.2f} s")
        for problem in problems[:6]:
            print(f"   {problem}")
        if "--notes" in sys.argv or "NOTES" in __import__("os").environ:
            for note in answer.notes:
                print(f"   note {note.code}: {str(note)[:200]}")


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    main()
