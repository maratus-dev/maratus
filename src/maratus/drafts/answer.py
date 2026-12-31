"""The shape of a query's answer read for the draft (docs/design/drafts.md, "HAVING, ORDER BY, LIMIT and window
functions"): HAVING as the request's `having`, ORDER BY and LIMIT as its `sort` and `limit`, and window functions over
the groups as the request's calculations over the answer's rows (running, rank, previous, next, first) or a measure not
broken down (`@total`, `@by`). A window the model has nothing for is named, not read.

The functions here take the trees of parse.py's reader (columns resolved to their tables) and two callbacks of it:
`measure(expr)`, the position of the measure item an aggregate expression is (a hidden one when the query does not
select it), and `key(expr)`, the position of the grouping item an expression is (None when it is none)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from sqlglot import exp

from .exprs import Unread, as_filter

WindowKind = Literal["running", "rank", "previous", "next", "first", "total", "moving"]
Frame = Literal["rows", "range"]
OUT = "__o"                     # a measure item of the query in a calculation's formula: __o<position>
WIN = "__w"                     # a window of a calculation's formula: __w0, __w1, ...
LIMIT = 100_000                 # the request's largest `limit` (limits.MAX_LIMIT)
Measure = Callable[[exp.Expr], int]
KeyOf = Callable[[exp.Expr], "int | None"]
Moving = Callable[[exp.Expr, str, int], int]          # (an aggregate expression, sum/avg/min/max, the key it goes along) -> its measure item


@dataclass(frozen=True, slots=True)
class Window:
    """A window function over the groups: `kind`, the measure item it reads (`out`, a select position), how many rows
    away (`steps`, previous and next), the key it goes along (`along`, ORDER BY) and the keys it restarts on or ranks
    within (`within`, PARTITION BY), each a select position; for `total`, the aggregate over the groups (sum, min, max).
    `moving`: the measure item over the `steps` periods up to each row (`frame` rows, or a range of the key's unit), the
    sum of a sum or the nested measure per period of the others."""
    kind: WindowKind
    out: int
    steps: int = 1
    along: int | None = None
    within: tuple[int, ...] = ()
    frame: Frame | None = None


@dataclass(frozen=True, slots=True)
class Calc:
    """A select item with window functions: `formula`, DuckDB SQL over __o<k> (the measure item at position k) and
    __w<i> (its windows)."""
    position: int
    alias: str | None
    formula: str
    windows: tuple[Window, ...]


@dataclass(frozen=True, slots=True)
class Having:
    """A condition of HAVING on the measure item at `out`: the request's condition (a list, or a mapping of `between`,
    `gt`, `lt`, `not`, `empty`)."""
    out: int
    cond: Any


def calc(position: int, alias: str | None, item: exp.Expr, measure: Measure, key: KeyOf, aggregate: Callable[[exp.Expr], bool],
         moving: Moving | None = None) -> Calc:
    """A select item holding window functions; `aggregate(node)`: is the node an aggregate of the query's fact."""
    windows: list[Window] = []

    def put_window(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Window):
            windows.append(window(node, measure, key, moving))
            return exp.column(f"{WIN}{len(windows) - 1}")
        return node
    tree = item.copy().transform(put_window)

    def put_measure(node: exp.Expr) -> exp.Expr:
        if aggregate(node):
            return exp.column(f"{OUT}{measure(node)}")
        return node
    tree = tree.transform(put_measure)
    if stray := [c for c in tree.find_all(exp.Column) if not c.name.startswith((OUT, WIN))]:
        raise Unread(f"a column outside an aggregate next to a window function ({stray[0].sql('duckdb')})")
    return Calc(position, alias, tree.sql("duckdb"), tuple(windows))


