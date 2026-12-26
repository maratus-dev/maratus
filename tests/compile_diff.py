"""The SQL of two checkouts compared on a corpus of requests, for all seven dialects, with no database: the proof that a
change of how the compiler writes SQL (strings to trees, a faster `finish`) leaves every statement as it was.

    python tests/compile_diff.py                      # this checkout against `main`, 5,000 drawn requests and the controls
    python tests/compile_diff.py --ref HEAD --n 500   # against the last commit (a commit-ish, or the path of a checkout)
    python tests/compile_diff.py --n 300 --dialects duckdb      # while writing: 7 % of the time of the seven (22 Dec 2026)

`--dialects` is for a draft only: what a builder does under a dialect's flag shows on that dialect alone, so a change is
proven on all seven.

The corpus is made in this checkout: every control and saved request of every model in the repository (examples, bench,
packs: what `tests/sqldump.py controls` writes), every measure and dimension of the shop model by itself, and N requests drawn from the differential test's strategies with a
fixed seed (`--seed`), each over the model its test reads. Both sides compile the same corpus, the working side from
this checkout's `src`, the reference from the commit's `src` (extracted with `git archive` into a cache outside the
repository) or from a checkout given by path. What is compared, for each request and dialect:

- the six other dialects: the text, byte for byte (the same tree through the same passes and generator prints the same);
- DuckDB: the text as sqlglot prints it again (`parse_one(sql, read="duckdb").sql("duckdb")`), since a statement built
  as a tree prints its own spacing and parentheses;
- the statement `run` sends beside the answer's (its probe: filter values, orphans, rows left out), as the answer's;
- the notes, the columns and a refusal (its class and message), equal.

It lives in `tests/` because it reads the tests' strategies and models (test_differential.py), and it is not a test
itself. No database is touched. Both sides compile in child processes at a lowered priority (BELOW_NORMAL on Windows),
each side's corpus cut into pieces of a few requests that its processes take one after another (`--jobs`, default the
CPUs this process may use, split between the two sides), the reference read from the cache when it holds the commit and
the corpus. A queue that shares a machine's cores may set COMPILE_DIFF_GATE, a module whose `token()` waits for a core:
then each side starts all the processes, and each piece is compiled under a token, so the run grows into free cores. One process per side took 30-55 min for the
full corpus. Exit 1 on a difference.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import importlib
import io
import json
import os
import pickle
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
KEPT = "sql notes columns probe"       # what is kept of an answer: another set, another cache
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")
CHOSEN = "COMPILE_DIFF_DIALECTS"       # the dialects of --dialects, for the child processes
CACHE = Path(tempfile.gettempdir()) / "maratus_compile_diff"
PIECE = 8                                                      # requests compiled at a time, some seconds

FEATURES = "features table"         # a key of a corpus request, not of the engine's: compiled as a feature table, with these arguments
Corpus = tuple[dict[str, tuple[str, Any]], list[tuple[str, str, dict[str, Any]]]]   # models (key -> ("path", p) | ("raw", dict)); (origin, model key, request)


def chosen() -> tuple[str, ...]:
    """The dialects compared: all seven, or those of --dialects."""
    return tuple(os.environ[CHOSEN].split(",")) if os.environ.get(CHOSEN) else DIALECTS


def lower_priority() -> None:
    """This process (and the children it starts) at BELOW_NORMAL priority: it shares the machine with test runs."""
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.WinDLL("kernel32")
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)       # BELOW_NORMAL_PRIORITY_CLASS
    else:
        os.nice(10)


# ---- the corpus ------------------------------------------------------------------------------------------------------

def control_items() -> Corpus:
    """Every control and saved request of every model in the repository, as tests/sqldump.py lists them."""
    from maratus import ModelError, load
    models: dict[str, tuple[str, Any]] = {}
    items: list[tuple[str, str, dict[str, Any]]] = []
    for path in sorted([*ROOT.glob("examples/**/*.yaml"), *ROOT.glob("bench/**/*.yaml"), *ROOT.glob("src/maratus/packs/**/*.yaml")]):
        try:
            model = load(path)
        except (ModelError, OSError, TypeError, ValueError):
            continue
        key = str(path.relative_to(ROOT)).replace("\\", "/")
        models[key] = ("path", key)
        items += [(f"{key}:{name}", key, c.request) for name, c in [*model.controls.items(), *model.saved.items()]]
    return models, items


def shop_items() -> Corpus:
    """Every measure of the shop model by itself, by month, with an interval, and averaged over the entities with one; every
    dimension of it as a key and a filter. The drawn requests take measures from lists: a change to the SQL of a fact of
    changes and of a nested measure's interval passed as "0 differ" because no request of the corpus read either (22 Dec 2026)."""
    from maratus import load
    key = "examples/shop/model.yaml"
    model = load(ROOT / key)
    items: list[tuple[str, str, dict[str, Any]]] = []
    for m in model.measures:
        nested = {"agg": "avg", "of": m, "per": "entity"}
        items += [(f"measure:{m}:{name}", key, req) for name, req in (
            ("alone", {"measures": [m]}), ("month", {"measures": [m], "by": ["month"], "period": ["2026-01-01", "2026-03-31"]}),
            ("interval", {"measures": [m], "by": ["month"], "intervals": True}),
            ("nested", {"measures": ["x"], "define": {"x": nested}, "by": ["country"], "intervals": True}))]
    for d in model.dimensions:
        items += [(f"dimension:{d}:by", key, {"measures": ["revenue"], "by": [d], "totals": True}),
                  (f"dimension:{d}:filter", key, {"measures": ["revenue"], "by": ["month"], "filters": {d: {"empty": False}}})]
    for trim in ("no_top1", "no_whales", "core", "capped"):       # trims and caps under an interval: alone, compared, in the formula of a nested measure
        for m in ("revenue", "aov", "avg_aov", "median_aov"):
            items += [(f"trim:{m}@{trim}:{name}", key, {"measures": [f"{m}@{trim}{how}"], "by": ["month"], "intervals": True})
                      for name, how in (("alone", ""), ("compared", "@delta(-1, month)"))]
        inner = {"agg": "avg", "of": f"aov@{trim}", "per": "entity"}
        items += [(f"trim:of aov@{trim}:{name}", key, {"measures": [f"x{how}"], "define": {"x": inner}, "by": ["month"], "intervals": True})
                  for name, how in (("alone", ""), ("compared", "@delta(-1, month)"))]
    days = {"period": ["2026-03-28", "2026-03-30"], "as_of": "2026-04-30"}                    # by the clock, and thinned for a chart
    for k in ("hour", "minute", "hour_of_day"):
        items += [(f"clock:{k}:{name}", key, {"measures": ["revenue", "carts"], "by": [k], **days, **more})
                  for name, more in (("alone", {}), ("chart", {"chart": {"width": 20}}), ("zone", {"timezone": "America/New_York", "totals": True}))]
    items += [("chart:lines", key, {"measures": ["revenue", "aov"], "by": ["day", "country"], "chart": {"width": 10}, "sort": ["revenue", "desc"]})]
    dates, pairs = ["2026-02-28", "2026-03-31"], [(1, "2026-03-01"), (2, "2026-03-15"), (3, "2026-03-15")]
    for m in [*model.measures, "revenue@de", "revenue@no_whales", "orders@D7", "revenue@last(30, day)"]:       # feature tables: of dates and of a spine
        items += [(f"features:{m}:{name}", key, {"measures": [m, "orders"], FEATURES: how}) for name, how in (("dates", {"dates": dates}), ("spine", {"spine": pairs}))]
    draws = {"bootstrap": 20}
    for m in ("campaigns_used", "campaigns_used@no_top1", "campaigns_used@capped", "campaigns_used@last(2, month)", "median_order", "p90_order@delta(-1, month)",
              "median_order@no_top1", "aov", "avg_aov"):              # by the bootstrap, and what only it can say; a distinct count by both
        items += [(f"bootstrap:{m}", key, {"measures": [m], "by": ["month"], "intervals": draws}), (f"interval:{m}", key, {"measures": [m], "by": ["month"], "intervals": True})]
    items.append(("interval:a cap of nothing in the formula", key, {"measures": ["x@orders_capped"], "define": {"x": {"agg": "avg", "of": "arpu", "per": "entity"}},
                                                                       "by": ["month"], "intervals": True}))
    items.append(("bootstrap:formula", key, {"measures": ["x"], "formulas": {"x": "revenue / campaigns_used"}, "by": ["channel"], "intervals": draws}))
    items.append(("filling:days over the limit", key,      # no key of a date with too many periods is filled, its parts too (22 Dec 2026)
                  {"measures": ["revenue"], "by": ["day", "day_of_week"], "period": ["1990-01-01", "2026-12-31"]}))
    return {key: ("path", key)}, items


