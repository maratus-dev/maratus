"""Mutation testing of the meaning: inject one plausible bug at a time where a number is made, run the tests that
exercise the place, and record whether they catch it (docs/design/mutations.md).

The mutations are written by hand in tests/mutations/, each with the reason it is a plausible bug and the test files
that exercise its place. For each one, on a copy of the repository (the working tree is never written):

  1. the mutation is applied (its text must occur once in its file);
  2. the SQL of every control of every model is compiled again (tests/sqldump.py, DuckDB's dialect unless the
     mutation names others: seconds) and compared with the unmutated copy's: no statement changed is "no effect", and
     the tests are not run (unless --always-test);
  3. the mutation's test files run on DuckDB only (DIFFTEST=quick, a fixed Hypothesis seed, stop at the first failure):
     a failure, an error or a timeout is "killed", all passing is "survived". The feature's own files run first and the
     broad ones (test_engine.py, test_differential.py) only when those leave the mutation alive, each as its own pytest
     run: with --runner (a command that queues runs) a run holds the machine a few minutes, not the whole list's time.

    python tests/mutate.py check                       # every mutation still applies (also a test: test_mutations.py)
    python tests/mutate.py list [--area A]
    python tests/mutate.py run OUT [--only ID,...] [--area A] [--always-test] [--dump-only] [--runner CMD] [--timeout S]
    python tests/mutate.py report OUT                  # the share killed per area, as markdown

OUT is a folder outside the repository: the copy (OUT/copy), the dumps, a log per mutation (OUT/logs) and the results
(OUT/results.jsonl, one line per mutation run; a later line of the same mutation replaces an earlier one in `report`).
--runner is put before the pytest command (a queue of runs, say).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from mutations import AREAS, CORE, MUTATIONS, Mutation

_SUMMARY = re.compile(r"^\d+ (passed|failed|skipped|errors?|deselected)\b.* in [\d.]+s")      # pytest's last line
DUCKDB_ONLY = "not database"             # a marker (conftest.pytest_itemcollected)
PACKAGE = Path("src/maratus")


@dataclass(frozen=True, slots=True)
class Outcome:
    id: str
    area: str
    status: str           # killed, survived, no effect, error
    changed: int          # control statements whose SQL (or notes) the mutation changes
    tests: str            # pytest's last line, or why the tests did not run
    first_failure: str
    seconds: float


def mutated(m: Mutation, root: Path = ROOT) -> tuple[Path, str, str]:
    """(the file, its text, its text with the mutation); AssertionError when the mutation's text is not there once."""
    path = root / PACKAGE / m.file
    text = path.read_text(encoding="utf-8")
    n = text.count(m.old)
    assert n == 1, f"{m.id}: the text to mutate occurs {n} times in {m.file}"
    return path, text, text.replace(m.old, m.new, 1)


def check(root: Path = ROOT) -> list[str]:
    """Problems with the list: an id twice, an unknown area or test file, a text not found once, a mutation that changes
    nothing or does not compile."""
    out = [f"{i}: the id is used twice" for i, n in Counter(m.id for m in MUTATIONS).items() if n > 1]
    for m in MUTATIONS:
        if m.area not in AREAS:
            out.append(f"{m.id}: unknown area {m.area}")
        out += [f"{m.id}: no test file {t}" for t in m.tests if not (root / "tests" / t).exists()]
        if not m.why or not m.tests:
            out.append(f"{m.id}: needs a reason and test files")
        try:
            path, before, after = mutated(m, root)
        except AssertionError as e:
            out.append(str(e))
            continue
        if before == after:
            out.append(f"{m.id}: the mutation changes nothing")
            continue
        try:
            compile(after, str(path), "exec")
        except SyntaxError as e:
            out.append(f"{m.id}: the mutated file does not compile: {e}")
    return out


def copy_repo(dest: Path) -> None:
    """The repository's files (tracked, and new ones not ignored) copied to `dest`, without bytecode."""
    names = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT, check=True,
                           capture_output=True).stdout.decode("utf-8").split("\0")
    if dest.exists():
        shutil.rmtree(dest)
    for name in filter(None, names):
        src = ROOT / name
        if src.is_file():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / name)


def _env(copy: Path) -> dict[str, str]:
    path = os.pathsep.join(x for x in (str(copy / "src"), os.environ.get("PYTHONPATH", "")) if x)  # the copy first; a pytest plugin of the caller stays
    env = dict(os.environ, PYTHONPATH=path, PYTHONDONTWRITEBYTECODE="1", DIFFTEST="quick")
    env.setdefault("MARATUS_TEST_PREFIX", "mut_")
    return env