def window(node: exp.Window, measure: Measure, key: KeyOf, moving: Moving | None = None) -> Window:
    """A window function the model has a calculation for; Unread naming why otherwise."""
    func = node.this
    if node.args.get("alias") or isinstance(func, exp.Identifier):
        raise Unread("a named window (WINDOW w AS ...): not read")
    within = tuple(_key(p, key, "PARTITION BY") for p in node.args.get("partition_by") or [])
    order = node.args.get("order")
    ordered: list[exp.Ordered] = list(order.expressions) if order is not None else []
    spec = node.args.get("spec")
    text = node.sql("duckdb")[:80]
    if isinstance(func, exp.Rank):
        if len(ordered) != 1 or spec is not None:
            raise Unread(f"{text}: rank() ordered by one measure is read")
        if not ordered[0].args.get("desc"):
            raise Unread(f"{text}: a rank of the smallest first; the model's rank puts the largest first")
        return Window("rank", measure(ordered[0].this), within=within)
    if isinstance(func, (exp.Lag, exp.Lead)):
        if func.args.get("default") is not None:
            raise Unread(f"{text}: {func.sql_name().lower()} with a default value; the model's previous and next are empty where no row is")
        steps = _steps(func.args.get("offset"), text)
        return Window("previous" if isinstance(func, exp.Lag) else "next", measure(func.this), steps, _along(ordered, key, text), within)
    if isinstance(func, exp.FirstValue):
        if spec is not None and not _whole_frame(spec):
            raise Unread(f"{text}: first_value over a frame of its own")
        return Window("first", measure(func.this), 1, _along(ordered, key, text), within)
    if isinstance(func, (exp.Sum, exp.Min, exp.Max)) and func.this is not None and func.this.find(exp.AggFunc):
        inner = func.this
        if not ordered and spec is None:
            return Window("total", _total(func, inner, measure, text), within=within)
        if isinstance(func, exp.Sum) and ordered and (spec is None or _running_frame(spec)):
            return Window("running", measure(inner), 1, _along(ordered, key, text), within)
    if isinstance(func, (exp.Sum, exp.Avg, exp.Min, exp.Max)) and func.this is not None and func.this.find(exp.AggFunc) and ordered and spec is not None:
        found = _moving_frame(spec)
        if found is None or moving is None:
            raise Unread(f"{text}: a frame other than n rows or n days (of the key's unit) up to the current row")
        frame, n = found
        along = _along(ordered, key, text)
        agg = func.sql_name().lower()
        return Window("moving", moving(func.this, agg, along), n, along, within, frame)
    name = func.sql_name().lower() if isinstance(func, exp.Func) else type(func).__name__
    if isinstance(func, exp.AggFunc) and (ordered or spec is not None):
        raise Unread(f"{text}: a moving {name} over the rows; the model's windows over dates (@last) count days, not rows, and read "
                     f"days before the period: not the same")
    raise Unread(f"the window function {name} ({text}): the model's calculations are running, rank, previous, next and first")


def _key(node: exp.Expr, key: KeyOf, where: str) -> int:
    found = key(node)
    if found is None:
        raise Unread(f"{where} {node.sql('duckdb')[:60]}, which is not a grouping column of the query")
    return found


def _along(ordered: list[exp.Ordered], key: KeyOf, text: str) -> int:
    if len(ordered) != 1 or ordered[0].args.get("desc"):
        raise Unread(f"{text}: a window ordered by one grouping column ascending is read (the model's calculations go along a date)")
    return _key(ordered[0].this, key, "ORDER BY")


def _steps(offset: exp.Expr | None, text: str) -> int:
    if offset is None:
        return 1
    if isinstance(offset, exp.Literal) and not offset.is_string and str(offset.this).isdigit() and int(offset.this) >= 1:
        return int(offset.this)
    raise Unread(f"{text}: an offset that is not a whole number above 0")


def _total(func: exp.Sum | exp.Min | exp.Max, inner: exp.Expr, measure: Measure, text: str) -> int:
    """sum(sum(x)) OVER (), min(min(x)), max(max(x)), sum(count(*)): the measure over every group, which a measure not
    broken down gives (`@total`, `@by`) only when its aggregate adds up that way."""
    kinds: tuple[type[exp.Expr], ...] = (exp.Sum, exp.Count) if isinstance(func, exp.Sum) else (exp.Min,) if isinstance(func, exp.Min) else (exp.Max,)
    agg = inner.this if isinstance(inner, exp.Filter) else inner
    if not isinstance(agg, kinds) or (isinstance(agg, exp.Count) and isinstance(agg.this, exp.Distinct)):
        raise Unread(f"{text}: {func.sql_name().lower()} over the groups of {agg.sql('duckdb')[:40]} is not that measure over all of them")
    return measure(inner)


def _moving_frame(spec: exp.Expr) -> tuple[Frame, int] | None:
    """A frame of n periods up to the current row: `ROWS [BETWEEN] k PRECEDING [AND CURRENT ROW]` (rows), `RANGE BETWEEN
    INTERVAL k <unit> PRECEDING AND CURRENT ROW` (the key's periods: its unit checked later); (frame, k + 1)."""
    end = str(spec.args.get("end") or "CURRENT ROW").upper()
    if end != "CURRENT ROW" or str(spec.args.get("start_side") or "").upper() != "PRECEDING":
        return None
    start = spec.args.get("start")
    kind = str(spec.args.get("kind") or "").upper()
    if kind == "ROWS" and isinstance(start, exp.Literal) and not start.is_string and str(start.this).isdigit():
        return "rows", int(start.this) + 1
    if kind == "RANGE" and isinstance(start, exp.Interval) and isinstance(start.this, exp.Literal) and str(start.this.this).isdigit():
        unit = start.args.get("unit")
        word = (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else "").lower().rstrip("s")
        if word == "day":
            return "range", int(start.this.this) + 1
    return None


def _whole_frame(spec: exp.Expr) -> bool:
    return str(spec.args.get("start") or "").upper() == "UNBOUNDED" and str(spec.args.get("end") or "").upper() == "UNBOUNDED"


