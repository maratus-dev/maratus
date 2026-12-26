"""What the tests' data cannot tell: spoil the SQL the engine writes, one node at a time, and see whether the answer on the data of the drawn tests changes
(docs/design/spoiled-sql.md).

mutate.py breaks the engine's code and asks the tests; this breaks one node of one statement and asks the DATA. The drawn tests compare the engine with a
reference: where `<` and `<=` give one answer on every request, both sides may hold the wrong one and every test is green. A place no request ever catches is
either a place where nothing can change (EXPLAINED says why) or a hole of the data: a row on that edge is missing.

    python tests/spoil.py run OUT PIECE PIECES [--seconds 50] [--seed 0] [--places TEXT]      # one numbered piece, about a minute
    python tests/spoil.py report OUT [--all]                            # counts, and the places never caught that are not explained
    python tests/spoil.py show OUT TEXT                                 # the statements spoiled at the places whose name holds TEXT, with a request each

A place is where the engine's code writes the node (module, function, line: the nearest frame above the helpers that build trees) and what was done to it, so
one place is one place whatever the names and values of a request make of its text. A piece reads what the pieces before it left in OUT and tries only
the places nobody has caught yet, each at most TRIES times; OUT belongs to one version of the code and the data. A spoiled statement that fails is caught.
What a model writes in SQL is not spoiled (both sides run it), what the engine writes as text (tables of groups, of changes, sessions) is parsed and is.
"""
from __future__ import annotations

import argparse
import json
import linecache
import random
import re
import sys
import threading
import time
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import sqlglot
from sqlglot import exp

PACKAGE = str(ROOT / "src" / "maratus")
HELPERS = re.compile(r"^(sqltree|dialect\w*|written_once|tree)\.py$")        # what builds a node for its caller: the place is the caller's
TRIES = 40           # of a place nobody has caught, over all the pieces
EACH = 14            # places tried on one request
SECONDS = 8.0        # of one spoiled statement: a slower one says nothing
Edit = Callable[[exp.Expr], None]


# ---- where a node was written ----------------------------------------------------------------------------------------

FRAMES: list[str] = []
_NUMBER: dict[tuple[Any, int], int] = {}


def _place() -> int:
    """The number (in FRAMES) of the line of the engine that makes a node now."""
    f = sys._getframe(2)
    while f is not None:
        code = f.f_code
        if code.co_filename.startswith(PACKAGE) and not HELPERS.match(code.co_filename.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]):
            key = (code, f.f_lineno)
            if key not in _NUMBER:
                _NUMBER[key] = len(FRAMES)
                name = code.co_filename[len(PACKAGE) + 1:].replace("\\", "/")
                line = linecache.getline(code.co_filename, f.f_lineno).strip()          # not its number: the place stays itself when lines move
                FRAMES.append(f"{name} {code.co_qualname.replace('.<locals>', '')} «{line}»")
            return _NUMBER[key]
        f = f.f_back
    return -1


def remember_places() -> None:
    """From now on every node knows the line that made it; a copy keeps its original's (sqlglot copies `_meta`)."""
    made = exp.Expr.__init__

    def init(self: Any, **args: Any) -> None:
        made(self, **args)
        self._meta = {"at": _place()}
    exp.Expr.__init__ = init  # type: ignore[method-assign]


# ---- what is done to a node ------------------------------------------------------------------------------------------

FLIP: dict[type, type] = {exp.LT: exp.LTE, exp.LTE: exp.LT, exp.GT: exp.GTE, exp.GTE: exp.GT}
SIGN = {exp.LT: "< to <=", exp.LTE: "<= to <", exp.GT: "> to >=", exp.GTE: ">= to >"}


class Site(NamedTuple):
    index: int          # of the node in the statement's walk
    at: int             # the place that wrote it
    done: str           # what is done to it
    edit: Edit
    of: str = ""        # what stood there, its names and values left out: only where the engine writes text, one line of code for a whole table


def _terms(x: exp.Expr, join: type) -> int:
    return _terms(x.this, join) + _terms(x.expression, join) if isinstance(x, join) else 1


