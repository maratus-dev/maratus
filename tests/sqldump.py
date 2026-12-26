"""The SQL the engine compiles, written to files: to see that a change of the compiler's code leaves the statements alone.

As a pytest plugin, it records every statement `compile_query` writes while the tests run (the requests of the tests,
the controls, the differential test's drawn requests), keyed by the test, the dialect and the request:

    MARATUS_SQL_DUMP=DIR pytest -p sqldump -p no:randomly --hypothesis-seed=0 ...

As a script, it writes the statements of every control of every model in the repository (examples, packs, bench), for
every dialect, with no database (`controls OUT`), and compares two dumps (`diff A B`):

    python tests/sqldump.py controls DIR [DIALECT ...]
    python tests/sqldump.py diff BEFORE AFTER

A request without `as_of` is answered as of today: compare dumps written on the same day (or write the "before" one
again from the commit it stands for). DIR is outside the repository: the dumps are not kept.
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


class _Recorder:
    def __init__(self, out: Path) -> None:
        self.out, self.test, self.seen = out, "", Counter[str]()
        self.rows: list[dict[str, Any]] = []
        self.depth = 0

    def wrap(self, compile_query: Any) -> Any:
        def recorded(model: Any, query: Any, tables: Any = None, dialect: Any = None, rollups: Any = None) -> Any:
            self.depth += 1
            try:
                compiled = compile_query(model, query, tables, dialect, rollups)
            finally:
                self.depth -= 1
            if self.depth == 0:
                from maratus.dialect import dialect as get_dialect
                request = query if isinstance(query, dict) else {"query": repr(query)}
                key = _key([self.test, get_dialect(dialect).name, model.name, request, tables, rollups])
                self.seen[key] += 1
                self.rows.append({"key": f"{key}#{self.seen[key]}", "sql": compiled.sql, "notes": [n.code for n in compiled.notes],
                                  "sent": compiled.probe.sql if getattr(compiled, "probe", None) is not None else None})
            return compiled
        return recorded


_recorder: _Recorder | None = None


def pytest_configure(config: pytest.Config) -> None:
    global _recorder
    out = os.environ.get("MARATUS_SQL_DUMP")
    if not out:
        return
    from maratus import compiler
    _recorder = _Recorder(Path(out))
    original = compiler.compile_query
    wrapped = _recorder.wrap(original)
    for name, module in list(sys.modules.items()):       # every module that imported the function by name
        if name.startswith("maratus") and getattr(module, "compile_query", None) is original:
            module.compile_query = wrapped


def pytest_runtest_setup(item: pytest.Item) -> None:
    if _recorder:
        _recorder.test = item.nodeid


def pytest_unconfigure(config: pytest.Config) -> None:
    if not _recorder or not _recorder.rows:
        return
    _recorder.out.mkdir(parents=True, exist_ok=True)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    with open(_recorder.out / f"tests_{worker}.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in _recorder.rows)


def controls(out: Path, dialects: tuple[str, ...] = DIALECTS) -> None:
    """The statements of every control of every model in the repository, in every dialect (or in those given)."""
    sys.path.insert(0, str(ROOT / "src"))
    from maratus import ModelError, QueryError, compiler, load
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for path in sorted([*ROOT.glob("examples/**/*.yaml"), *ROOT.glob("bench/**/*.yaml"), *ROOT.glob("src/maratus/packs/**/*.yaml")]):
        try:
            model = load(path)
        except (ModelError, OSError, TypeError, ValueError):
            continue
        for name, c in [*model.controls.items(), *((n, s) for n, s in model.saved.items())]:
            for d in dialects:
                key = _key([str(path.relative_to(ROOT)), name, d])
                try:
                    compiled = compiler.compile_query(model, c.request, dialect=d)
                    rows.append({"key": key, "sql": compiled.sql, "notes": [n.code for n in compiled.notes],
                                  "sent": compiled.probe.sql if getattr(compiled, "probe", None) is not None else None})
                except (QueryError, ModelError) as e:
                    rows.append({"key": key, "sql": f"ERROR {type(e).__name__}: {e}", "notes": []})
    with open(out / "controls.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    print(f"{len(rows)} statements in {out / 'controls.jsonl'}")


def _read(folder: Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for p in sorted(folder.glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            r["sent"] = r.get("sent") or r["sql"]      # without a probe run sends the answer's statement
            rows[f"{p.stem.split('_')[0]}|{r['key']}"] = r
    return rows


def diff(a: Path, b: Path, show: int = 5) -> int:
    """Statements that differ between two dumps (the same key in both); keys in one dump only are counted."""
    x, y = _read(a), _read(b)
    both = x.keys() & y.keys()
    changed = sorted(k for k in both if (x[k]["sql"], x[k]["notes"]) != (y[k]["sql"], y[k]["notes"]))
    print(f"{len(both)} statements in both, {len(changed)} differ; {len(x.keys() - y.keys())} only in {a}, {len(y.keys() - x.keys())} only in {b}")
    sent = sorted(k for k in both if x[k].get("sent", x[k]["sql"]) != y[k].get("sent", y[k]["sql"]) and k not in changed)
    if sent:        # the statement run sends, with the probe of the filter values (probe.py), where the answer's own is the same
        print(f"{len(sent)} more differ in the statement run sends (the probe of filter values): {', '.join(sorted({k.split('|')[0] for k in sent}))}")
    import difflib
    for k in changed[:show]:
        print("\n==", k)
        if x[k]["notes"] != y[k]["notes"]:
            print("notes:", x[k]["notes"], "->", y[k]["notes"])
        for line in difflib.unified_diff(x[k]["sql"].split(" "), y[k]["sql"].split(" "), lineterm="", n=8):
            print(line, end=" ")
        print()
    return 1 if changed else 0


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["controls", out, *only]:
            controls(Path(out), tuple(only) or DIALECTS)
        case ["diff", a, b, *rest]:
            sys.exit(diff(Path(a), Path(b), int(rest[0]) if rest else 5))
        case _:
            sys.exit(__doc__)
