"""The contracts of a model on a big DuckDB file, with DuckDB's memory and spill settings: the command `contracts`
with a connection made for a long run, and the time of each kind of contract.

    python bench/contracts.py bench/rees46/model.yaml DATA/rees46/rees46.duckdb --request '{"as_of": "2020-04-30"}' --out r.json
    python bench/contracts.py bench/store/model.yaml DATA/rees46/store/full/store.duckdb --request '{"as_of": "2020-04-30",
        "period": ["2020-04-01", "2020-04-30"]}' --previous r.json --budget 600

Prints the report (as the command does) and the seconds per kind; the JSON report goes to --out.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path

import duckdb

from maratus import Engine


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    ap.add_argument("database", type=Path)
    ap.add_argument("--request", type=json.loads)
    ap.add_argument("--previous")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--only", nargs="+")
    ap.add_argument("--measures", nargs="+")
    ap.add_argument("--sample", type=int)
    ap.add_argument("--budget", type=float)
    ap.add_argument("--memory", default="16GB")
    a = ap.parse_args()
    con = duckdb.connect(str(a.database), read_only=True)
    tmp = a.database.parent / "tmp"
    tmp.mkdir(exist_ok=True)
    con.execute(f"SET memory_limit = '{a.memory}'; SET temp_directory = '{tmp.as_posix()}'; SET preserve_insertion_order = false")
    engine = Engine.from_file(a.model, con=con)
    t = time.perf_counter()
    report = engine.contracts(request=a.request, previous=a.previous, only=a.only, measures=a.measures, sample=a.sample, budget=a.budget)
    seconds = time.perf_counter() - t
    print(report, flush=True)
    kinds: dict[str, list[float]] = defaultdict(list)
    for c in report.results:
        kinds[c.kind].append(c.seconds)
    for kind, times in kinds.items():
        print(f"{kind:<12} {len(times):>4} contracts  {sum(times):9.1f} s  (slowest {max(times):.1f} s)")
    print(f"all          {len(report.results):>4} contracts  {seconds:9.1f} s")
    if a.out:
        a.out.write_text(report.json() + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