def _put(make: Callable[[exp.Expr], exp.Expr]) -> Edit:
    return lambda n: void(n.replace(make(n)))


def void(_: Any) -> None:
    return None


def _moved(bound: str) -> Edit:
    """A frame of rows or days whose `start` or `end` is one further into the past; one that is the current row is the row before."""
    def edit(spec: exp.Expr) -> None:
        x = spec.args.get(bound)
        if x == "CURRENT ROW":
            by = exp.Interval(this=exp.Literal.string("1"), unit=exp.var("DAY")) if spec.args.get("kind") == "RANGE" else exp.Literal.number(1)
            spec.set(bound, by)
            spec.set(f"{bound}_side", "PRECEDING")
        elif isinstance(x, exp.Expr):
            number = next(n for n in x.walk() if isinstance(n, exp.Literal))
            back = spec.args.get(f"{bound}_side") == "PRECEDING"
            number.set("this", str(int(number.this) + (1 if back else -1)))
    return edit


def _can_move(spec: exp.Expr, bound: str) -> bool:
    x = spec.args.get(bound)
    return x == "CURRENT ROW" or (isinstance(x, exp.Expr) and any(isinstance(n, exp.Literal) and str(n.this).isdigit() for n in x.walk()))


def _drop(n: exp.Expr) -> None:
    """A term of a chain of AND or OR left out: the chain is what is left of it."""
    p = n.parent
    assert p is not None
    p.replace(p.expression if p.this is n else p.this)


def clamps(n: exp.Expr) -> bool:
    """`CASE WHEN a < b THEN b ELSE a END` (maybe `a IS NULL OR ...`): the greater of two values, which `<=` gives as well."""
    up = n.parent
    while isinstance(up, (exp.Paren, exp.Or)):
        up = up.parent
    case = up.parent if isinstance(up, exp.If) else None
    if not isinstance(case, exp.Case) or len(case.args["ifs"]) != 1 or case.args.get("default") is None or case.this is not None:
        return False
    return {_bare(n.this), _bare(n.expression)} == {_bare(up.args["true"]), _bare(case.args["default"])}


def _bare(x: exp.Expr) -> exp.Expr:
    while isinstance(x, exp.Paren):
        x = x.this
    return x


def sites(tree: exp.Expr) -> Iterator[Site]:
    nodes = list(tree.walk())
    for s in _sites(tree):
        n = nodes[s.index]
        yield s._replace(of=f" in {_shape(n)}") if n._meta and n._meta.get("text") else s


def _shape(n: exp.Expr) -> str:
    text = re.sub(r"'[^']*'|\b\d[\d.]*\b", "_", n.sql("duckdb"))
    return re.sub(r"\b__(m|s|mg|lc|at|on)_\w+", r"__\1", text)[:90]