def drawn_items(n: int, seed: int) -> Corpus:
    """n requests drawn from the differential test's strategies (an equal share each), with a fixed seed."""
    sys.path.insert(0, str(ROOT / "tests"))
    import test_calculations_differential as tcd
    import test_define_differential as tdd
    import test_differential as td
    from test_empty_time import ORDERED
    strategies = [("requests", td.requests, "diff"), ("windows", td.window_requests, "diff"), ("triangles", td.triangle_requests, "diff"),
                  ("nested", td.nested_requests, "diff"), ("sampled", td.sampled_requests, "diff"), ("approximate", td.approximate_requests, "diff"),
                  ("define", tdd.define_requests, "diff"), ("min_group", td.min_group_requests, "min_group"), ("marked", td.marked_requests, "marked"), ("calculations", tcd.calculated, "diff")]
    models: dict[str, tuple[str, Any]] = {"diff": ("raw", td.RAW), "min_group": ("raw", {**td.RAW, "min_group": "buyers >= 20"}),
                                          "marked": ("raw", td.MARKED_RAW)}
    items: list[tuple[str, str, dict[str, Any]]] = []
    for i, (name, strategy, model) in enumerate(strategies):
        share = n // len(strategies) + (i < n % len(strategies))
        if not share:
            continue
        got = _draw(strategy(), share, seed * 1000 + i)
        seen: set[str] = set()
        for req in got:
            k = json.dumps(req, sort_keys=True, default=str)
            if k not in seen:
                seen.add(k)
                items.append((f"{name}#{len(seen)}", model, req))
    # the hours of a row whose `time` is another column than its date: a rare draw (a change to them passed as "0 differ", 22 Dec 2026)
    items += [(f"time:{name}", "diff", {"measures": [f"sold_n{how}" if how[:1] in ("", "@") else how], **more}) for name, how, more in (
        ("hour", "", {"by": ["hour"]}), ("axis", "", {"by": ["account_hour"]}), ("filter", "", {"filters": {"account_hour": {"gt": -1}}}),
        ("life", "@life(-6, 23, hour)", {}), ("each", "@each(sold_n)@life(0, 23, hour)", {}),
        ("late", "@life(0, 399, hour)", {"by": ["cohort_month"], "period": ["2026-02-01", "2026-02-28"]}), ("step", "@life(0, 399, hour)", {"by": ["cohort_month", "life_day"]}),
        ("moved", "@life(0, 399, hour)@shift(-1, month)", {"by": ["month"]}), ("funnel", "till.again", {"by": ["month"], "period": ["2026-02-01", "2026-02-28"]}),
        ("around", "carts@each(sold_n)@life(0, 23, hour)", {"period": ["2026-02-01", "2026-02-28"]}))]
    models["order"] = ("raw", ORDERED)            # ... and the order of the rows of a day by it
    items += [(f"order:{name}", "order", req) for name, req in (("neighbours", {"measures": ["before", "after"]}), ("next", {"measures": ["held"]}),
                                                                 ("taken", {"measures": ["owners"], "by": ["first_plan", "last_plan"]}))]
    return models, items