def dump(copy: Path, out: Path, dialects: tuple[str, ...]) -> dict[str, tuple[str, list[str]]]:
    """The SQL and notes of every control in the copy, by key."""
    if out.exists():
        shutil.rmtree(out)
    subprocess.run([sys.executable, str(copy / "tests" / "sqldump.py"), "controls", str(out), *dialects], cwd=copy, env=_env(copy),
                   check=True, capture_output=True)
    rows = {}
    for line in (out / "controls.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        rows[r["key"]] = (r["sql"], r["notes"])
    return rows


def run_tests(copy: Path, m: Mutation, log: Path, runner: list[str], timeout: float) -> tuple[str, str, str]:
    """(status, pytest's last lines, the first test that failed) of the mutation's test files on DuckDB: its own files
    first, the broad ones when those pass."""
    own = [t for t in m.tests if t not in CORE]
    stages = [own, [t for t in m.tests if t in CORE]] if own else [list(m.tests)]
    said = []
    for i, files in enumerate(f for f in stages if f):
        status, last, failed = _pytest(copy, m, files, log.with_suffix(f".{i}.log"), runner, timeout)
        said.append(last)
        if status != "survived":
            break
    return status, "; ".join(said), failed


def _pytest(copy: Path, m: Mutation, files: list[str], log: Path, runner: list[str], timeout: float) -> tuple[str, str, str]:
    shutil.rmtree(copy / ".hypothesis", ignore_errors=True)     # no example saved by an earlier mutation is replayed
    cmd = [*runner, sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "12", "--maxfail=1", "--hypothesis-seed=0",
           *(f"tests/{t}" for t in files), "-m", DUCKDB_ONLY, *(["-k", m.k] if m.k else [])]
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w", encoding="utf-8") as f:
        try:
            code = subprocess.run(cmd, check=False, cwd=copy, env=_env(copy), stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            return "killed", f"timeout after {timeout:.0f} s", ""
    text = log.read_text(encoding="utf-8", errors="replace").splitlines()
    lines = [x.strip("= ") for x in reversed(text) if x.strip()]
    last = next((x for x in lines if _SUMMARY.search(x)), lines[0] if lines else "")     # the queue writes its own lines after pytest's
    failed = next((x for x in text if x.startswith(("FAILED ", "ERROR "))), "")
    if code == 0:
        return "survived", last, ""
    if code in (1, 2) and re.search(r"\b\d+ (failed|errors?)\b", last):     # 2: xdist stopped the run at --maxfail
        return "killed", last, failed
    return "error", f"pytest exit {code}: {last}", failed


def run(out: Path, todo: list[Mutation], runner: list[str], timeout: float, always_test: bool, dump_only: bool) -> None:
    problems = check()
    assert not problems, "\n".join(problems)
    copy = out / "copy"
    copy_repo(copy)
    dialects = sorted({d for m in todo for d in m.dialects})
    base = {d: dump(copy, out / f"dump_base_{d}", (d,)) for d in dialects}
    for m in todo:
        start = time.monotonic()
        path, before, after = mutated(m, copy)
        path.write_text(after, encoding="utf-8")
        try:
            changed = 0
            for d in m.dialects:
                now = dump(copy, out / "dump_mutant", (d,))
                changed += sum(1 for k, v in now.items() if base[d].get(k) != v) + len(base[d].keys() - now.keys())
            if dump_only or (not changed and not always_test):
                status, tests, failed = ("no effect" if not changed else "changed"), "tests not run", ""
            else:
                status, tests, failed = run_tests(copy, m, out / "logs" / f"{m.id}.log", runner, timeout)
        finally:
            path.write_text(before, encoding="utf-8")
        o = Outcome(m.id, m.area, status, changed, tests, failed, round(time.monotonic() - start, 1))
        with open(out / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(o)) + "\n")
        print(f"{m.id:<28} {status:<10} {changed:>4} statements  {tests}", flush=True)


def results(out: Path) -> dict[str, dict[str, object]]:
    """The last result of each mutation."""
    rows: dict[str, dict[str, object]] = {}
    for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        rows[r["id"]] = r
    return rows


def report(out: Path) -> str:
    """Per area: the mutations run, killed, survived, of those shown equivalent (Mutation.equivalent), not run (no control's
    SQL changed, without --always-test), and the score: killed / (killed + survived - equivalent), as Jia and Harman define
    it (a timeout counts as killed, as in PIT and Stryker)."""
    rows = results(out)
    same = {m.id for m in MUTATIONS if m.equivalent}
    lines = ["| area | mutations | killed | survived | equivalent | not run | score |", "|---|---|---|---|---|---|---|"]
    total: Counter[str] = Counter()
    for area in AREAS:
        c = Counter("equivalent" if r["status"] == "survived" and r["id"] in same else str(r["status"]) for r in rows.values() if r["area"] == area)
        if not c:
            continue
        total.update(c)
        lines.append(_row(area, c))
    lines.append(_row("all", total))
    return "\n".join(lines)


def _row(name: str, c: Counter[str]) -> str:
    k, s, e = c["killed"], c["survived"], c["equivalent"]
    share = f"{100 * k / (k + s):.0f}%" if k + s else "-"
    return f"| {name} | {sum(c.values())} | {k} | {s + e} | {e} | {c['no effect']} | {share} |"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    ls = sub.add_parser("list")
    ls.add_argument("--area")
    r = sub.add_parser("run")
    r.add_argument("out", type=Path)
    r.add_argument("--only", default="")
    r.add_argument("--area")
    r.add_argument("--always-test", action="store_true")
    r.add_argument("--dump-only", action="store_true")
    r.add_argument("--runner", default="", help="a command put before pytest's; paths with forward slashes")
    r.add_argument("--timeout", type=float, default=1800)
    rep = sub.add_parser("report")
    rep.add_argument("out", type=Path)
    a = ap.parse_args()
    match a.cmd:
        case "check":
            problems = check()
            print("\n".join(problems) or f"{len(MUTATIONS)} mutations, each applies")
            sys.exit(1 if problems else 0)
        case "list":
            for m in MUTATIONS:
                if not a.area or m.area == a.area:
                    print(f"{m.id:<28} {m.area:<11} {m.file}: {m.why}")
        case "run":
            only = set(filter(None, a.only.split(",")))
            todo = [m for m in MUTATIONS if (not only or m.id in only) and (not a.area or m.area == a.area)]
            if only - {m.id for m in todo}:
                sys.exit(f"unknown: {', '.join(sorted(only - {m.id for m in todo}))}")
            run(a.out, todo, shlex.split(a.runner), a.timeout, a.always_test, a.dump_only)
        case "report":
            print(report(a.out))


if __name__ == "__main__":
    main()