def _sites(tree: exp.Expr) -> Iterator[Site]:
    for i, n in enumerate(tree.walk()):
        at = n._meta.get("at", -1) if n._meta else -1
        if type(n) in FLIP and not clamps(n):
            yield Site(i, at, SIGN[type(n)], _put(lambda n: FLIP[type(n)](this=n.this.copy(), expression=n.expression.copy())))
        elif isinstance(n, exp.Between):
            yield Site(i, at, "BETWEEN without its first value", _put(lambda n: exp.paren(exp.and_(exp.GT(this=n.this.copy(), expression=n.args["low"].copy()),
                                                                                                    exp.LTE(this=n.this.copy(), expression=n.args["high"].copy())))))
            yield Site(i, at, "BETWEEN without its last value", _put(lambda n: exp.paren(exp.and_(exp.GTE(this=n.this.copy(), expression=n.args["low"].copy()),
                                                                                                   exp.LT(this=n.this.copy(), expression=n.args["high"].copy())))))
        elif isinstance(n, exp.Count) and isinstance(n.this, exp.Distinct) and len(n.this.expressions) == 1:
            yield Site(i, at, "count(DISTINCT) to count", _put(lambda n: exp.Count(this=n.this.expressions[0].copy())))
        elif isinstance(n, exp.Join) and n.side in ("LEFT", "FULL"):
            to = "INNER" if n.side == "LEFT" else "LEFT"
            yield Site(i, at, f"{n.side} JOIN to {to}", lambda n: (n.set("side", None if n.side == "LEFT" else "LEFT"), n.set("kind", None), None)[-1])
        elif isinstance(n, exp.NullSafeEQ):
            yield Site(i, at, "IS NOT DISTINCT FROM to =", _put(lambda n: exp.EQ(this=n.this.copy(), expression=n.expression.copy())))
        elif isinstance(n, exp.Coalesce):
            yield Site(i, at, "COALESCE dropped", _put(lambda n: exp.paren(n.this.copy())))
        elif isinstance(n, exp.Union) and not n.args.get("distinct"):
            yield Site(i, at, "UNION ALL to UNION", lambda n: n.set("distinct", True))
        elif isinstance(n, exp.WindowSpec):
            for bound in ("start", "end"):
                if _can_move(n, bound):
                    yield Site(i, at, f"frame's {bound} moved by one", _moved(bound))
        elif isinstance(n, (exp.Where, exp.Filter)) and not isinstance(n.this if isinstance(n, exp.Where) else n.expression.this, exp.And):
            if isinstance(n, exp.Where) and not isinstance(n.parent, exp.Filter):
                yield Site(i, n.this._meta.get("at", at) if n.this._meta else at, "the one condition dropped", lambda n: n.set("this", exp.true()))
            elif isinstance(n, exp.Filter):
                yield Site(i, n.expression.this._meta.get("at", at) if n.expression.this._meta else at, "FILTER dropped", _put(lambda n: n.this.copy()))
        if isinstance(n.parent, (exp.And, exp.Or)) and not isinstance(n, type(n.parent)):
            inside = n.this if isinstance(n, exp.Paren) and n.this._meta else n
            yield Site(i, inside._meta.get("at", at) if inside._meta else at, f"a term of {'AND' if isinstance(n.parent, exp.And) else 'OR'} dropped", _drop)


def engine_text(tree: exp.Expr) -> exp.Expr:
    """The statement with the engine's own texts (a table of groups, of changes, of sessions: they name `__` columns) as trees."""
    from maratus.sqltree import Relation, Text
    for leaf in list(tree.find_all(Text)):
        if "__" not in leaf.this or leaf.parent is None:
            continue
        try:
            if isinstance(leaf, Relation):
                new = sqlglot.parse_one(f"SELECT 1 FROM {leaf.this}", read="duckdb").args["from_"].this
            else:
                new = sqlglot.parse_one(leaf.this, read="duckdb")
        except sqlglot.errors.ParseError:
            continue
        for n in new.walk():
            n._meta = dict(leaf._meta or {"at": -1}) | {"text": True}
        leaf.replace(new)
    return tree


# ---- the requests ----------------------------------------------------------------------------------------------------