def _draw(strategy: Any, n: int, seed: int) -> list[dict[str, Any]]:
    """n requests of a strategy, drawn by Hypothesis outside a test with a fixed seed."""
    from hypothesis import HealthCheck, Phase, given, settings
    from hypothesis import seed as with_seed
    got: list[dict[str, Any]] = []

    @with_seed(seed)
    @settings(max_examples=n, database=None, deadline=None, phases=[Phase.generate], suppress_health_check=list(HealthCheck))
    @given(req=strategy)
    def draw(req: dict[str, Any]) -> None:
        got.append(copy.deepcopy(req))
    draw()
    return got


def corpus(n: int, seed: int, controls: bool) -> Corpus:
    parts = [*([control_items(), shop_items()] if controls else []), drawn_items(n, seed)]
    return {k: v for models, _ in parts for k, v in models.items()}, [x for _, items in parts for x in items]


# ---- compiling a corpus ----------------------------------------------------------------------------------------------

def pieces_left(claims: Path, n: int) -> Iterator[int]:
    """The pieces of n this process compiles: each one it is the first to claim (a file only one process can create)."""
    for i in range(n):
        try:
            (claims / str(i)).touch(exist_ok=False)
        except FileExistsError:
            continue
        yield i


def token() -> contextlib.AbstractContextManager[Any]:
    """The leave to use a core, from the queue that shares them out (COMPILE_DIFF_GATE); at once without a queue."""
    name = os.environ.get("COMPILE_DIFF_GATE")
    return importlib.import_module(name).token() if name else contextlib.nullcontext()


