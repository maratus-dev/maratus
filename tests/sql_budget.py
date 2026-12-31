"""What the SQL of every control costs, kept in files: the size of the statement, its CTEs, how often it reads each table.

    python tests/sql_budget.py diff [TEXT]            # each control that costs other than its file says; TEXT: of the models whose path holds it
    python tests/sql_budget.py write [TEXT]           # the new numbers of what is over its budget, and of the controls that came and went
    python tests/sql_budget.py write --all [TEXT]     # of every control: after a saving, so that it is not lost unseen later

tests/test_sql_budget.py compares every statement with its budget: a read of a table more, two CTEs more or a statement a tenth longer fails. A time is
noise on a shared machine, and these three are the same everywhere; a slow plan starts with them (a fact read once more, a condition written out again in
every CTE). A change that is worth what it costs writes the new numbers, and they are in its diff.

The files: `sql_budget.json` beside each model of bench/, and bench/sql_budget.json for the shop (with the questions of bench/bench.py) and the packs.
Counted for DuckDB, PostgreSQL and ClickHouse, whose statements are shaped apart. `scans`, for the shop: how often DuckDB's own plan reads each table,
with the version it was asked of.
"""
from __future__ import annotations

import json
import runpy
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import sqlglot
from sqlglot import exp

from maratus import Model, load
from maratus.compiler import compile_query

DIALECTS = {"duckdb": "duckdb", "postgres": "postgres", "clickhouse": "clickhouse"}          # ours -> sqlglot's
AS_OF = "2026-03-20"                    # of a control that names no day: today's would cost another number of characters some day
LONGER, CTES, READS = 0.1, 1, 0         # what a statement may grow by: a tenth of its size, one CTE, no read
SHORT = 200                             # characters that are no tenth of anything: a short statement may grow by them
SHOP = ROOT / "examples" / "shop" / "model.yaml"
PACKS = ROOT / "src" / "maratus" / "packs"


@dataclass(frozen=True)
class Cost:
    size: int
    ctes: int
    reads: dict[str, int]

    def over(self, budget: Cost) -> list[str]:
        """What is past the budget, in words."""
        out = []
        if self.size > budget.size + max(SHORT, LONGER * budget.size):
            out.append(f"{budget.size:,} characters -> {self.size:,}")
        if self.ctes > budget.ctes + CTES:
            out.append(f"{budget.ctes} CTEs -> {self.ctes}")
        return out + [f"{t} read {budget.reads.get(t, 0)} times -> {n}" for t, n in self.reads.items() if n > budget.reads.get(t, 0) + READS]


def cost(sql: str, dialect: str) -> Cost:
    """A CTE is counted once however often it is read; a table wherever a FROM or a JOIN names it."""
    tree = sqlglot.parse_one(sql, read=DIALECTS[dialect])
    ctes = [c.alias.lower() for c in tree.find_all(exp.CTE)]
    names = (".".join(p.name for p in t.parts).lower() for t in tree.find_all(exp.Table))
    return Cost(len(sql), len(ctes), dict(sorted(Counter(n for n in names if n and n not in ctes).items())))


def scans(con: Any, sql: str) -> dict[str, int]:
    """Table -> the number of times DuckDB's physical plan reads it: a CTE it writes out in two places is two."""
    out: Counter[str] = Counter()

    def walk(node: dict[str, Any]) -> None:
        if node.get("name") in ("SEQ_SCAN", "TABLE_SCAN"):
            out[str(node.get("extra_info", {}).get("Table", "?")).rsplit(".", 1)[-1]] += 1
        for child in node.get("children", []):
            walk(child)
    for root in json.loads(con.execute("EXPLAIN (FORMAT json) " + sql).fetchall()[0][1]):
        walk(root)
    return dict(sorted(out.items()))


def kept_in(model: Path) -> Path:
    """The file of a model's budgets."""
    bench = ROOT / "bench"
    return model.parent / "sql_budget.json" if model.is_relative_to(bench) else bench / "sql_budget.json"


def models() -> list[Path]:
    """Every model of the repository with a control or a saved request; not the shop's copy that the bench of assistants reads."""
    found = [SHOP, *sorted((ROOT / "bench").glob("*/model.yaml")), *sorted(PACKS.glob("*.yaml"))]
    return [p for p in found if any(line.startswith(("controls:", "saved:")) for line in p.read_text(encoding="utf-8").splitlines())]