def drawn(data: str, seed: int, piece: int, pieces: int, n: int) -> list[tuple[str, str, dict[str, Any]]]:
    """(strategy, model, request): this piece's share of the requests written in the drawn tests and n drawn ones of each strategy."""
    import test_chart_differential as chart
    import test_define_differential as tdd
    import test_differential as td
    import test_hours_differential as hours
    from compile_diff import _draw
    of = [("requests", td.requests, "diff", td.test_engine_agrees_with_reference), ("windows", td.window_requests, "diff", td.test_windows_agree_with_reference),
          ("life", td.triangle_requests, "diff", td.test_life_steps_agree_with_reference), ("nested", td.nested_requests, "diff", td.test_nested_and_dimensions_from_measures_agree_with_reference),
          ("sampled", td.sampled_requests, "diff", td.test_samples_agree_with_reference), ("min_group", td.min_group_requests, "min_group", td.test_min_group_agrees_with_reference),
          ("others", td.others_requests, "diff", td.test_others_agree_with_reference), ("shown", td.shown_requests, "diff", td.test_totals_of_the_rows_shown_agree_with_reference),
          ("marked", td.marked_requests, "marked", td.test_facts_with_a_watermark_agree_with_reference), ("gaps", td.gap_requests, "gaps", td.test_facts_with_gaps_agree_with_reference),
          ("features", td.feature_requests, "features", td.test_point_in_time_agrees_with_reference), ("define", tdd.define_requests, "diff", tdd.test_defined_against_reference),
          ("hours", hours.clock_requests, "diff", hours.test_keys_of_the_clock_against_reference), ("chart", chart.chart_requests, "diff", chart.test_points_against_reference)]
    out = [(name, model, req) for name, _, model, test in of for req in test.cases]
    random.Random(seed).shuffle(out)
    out = out[piece::pieces]
    if data != "dirty":
        import test_edge_shop_differential as edges
        from edge_cases import CASES
        out += [("edges", model, req) for _, model, req in [*([c for c in CASES if c[0] == data][piece::pieces]), *_draw(edges.on_edges(), n * len(of), zlib.crc32(f"{data} {seed} {piece}".encode()))]]
        random.Random(piece).shuffle(out)
        return out
    for i, (name, strategy, model, _) in enumerate(of):
        out += [(name, model, req) for req in _draw(strategy(), n, (seed * 1000 + piece) * 100 + i)]
    random.Random(piece).shuffle(out)
    return out


def shop(which: str) -> Any:
    """The data of the drawn tests: the dirty shop, or the small one whose rows lie on the edges."""
    import duckdb
    from conftest import DATA
    from edge_shop import SHOPS, edge_shop
    from test_differential import DIRT
    con = duckdb.connect(config={"threads": 1, "memory_limit": "2GB"})
    con.execute(DATA)
    con.execute(DIRT if which == "dirty" else edge_shop(*SHOPS[which]))
    return con


# ---- running ---------------------------------------------------------------------------------------------------------

def rows(con: Any, sql: str) -> list[tuple[Any, ...]] | str:
    late = threading.Event()
    timer = threading.Timer(SECONDS, lambda: (late.set(), con.interrupt()))
    timer.start()
    try:
        return con.execute(sql).fetchall()
    except Exception as e:  # noqa: BLE001  (whatever the database says of a spoiled statement)
        return "slow" if late.is_set() else f"error {type(e).__name__}"
    finally:
        timer.cancel()