def compile_corpus(src: Path, c: Corpus, claims: Path) -> dict[str, dict[str, Any]]:
    """The requests of the pieces this process claims, in every dialect, compiled by the package in `src` (imported here:
    this process must not have imported another copy). Key: origin|dialect; value: sql, notes, columns or error."""
    models, items = c
    built: dict[str, Any] = {}
    out: dict[str, dict[str, Any]] = {}
    n = -(-len(items) // PIECE)
    for piece in pieces_left(claims, n):
        with token():
            if not built:
                sys.path.insert(0, str(src))
                import maratus
                from maratus import ModelError, QueryError, build, compiler, load
                from maratus.features import compile_features
                here = Path(maratus.__file__).resolve()
                assert here.is_relative_to(src.resolve()), f"maratus imported from {here}, not from {src}"
            for origin, mk, req in items[piece::n]:
                if mk not in built:
                    kind, v = models[mk]
                    built[mk] = load(ROOT / v) if kind == "path" else build(copy.deepcopy(v))
                for d in chosen():
                    try:
                        asked = copy.deepcopy(req)
                        how = asked.pop(FEATURES, None)
                        r = compiler.compile_query(built[mk], asked, dialect=d) if how is None else compile_features(built[mk], asked, dialect=d, **how)
                        out[f"{origin}|{d}"] = {"sql": r.sql, "notes": [str(x) for x in r.notes], "columns": list(r.columns),
                                                "probe": p.sql if (p := getattr(r, "probe", None)) is not None else None}
                    except (QueryError, ModelError) as e:
                        out[f"{origin}|{d}"] = {"error": f"{type(e).__name__}: {e}"}
                    except Exception as e:  # noqa: BLE001  (a crash is an answer too: the same crash on both sides is no difference)
                        out[f"{origin}|{d}"] = {"error": f"CRASH {type(e).__name__}: {e}"}
    return out


# ---- the comparison --------------------------------------------------------------------------------------------------

def _duckdb_text(sql: str) -> str:
    import sqlglot
    try:                    # a deep statement (a retail calendar's period) needs the limit main raises, as the engine's finish does
        return sqlglot.parse_one(sql, read="duckdb").sql("duckdb")
    except (sqlglot.errors.ParseError, RecursionError):
        return sql


def differences(ref: dict[str, dict[str, Any]], work: dict[str, dict[str, Any]]) -> Iterator[tuple[str, str]]:
    """(key, what differs) for each request and dialect whose answer is not the same on both sides."""
    for k in sorted(ref.keys() | work.keys()):
        a, b = ref.get(k), work.get(k)
        if a is None or b is None:
            yield k, "only on one side"
            continue
        if ("error" in a) != ("error" in b) or a.get("error") != b.get("error"):
            yield k, f"refusal: {a.get('error')!r} -> {b.get('error')!r}"
            continue
        if "error" in a:
            continue
        if a["notes"] != b["notes"]:
            yield k, f"notes: {a['notes']} -> {b['notes']}"
        if a["columns"] != b["columns"]:
            yield k, f"columns: {a['columns']} -> {b['columns']}"
        if a["sql"] != b["sql"] and not (k.endswith("|duckdb") and _duckdb_text(a["sql"]) == _duckdb_text(b["sql"])):
            yield k, "sql"
        if (p := a.get("probe")) != (w := b.get("probe")) and not (k.endswith("|duckdb") and p and w and _duckdb_text(p) == _duckdb_text(w)):
            yield k, "probe"


def show(ref: dict[str, dict[str, Any]], work: dict[str, dict[str, Any]], diffs: Iterable[tuple[str, str]], limit: int) -> None:
    import difflib
    for i, (k, what) in enumerate(diffs):
        if i >= limit:
            break
        print(f"\n== {k}: {what}")
        if what in ("sql", "probe"):
            a, b = ref[k][what] or "", work[k][what] or ""
            if k.endswith("|duckdb"):
                a, b = _duckdb_text(a), _duckdb_text(b)
            print(" ".join(difflib.unified_diff(a.split(" "), b.split(" "), lineterm="", n=6)))


# ---- the reference side ----------------------------------------------------------------------------------------------

def reference_src(ref: str) -> tuple[Path, str]:
    """The src folder of the reference and a key for its cache: a checkout's path, or a commit's `src` extracted once."""
    p = Path(ref)
    if (p / "src" / "maratus").is_dir():
        return p / "src", ""
    sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", f"{ref}^{{commit}}"], capture_output=True, text=True, check=True).stdout.strip()
    dest = CACHE / sha
    if not (dest / "src" / "maratus").is_dir():
        tar = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", sha, "src"], capture_output=True, check=True).stdout
        tmp = CACHE / f"{sha}.part{os.getpid()}"
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            t.extractall(tmp, filter="data")
        tmp.rename(dest)
    return dest / "src", sha


class Side:
    """One side's compile by k child processes started at once; `result` waits and joins."""

    def __init__(self, name: str, src: Path, corpus_file: Path, k: int) -> None:
        self.name, self.t = name, time.perf_counter()
        self.outs = [CACHE / f"{name}-{os.getpid()}-{i}.pickle" for i in range(k)]
        self.claims = Path(tempfile.mkdtemp(prefix="claims-", dir=CACHE))
        self.procs = [subprocess.Popen([sys.executable, __file__, "_compile", str(src), str(corpus_file), str(out), str(self.claims)],
                                       cwd=str(ROOT)) for out in self.outs]

    def result(self) -> dict[str, dict[str, Any]]:
        codes = [p.wait() for p in self.procs]
        shutil.rmtree(self.claims, ignore_errors=True)
        if any(codes):
            raise SystemExit(f"{self.name}: a process failed (exit codes {codes})")
        data: dict[str, dict[str, Any]] = {}
        for out in self.outs:
            data.update(pickle.loads(out.read_bytes()))
            out.unlink()
        print(f"{self.name}: compiled in {time.perf_counter() - self.t:.0f} s ({len(self.outs)} processes)", file=sys.stderr)
        return data


def follow(sides: list[Side], pieces: int) -> None:
    """Say how far the sides are until their processes end: to the queue when it asks (COMPILE_DIFF_GATE), else on stderr."""
    name, said, t = os.environ.get("COMPILE_DIFF_GATE"), 0, time.perf_counter()
    tell = getattr(importlib.import_module(name), "progress", None) if name else None
    while any(p.poll() is None for s in sides for p in s.procs):
        time.sleep(0.5)
        done, of = sum(len(list(s.claims.iterdir())) for s in sides), pieces * len(sides)
        if tell:
            tell(done, of)
        elif done * 5 // of > said:
            said = done * 5 // of
            print(f"  {done} of {of} pieces, {time.perf_counter() - t:.0f} s", file=sys.stderr, flush=True)


def reference_side(src: Path, key: str, corpus_file: Path, c_hash: str, k: int) -> tuple[Path | None, Side | dict[str, dict[str, Any]]]:
    """(where the answers are cached, the answers read from the cache or the side started to compile them)."""
    cached = CACHE / f"{key}-{c_hash}.pickle" if key else None
    if cached and cached.exists():
        print(f"reference: from the cache {cached}", file=sys.stderr)
        return cached, pickle.loads(cached.read_bytes())
    return cached, Side("reference", src, corpus_file, k)


def main(argv: list[str]) -> int:
    if argv[:1] == ["_compile"]:                     # the child: python compile_diff.py _compile SRC CORPUS OUT CLAIMS
        src, corpus_file, out, claims = map(Path, argv[1:5])
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))
        c = pickle.loads(corpus_file.read_bytes())
        Path(out).write_bytes(pickle.dumps(compile_corpus(src, c, claims)))
        return 0
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ref", default="main", help="a commit-ish of this repository, or the path of a checkout (default: main)")
    ap.add_argument("--work", default=str(ROOT), help="the checkout to test (default: this one)")
    ap.add_argument("--n", type=int, default=5000, help="requests drawn from the differential test's strategies (default 5000)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--no-controls", action="store_true", help="leave out the models' controls and saved requests")
    ap.add_argument("--show", type=int, default=5, help="differences printed in full (default 5)")
    ap.add_argument("--again", action="store_true", help="compare the working side's answers kept by the last run of the same corpus")
    ap.add_argument("--jobs", type=int, default=0, help="child processes in all (default: the CPUs this process may use)")
    ap.add_argument("--dialects", default="", help="only these, by commas (a draft; default: all seven)")
    args = ap.parse_args(argv)
    if unknown := set(filter(None, args.dialects.split(","))) - set(DIALECTS):
        ap.error(f"--dialects: unknown {', '.join(sorted(unknown))}, there are {', '.join(DIALECTS)}")
    os.environ[CHOSEN] = args.dialects
    lower_priority()
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))
    t0 = time.perf_counter()
    CACHE.mkdir(parents=True, exist_ok=True)
    src, key = reference_src(args.ref)
    work = Path(args.work) / "src"
    # the corpus is drawn by the working side's package; the reference compiles it in a child process
    sys.path.insert(0, str(work))
    c = corpus(args.n, args.seed, not args.no_controls)
    blob = pickle.dumps(c)
    c_hash = hashlib.sha256(blob + f"{date.today()} {KEPT}{args.dialects and ' ' + args.dialects}".encode()).hexdigest()[:16]     # `as_of` is today by default: answers live a day
    corpus_file = CACHE / f"corpus-{c_hash}.pickle"
    corpus_file.write_bytes(blob)
    print(f"corpus: {len(c[1])} requests x {len(chosen())} dialects ({time.perf_counter() - t0:.0f} s)", file=sys.stderr)
    jobs = max(1, args.jobs or int(os.environ.get("COMPILE_DIFF_JOBS", "0")) or (getattr(os, "process_cpu_count", os.cpu_count)() or 2))
    kept = CACHE / f"work-{c_hash}.pickle"          # the working side's answers, kept for --again (the comparison only)
    again = args.again and kept.exists()
    cached = (key and (CACHE / f"{key}-{c_hash}.pickle").exists())
    split = not again and not cached and not os.environ.get("COMPILE_DIFF_GATE")     # the gate shares the cores between the sides
    cached_at, ref_side = reference_side(src, key, corpus_file, c_hash, max(1, jobs // 2) if split else jobs)
    work_side = None if again else Side("working side", work, corpus_file, max(1, jobs - jobs // 2) if split else jobs)
    follow([s for s in (ref_side, work_side) if isinstance(s, Side)], -(-len(c[1]) // PIECE))
    ref = ref_side.result() if isinstance(ref_side, Side) else ref_side
    if isinstance(ref_side, Side) and cached_at:
        cached_at.write_bytes(pickle.dumps(ref))
    if work_side is None:
        mine = pickle.loads(kept.read_bytes())
    else:
        mine = work_side.result()
        kept.write_bytes(pickle.dumps(mine))
    diffs = list(differences(ref, mine))
    show(ref, mine, diffs, args.show)
    refused = sum("error" in v for v in mine.values())
    crashed = sorted(k for k, v in mine.items() if v.get("error", "").startswith("CRASH"))     # the same on both sides is no difference, but a defect
    if crashed:
        print(f"\n{len(crashed)} CRASHES of the working side, the first: {crashed[0]}: {mine[crashed[0]]['error'][:200]}")
    print(f"\n{len(mine)} statements ({refused} refusals), {len(diffs)} differ; {time.perf_counter() - t0:.0f} s in all")
    return 1 if diffs or crashed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