def _running_frame(spec: exp.Expr) -> bool:
    start, end = str(spec.args.get("start") or "").upper(), str(spec.args.get("end") or "CURRENT ROW").upper()
    return start == "UNBOUNDED" and str(spec.args.get("start_side") or "").upper() == "PRECEDING" and end == "CURRENT ROW"


def having(conds: list[exp.Expr], measure: Measure, alias: Callable[[exp.Expr], int | None]) -> tuple[Having, ...]:
    """The conditions of HAVING (split at its top AND), each on one measure; `alias(node)`: the measure item a select
    alias names. Two conditions on one measure are read when they bound it from both sides."""
    out: dict[int, Any] = {}
    for c in conds:
        if c.find(exp.Window):
            raise Unread("a window function in HAVING")
        side = _measure_side(c)
        if side is None:
            raise Unread(f"HAVING {c.sql('duckdb')[:60]}: a condition of one measure against numbers is read")
        pos = alias(side) if isinstance(side, exp.Column) else measure(side)
        if pos is None:
            raise Unread(f"HAVING {c.sql('duckdb')[:60]}: {side.sql('duckdb')} is no measure of the query")
        marked = c.copy()
        for node in marked.walk():
            if node == side:
                node.replace(exp.column("__h"))
                break
        f = as_filter(marked)
        if f is None or f[0].name != "__h" or (isinstance(f[1], dict) and "starts_with" in f[1]):
            raise Unread(f"HAVING {c.sql('duckdb')[:60]}: a condition of one measure against numbers is read")
        out[pos] = _both(out[pos], f[1], c) if pos in out else f[1]
    return tuple(Having(p, cond) for p, cond in out.items())


def _measure_side(c: exp.Expr) -> exp.Expr | None:
    inner = c.this if isinstance(c, exp.Not) else c
    if isinstance(inner, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
        for side in (inner.this, inner.expression):
            if isinstance(side, exp.Expr) and (side.find(exp.AggFunc) or (isinstance(side, exp.Column) and not side.table)):
                return side
        return None
    if isinstance(inner, (exp.Between, exp.In, exp.Is)) and isinstance(inner.this, exp.Expr):
        return inner.this
    return None


def _both(a: Any, b: Any, c: exp.Expr) -> Any:
    lo = [x for x in (a, b) if isinstance(x, dict) and set(x) == {"between"} and x["between"][1] is None]
    hi = [x for x in (a, b) if isinstance(x, dict) and set(x) == {"between"} and x["between"][0] is None]
    if len(lo) == 1 and len(hi) == 1:
        return {"between": [lo[0]["between"][0], hi[0]["between"][1]]}
    raise Unread(f"HAVING {c.sql('duckdb')[:60]}: a second condition on one measure (the request's having holds one per measure)")


Sort = tuple[int, str]                   # a select position, asc or desc


def order(items: list[exp.Ordered], limit: exp.Expr | None, position: Callable[[exp.Expr], int | None]) -> tuple[tuple[Sort, ...], int | None, str | None]:
    """(sort, limit, a note): the ORDER BY items as the request's sort (a select position and asc or desc each, the first
    deciding first) up to one that the query does not select, LIMIT as its limit. LIMIT needs ORDER BY on a selected
    column (else the rows kept are the database's choice)."""
    count = _limit(limit) if limit is not None else None
    found: dict[int, str] = {}
    unread: exp.Expr | None = None
    for x in items:
        if (at := position(x.this)) is None:
            unread = x.this
            break
        found.setdefault(at, "desc" if x.args.get("desc") else "asc")          # named twice: the second decides nothing
    if count is not None and not found:
        raise Unread("LIMIT without ORDER BY on a column of the query: which rows are kept is the database's choice" if not items else
                     f"LIMIT after ORDER BY {items[0].this.sql('duckdb')[:40]}, which the query does not select")
    note = None
    if count is not None and unread is not None:
        note = (f"its ORDER BY goes on with {unread.sql('duckdb')[:40]}, which the query does not select; the request sorts by the columns before it, "
                f"so rows tied on them at the limit may be cut otherwise")
    return tuple(found.items()), count, note


def _limit(node: exp.Expr) -> int:
    if isinstance(node, exp.Fetch):
        options = node.args.get("limit_options")
        if options is not None and (options.args.get("percent") or options.args.get("with_ties")):
            raise Unread("FETCH ... PERCENT or WITH TIES: the request's limit is a number of rows")
        value = node.args.get("count")
    else:
        value = node.args.get("expression")
    if isinstance(value, exp.Literal) and not value.is_string and str(value.this).isdigit() and 1 <= int(value.this) <= LIMIT:
        return int(value.this)
    raise Unread(f"LIMIT {value.sql('duckdb') if isinstance(value, exp.Expr) else value}: a number of rows from 1 to {LIMIT:,} is read")