def _near(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None or isinstance(a, str) or isinstance(b, str):
        return a == b
    try:
        x, y = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    return x == y or abs(x - y) <= 1e-9 * max(1.0, abs(x), abs(y))


def same(a: list[tuple[Any, ...]], b: list[tuple[Any, ...]]) -> bool:
    """One answer: the rows in any order (their numbers within the last bits)."""
    if len(a) != len(b):
        return False
    if all(all(map(_near, x, y)) for x, y in zip(a, b)):
        return True

    def key(r: tuple[Any, ...]) -> str:
        return repr([v if v is None or isinstance(v, (str, bool)) else f"{float(v):.6g}" if isinstance(v, (int, float)) else str(v) for v in r])
    return all(all(map(_near, x, y)) for x, y in zip(sorted(a, key=key), sorted(b, key=key)))


class Compiled:
    """The engines of the drawn tests' models, whose statements are kept as the trees they were written from, each node with its place."""

    def __init__(self) -> None:
        from maratus import Engine, sqltree
        from maratus.dialect import DuckDB
        remember_places()
        import test_differential as td
        from test_edge_shop_differential import FEW_MODEL
        self.trees: dict[str, exp.Expr] = {}
        finish = DuckDB.finish

        def kept(d: Any, sql: Any) -> str:
            tree = sql.copy() if self.on and isinstance(sql, exp.Expr) else None
            text = finish(d, sql)
            if tree is not None:
                self.trees[text] = tree
            return text
        self.on = False
        DuckDB.finish = kept  # type: ignore[method-assign]
        sqltree.print_ctes = void          # type: ignore[assignment]     (the CTEs an answer and its probe share stay trees)
        self.engines = {k: Engine(m, dialect="duckdb") for k, m in (("diff", td.DIFF_MODEL), ("plain", td.DIFF_MODEL), ("few", FEW_MODEL), ("min_group", td.MIN_GROUP_MODEL),
                                                                     ("marked", td.MARKED_MODEL), ("gaps", td.GAPS_MODEL))}

    def tree(self, model: str, req: dict[str, Any]) -> exp.Expr | None:
        """The statement of a request; None when it is refused."""
        from maratus import ModelError, QueryError
        self.trees.clear()
        self.on = True
        try:
            if model == "features":
                sql = self.engines["diff"].compile_features({k: v for k, v in req.items() if k != "as_of"}, [req["as_of"]]).sql
            else:
                sql = self.engines[model].compile(req).sql
        except (QueryError, ModelError):
            return None
        finally:
            self.on = False
        return engine_text(self.trees[sql]) if sql in self.trees else None


def name_of(s: Site) -> str:
    where = "a table the engine writes as text" if s.of else FRAMES[s.at] if s.at >= 0 else "?"         # which reader of the table wrote it out says nothing
    return f"{where}{s.of} | {s.done}"


def explained(place: str) -> str | None:
    """The kind of reason nothing can change at the place (spoil_explained.py), or None."""
    from spoil_explained import why
    return why(place)


def spoiled(tree: exp.Expr, s: Site) -> tuple[exp.Expr, str]:
    """A copy of the statement with the site spoiled, and what stood there."""
    from maratus.sqltree import duckdb_text
    bad = tree.copy()
    node = next(x for i, x in enumerate(bad.walk()) if i == s.index)
    was = duckdb_text(node)[:300]
    s.edit(node)
    return bad, was


def run(out: Path, piece: int, pieces: int, seconds: float, seed: int, only: str, data: str) -> None:
    from maratus.dialect import DuckDB
    engine = Compiled()
    con, rnd = shop(data), random.Random(f"{data} {seed} {piece}")
    out.mkdir(parents=True, exist_ok=True)
    before = totals(load(out))
    tried, caught = Counter({p: c[f"same on {data}"] for p, c in before.items()}), {p for p, c in before.items() if c["caught"]}
    log: list[dict[str, Any]] = []
    n = Counter[str]()
    end = time.time() + seconds
    for name, model, req in drawn(data, seed, piece, pieces, 12):
        if time.time() > end:
            break
        if (tree := engine.tree(model, req)) is None:
            n["refused"] += 1
            continue
        want, again = (rows(con, DuckDB().finish(tree.copy())) for _ in range(2))
        if isinstance(want, str) or not want or isinstance(again, str) or not same(want, again):
            n["no answer" if isinstance(want, str) or not want else "not steady"] += 1
            continue
        n["requests"] += 1
        by_place: dict[str, list[Site]] = defaultdict(list)
        for s in sites(tree):
            by_place[name_of(s)].append(s)
        for p in by_place:
            if p not in tried:
                log.append({"place": p, "got": "seen"})
                tried[p] = 0
        left = [p for p in by_place if p not in caught and tried[p] < TRIES and only in p and explained(p) is None]
        rnd.shuffle(left)
        for p in sorted(left, key=lambda p: tried[p])[:EACH]:
            s = rnd.choice(by_place[p])
            bad, was = spoiled(tree, s)
            got = rows(con, DuckDB().finish(bad))
            how = "slow" if got == "slow" else "caught" if isinstance(got, str) or not same(want, got) else f"same on {data}"
            n[how] += 1
            tried[p] += 1
            if how == "caught":
                caught.add(p)
            log.append({"place": p, "got": how, "error": isinstance(got, str), "sql": was, "of": name, "model": model, "request": req if how.startswith("same") else None})
    (out / f"piece_{data}_{seed}_{piece}.json").write_text(json.dumps(log, default=str), encoding="utf-8")
    print(f"spoil: piece {piece} of {pieces}:", dict(n), f"places seen {len(tried)}, caught {len(caught)}")


def variants(req: dict[str, Any], rnd: random.Random) -> Iterator[dict[str, Any]]:
    """The request, simpler ones (a measure alone, without its cuts), and the same asked on the edges: as of the first and the last day of a period."""
    from edge_shop import EDGE_DAYS
    yield req
    plain = {k: v for k, v in req.items() if k not in ("having", "limit", "sort", "others", "sample", "totals", "subtotals")}
    days = [str(d) for d in EDGE_DAYS if str(d) >= "2026-01-20"]
    for m in rnd.sample(req["measures"], len(req["measures"]))[:3]:
        yield {**plain, "measures": [m]}
    for base in (req, plain, plain, plain):
        out = {**base, "as_of": rnd.choice(days)}
        if isinstance(out.get("period"), list) and rnd.random() < 0.7:
            out["period"] = sorted(rnd.sample(days, 2))
        yield out
    yield {k: v for k, v in plain.items() if k not in ("period", "cohort", "filters")}


def smaller(req: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The request with one thing less."""
    for k in ("having", "limit", "others", "sort", "subtotals", "totals", "sample", "filters", "cohort", "period", "anchor", "timezone", "fill", "guards"):
        if k in req:
            yield {n: v for n, v in req.items() if n != k and not (k == "limit" and n == "others")}
    for k in ("measures", "by"):
        if len(req[k]) > (k == "measures"):
            yield from ({**req, k: [x for x in req[k] if x != gone]} for gone in req[k])
    for m in req["measures"]:
        name, *mods = m.split("@")
        yield from ({**req, "measures": [x if x != m else "@".join([name, *mods[:i], *mods[i + 1:]]) for x in req["measures"]]} for i in range(len(mods)))


def search(out: Path, piece: int, pieces: int, seconds: float) -> None:
    """Whether the edge shops can tell a place nobody caught when it is asked otherwise: its requests, simpler and on the edges (variants). What tells it is
    made small: a request for edge_cases.py. A place no variant tells is one to read the code of, for spoil_explained.py."""
    from edge_shop import SHOPS

    from maratus.dialect import DuckDB
    log, rnd = load(out), random.Random(piece)
    by = totals(log)
    asked: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for x in log:
        if x["got"].startswith("same") and not by[x["place"]]["caught"] and not any(g.startswith("told") for g in by[x["place"]]) and explained(x["place"]) is None:
            asked[x["place"]].append((x["model"], json.dumps(x["request"])))
    engine = Compiled()
    cons = {name: shop(name) for name in SHOPS}

    def tells(place: str, model: str, req: dict[str, Any], among: list[str]) -> str | None:
        try:
            tree = engine.tree(model, req)
        except Exception:  # noqa: BLE001     (a request made smaller may mean nothing)
            return None
        here = [s for s in sites(tree) if name_of(s) == place] if tree is not None else []
        for name in among if here and tree is not None else ():
            want = rows(cons[name], DuckDB().finish(tree.copy()))
            for s in here[:4]:
                if isinstance(want, list) and isinstance(got := rows(cons[name], DuckDB().finish(spoiled(tree, s)[0])), list) and not same(want, got):
                    return name
        return None
    found: list[dict[str, Any]] = []
    end, done = time.time() + seconds, 0
    for place in sorted(asked)[piece::pieces]:
        if time.time() > end:
            break
        done += 1
        asks = list(dict.fromkeys(asked[place]))
        rnd.shuffle(asks)
        until, hit = time.time() + 9, None
        for model, text in asks[:8]:
            for req in variants(json.loads(text), rnd):
                if hit is None and time.time() < until and (name := tells(place, "plain" if model == "diff" else model, req, list(cons))):
                    hit = (name, "plain" if model == "diff" else model, req)
        if hit is not None:
            name, model, req = hit
            again, until = True, time.time() + 9
            while again and time.time() < until:
                again = False
                for less in smaller(req):
                    if tells(place, model, less, [name]):
                        req, again = less, True
                        break
            found.append({"place": place, "got": f"told by {name}", "model": model, "request": req, "sql": "", "of": "search"})
        else:
            found.append({"place": place, "got": "not told"})
    (out / f"piece_search_{piece}_{int(time.time())}.json").write_text(json.dumps(found, default=str), encoding="utf-8")
    print(f"spoil: search {piece} of {pieces}: {done} places of {len(asked)}, told {sum(x['got'].startswith('told') for x in found)}")


# ---- the report ------------------------------------------------------------------------------------------------------

def load(out: Path) -> list[dict[str, Any]]:
    return [x for f in sorted(out.glob("piece_*.json")) for x in json.loads(f.read_text(encoding="utf-8"))]


def totals(log: list[dict[str, Any]]) -> dict[str, Counter[str]]:
    by: dict[str, Counter[str]] = defaultdict(Counter)
    for x in log:
        by[x["place"]].update([x["got"]] if x["got"] != "seen" else [])
    return by


def report(out: Path, everything: bool) -> None:
    """Counts of the places: caught, never caught because nothing can change (by kind), never caught and not explained; then the last ones by name."""
    from spoil_explained import KINDS, lost
    by = totals(load(out))
    state = {p: "caught" if c["caught"] else "told" if any(g.startswith("told") for g in c) else explained(p) or ("open" if any(g.startswith("same on") for g in c) else "untried")
             for p, c in by.items()}
    counts = Counter(state.values())
    spoilings = sum(k for c in by.values() for g, k in c.items() if g == "caught" or g.startswith("same on"))
    print(f"{len(by)} places, {spoilings} spoilings: caught {counts['caught']}, told by a search {counts['told']}, nothing can change {sum(counts[k] for k in KINDS)}, "
          f"open {counts['open']}, not tried {counts['untried']}")
    for kind, reason in KINDS.items():
        print(f"  {counts[kind]:4} {kind}: {reason}")
    for module, text in lost(Path(PACKAGE)):
        print(f"  explained, but the line is gone, read the code again: {module} {text}")
    ops: dict[str, Counter[str]] = defaultdict(Counter)
    for p, s in state.items():
        ops[p.rsplit(" | ", 1)[1]][s if s in ("caught", "told", "open", "untried") else "explained"] += 1
    for op, c in sorted(ops.items()):
        print(f"  {op:32} caught {c['caught']:4}  told {c['told']:3}  explained {c['explained']:4}  open {c['open']:4}  not tried {c['untried']:3}")
    for p, s in sorted(state.items()):
        if s == "open" or everything:
            print(f"{s:8} {sum(k for g, k in by[p].items() if g.startswith('same on')):3}  {p}")


def show(out: Path, text: str, n: int) -> None:
    log = [x for x in load(out) if text in x["place"] and x["got"].startswith("same")]
    for p, xs in sorted({p: [x for x in log if x["place"] == p] for p in {x["place"] for x in log}}.items()):
        print(f"== {len(xs)} {p}")
        for x in xs[:n]:
            print("  ", x["sql"].replace("\n", " "), "\n       ", x["of"], json.dumps(x["request"], default=str)[:600])


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("do", choices=["run", "search", "report", "show"])
    ap.add_argument("out", type=Path)
    ap.add_argument("rest", nargs="*")
    ap.add_argument("--seconds", type=float, default=50)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--places", default="")
    ap.add_argument("--data", default="dirty", help="dirty, or an edge shop: edges, few, some")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--n", type=int, default=2)
    a = ap.parse_args()
    sys.setrecursionlimit(20000)
    match a.do:
        case "run":
            run(a.out, int(a.rest[0]), int(a.rest[1]), a.seconds, a.seed, a.places, a.data)
        case "search":
            search(a.out, int(a.rest[0]), int(a.rest[1]), a.seconds)
        case "report":
            report(a.out, a.all)
        case "show":
            show(a.out, a.rest[0], a.n)


if __name__ == "__main__":
    main()
