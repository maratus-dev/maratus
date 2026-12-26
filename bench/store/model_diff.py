"""A change of the store model and the requests it moves: `model_diff` on REES46 (docs/design/difference.md, "Stage 2").

    python bench/store/model_diff.py STORE_DIR [--only q13 q14 ...] [--sql-only] [--threads N] [--memory 16GB]

The change, as a pull request would make it: revenue counts only the purchases made in a session (four purchases of
the data have none), and the `electronics` modifier takes computers too. The requests are the 36 of run.py (the spec's
requests mapped to the model) and the model's saved ones; each is compiled on both models, those whose SQL changed
are run on both, and each measure that changed gets the difference between the two models. Prints the report a CI job
would show and the time.
"""
from __future__ import annotations

import argparse
import copy
import sys
import time
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from run import REQUESTS, request

from maratus import model_diff

MODEL = Path(__file__).with_name("model.yaml")


def changed() -> dict:
    after = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    after = copy.deepcopy(after)
    after["measures"]["revenue"]["where"] = "user_session IS NOT NULL"
    after["modifiers"]["electronics"] = {"filters": {"category": ["electronics", "computers"]}}
    return after


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("store", type=Path, help="the folder of store.duckdb")
    ap.add_argument("--only", nargs="+", help="request ids or their prefixes (q13 ...)")
    ap.add_argument("--sql-only", action="store_true", help="compare the statements, run nothing")
    ap.add_argument("--threads", type=int)
    ap.add_argument("--memory", default="16GB")
    a = ap.parse_args()
    requests = {rid: request(spec) for rid, spec in REQUESTS.items() if not a.only or any(rid.startswith(o) for o in a.only)}
    con = None
    if not a.sql_only:
        con = duckdb.connect(str(a.store / "store.duckdb"), read_only=True)
        tmp = a.store.parent / "tmp"
        tmp.mkdir(exist_ok=True)
        con.execute(f"SET memory_limit = '{a.memory}'; SET temp_directory = '{tmp.as_posix()}'; SET preserve_insertion_order = false")
        if a.threads:
            con.execute(f"SET threads = {a.threads}")
    t = time.perf_counter()
    found = model_diff(MODEL, changed(), con, requests)
    secs = time.perf_counter() - t
    print(found.text())
    print(f"{len(found.requests)} requests, {sum(r.status not in ('unchanged',) for r in found.requests)} with another statement: {secs:.1f} s")


if __name__ == "__main__":
    main()