@cache
def model_of(path: Path) -> Model:
    return load(path)


def requests(path: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    """Name -> request: a model's controls and saved requests, and for the shop the questions bench/bench.py times."""
    model = model_of(path)
    asked = {**{n: c.request for n, c in model.controls.items()}, **{n: s.request for n, s in model.saved.items()}}
    if path == SHOP:
        asked |= runpy.run_path(str(ROOT / "bench" / "bench.py"))["QUERIES"]          # not an import: `bench` is a folder to other tests
    for name, request in asked.items():
        yield f"{path.stem if path.is_relative_to(PACKS) else path.parent.name}: {name}", {"as_of": AS_OF, **request}


def sql_of(path: Path, request: dict[str, Any], dialect: str) -> str:
    return compile_query(model_of(path), request, dialect=dialect).sql


def costs(path: Path) -> dict[str, dict[str, Cost]]:
    return {name: {d: cost(sql_of(path, request, d), d) for d in DIALECTS} for name, request in requests(path)}


def read(file: Path) -> dict[str, Any]:
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}


def budgets(path: Path) -> dict[str, dict[str, Cost]]:
    mine = f"{path.stem if path.is_relative_to(PACKS) else path.parent.name}: "
    return {name: {d: Cost(*kept[d]) for d in DIALECTS} for name, kept in read(kept_in(path)).get("statements", {}).items() if name.startswith(mine)}


def shop_scans() -> dict[str, dict[str, int]]:
    import duckdb
    con = duckdb.connect()
    con.execute((SHOP.parent / "data.sql").read_text(encoding="utf-8"))
    return {name: scans(con, sql_of(SHOP, request, "duckdb")) for name, request in requests(SHOP)}


def written(content: dict[str, Any]) -> str:
    """A line for a statement, so that a change of one is a line of the diff."""
    lines = []
    for section, value in content.items():
        if isinstance(value, dict):
            inner = ",\n".join(f"    {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(value.items()))
            lines.append(f"  {json.dumps(section)}: {{\n{inner}\n  }}")
        else:
            lines.append(f"  {json.dumps(section)}: {json.dumps(value)}")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def write(text: str, whole: bool) -> None:
    files: dict[Path, dict[str, Any]] = {}
    for path in models():
        if text not in path.as_posix():
            continue
        file = kept_in(path)
        content = files.setdefault(file, read(file) or {"statements": {}})
        before, now = budgets(path), costs(path)
        for name in before.keys() - now.keys():
            del content["statements"][name]
        for name, by in now.items():
            if whole or name not in before or any(by[d].over(before[name][d]) for d in DIALECTS):
                content["statements"][name] = {d: [c.size, c.ctes, c.reads] for d, c in by.items()}
        if path == SHOP:
            import duckdb
            content["duckdb"], content["scans"] = duckdb.__version__, shop_scans()
    for file, content in files.items():
        file.write_text(written(content), encoding="utf-8", newline="\n")
        print(f"{file.relative_to(ROOT)}: {len(content['statements'])} statements")


def diff(text: str) -> int:
    changed = 0
    for path in models():
        if text not in path.as_posix():
            continue
        before = budgets(path)
        for name, by in costs(path).items():
            for d, c in by.items():
                was = before.get(name, {}).get(d)
                if was != c:
                    changed += 1
                    print(f"{name} ({d}): {'new' if was is None else f'{was.size:,} characters, {was.ctes} CTEs, {was.reads}'} -> {c.size:,} characters, {c.ctes} CTEs, {c.reads}"
                          + (" OVER ITS BUDGET" if was is None or c.over(was) else ""))
    print(f"{changed} statements cost other than their files say")
    return 1 if changed else 0


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["diff", *rest] if len(rest) < 2:
            sys.exit(diff("".join(rest)))
        case ["write", "--all", *rest] if len(rest) < 2:
            write("".join(rest), True)
        case ["write", *rest] if len(rest) < 2:
            write("".join(rest), False)
        case _:
            sys.exit(__doc__)
