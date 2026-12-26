"""Life windows and anchors read from a query (docs/design/drafts.md, "Life windows and cohorts"): a condition that
counts the days from an entity's date to a row's date (`date_diff('day', c.first_order_date, o.order_date) <= 6`,
`o.order_date - c.first_order_date BETWEEN 7 AND 13`, `o.order_date < c.first_order_date + INTERVAL 7 DAY`) is a life
window, and a view of the first day per key (`SELECT customer_id, min(order_date) FROM orders GROUP BY 1`) is the
column of the entity's table that holds that day, once the data says it does. The trees have their columns resolved
(parse.py); the SQL run is sqlglot's, from the parsed log."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlglot import exp

from ..model.refs import GRAINS
from .exprs import Col, Unread, literal
from .tables import Tables

DayKind = Callable[[Col], "bool | None"]          # True: a DATE column; False: a moment (TIMESTAMP); None: no date
DAY_ONLY = "day_only"                             # meta of a column written in for a moment it holds only the day of


@dataclass(frozen=True, slots=True, order=True)
class Life:
    """Days from `anchor` (a date of the entity's table) to `date` (the fact's): `lo` to `hi`, both included, 0 the
    anchor's own day; None for an open end."""
    anchor: Col
    date: Col
    lo: int | None
    hi: int | None

    def both(self, other: Life | None) -> Life:
        """The days both hold."""
        if other is None:
            return self
        if (other.anchor, other.date) != (self.anchor, self.date):
            raise Unread(f"two life windows of other dates ({self.anchor.sql()} and {other.anchor.sql()}): one anchor per measure")
        lo = max((x for x in (self.lo, other.lo) if x is not None), default=None)
        hi = min((x for x in (self.hi, other.hi) if x is not None), default=None)
        if lo is not None and hi is not None and lo > hi:
            raise Unread(f"a life window of no day (days {lo} to {hi} since {self.anchor.sql()})")
        return Life(self.anchor, self.date, lo, hi)

    def modifier(self) -> str:
        """The model's life window: days of life are days since the anchor (`D7` is days 0..6)."""
        a = self.lo or 0
        if self.hi is None:
            return f"DAY{a}+"
        b = self.hi
        return f"D{b + 1}" if a == 0 else f"DAY{a}" if a == b else f"life({a}, {b})"


def life_of(cond: exp.Expr, fact: str, kind: DayKind) -> Life | None:
    """The life window a condition is, None when it relates no date of the fact to a date of another table; Unread when
    it does in a way the draft does not read as whole days."""
    found = _dates(cond, fact, kind)
    if found is None:
        return None
    date, anchor = found
    what = f"{cond.sql('duckdb')[:70]}"
    if isinstance(cond, exp.Between):
        side = _diff(cond.this, fact, kind)
        lo, hi = _number(cond.args["low"]), _number(cond.args["high"])
        if side is None or lo is None or hi is None:
            raise Unread(f"{what}: days from {anchor.sql()} to {date.sql()} the draft does not read")
        return _bounded(side, ">=", lo, None).both(_bounded(side, "<=", hi, None))
    ops: dict[type[exp.Expr], str] = {exp.GTE: ">=", exp.GT: ">", exp.LTE: "<=", exp.LT: "<", exp.EQ: "="}
    flip = {">=": "<=", ">": "<", "<=": ">=", "<": ">", "=": "="}
    if type(cond) in ops:
        op = ops[type(cond)]
        left, right = cond.this, cond.expression
        for a, b, o in ((left, right, op), (right, left, flip[op])):
            side, n = _diff(a, fact, kind), _number(b)
            if side is not None and n is not None:
                return _bounded(side, o, n, None)
        for a, b, o in ((left, right, op), (right, left, flip[op])):
            shifted = _shifted(a, b, fact, kind)
            if shifted is not None:
                side, n, whole = shifted
                if not whole and o not in (">=", "<"):
                    raise Unread(f"{what}: {date.sql()} is a moment; `{o}` against a day cuts it inside a day (`>=` and `<` keep whole days)")
                return _bounded(side, o, n, None)
    raise Unread(f"{what}: days from {anchor.sql()} to {date.sql()} the draft does not read (date_diff('day', anchor, date), date - "
                 f"anchor, or date against anchor + n days)")


def _bounded(side: tuple[Col, Col, int], op: str, n: int, _: None) -> Life:
    """sign * (date - anchor) op n, as days lo..hi of (date - anchor)."""
    date, anchor, sign = side
    if sign < 0:
        op, n = {">=": "<=", ">": "<", "<=": ">=", "<": ">", "=": "="}[op], -n
    lo = n if op in (">=", "=") else n + 1 if op == ">" else None
    hi = n if op in ("<=", "=") else n - 1 if op == "<" else None
    return Life(anchor, date, lo, hi)


def _dates(cond: exp.Expr, fact: str, kind: DayKind) -> tuple[Col, Col] | None:
    """(the fact's date, the other table's date) a condition reads, when it reads one of each."""
    cs = {Col(c.table, c.name) for c in cond.find_all(exp.Column)}
    mine = [c for c in cs if c.table == fact and kind(c) is not None]
    other = [c for c in cs if c.table != fact and kind(c) is not None]
    if not mine or not other:
        return None
    if len(mine) > 1 or len(other) > 1 or len(cs) > 2:
        raise Unread(f"{cond.sql('duckdb')[:70]}: a condition over several dates (one life window relates two)")
    return mine[0], other[0]


def _day(node: exp.Expr, kind: DayKind) -> tuple[Col, bool] | None:
    """A date column, or one cast to a DATE: the column and whether it holds whole days."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, (exp.Cast, exp.TryCast)) and node.to.this == exp.DataType.Type.DATE and isinstance(node.this, exp.Column):
        c = Col(node.this.table, node.this.name)
        return (c, True) if kind(c) is not None else None
    if isinstance(node, (exp.Date, exp.TsOrDsToDate)) and isinstance(node.this, exp.Column) and not node.expressions:
        c = Col(node.this.table, node.this.name)
        return (c, True) if kind(c) is not None else None
    if isinstance(node, exp.Column):
        c = Col(node.table, node.name)
        k = kind(c)
        return None if k is None else (c, k)
    return None


def _diff(node: exp.Expr, fact: str, kind: DayKind) -> tuple[Col, Col, int] | None:
    """(the fact's date, the anchor, sign) of an expression of whole days between them: date_diff('day', a, d) (DuckDB
    counts the day boundaries crossed: the days between the dates), d - a over two dates."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.DateDiff):
        unit = node.args.get("unit")
        if (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else "day").lower() not in ("day", "days"):
            return None
        x, y = _day(node.this, kind), _day(node.expression, kind)
        if x is None or y is None:
            return None
        return _oriented(x[0], y[0], fact)
    if isinstance(node, exp.Sub):
        x, y = _day(node.this, kind), _day(node.expression, kind)
        if x is None or y is None or not x[1] or not y[1]:
            return None
        return _oriented(x[0], y[0], fact)
    return None


def _oriented(x: Col, y: Col, fact: str) -> tuple[Col, Col, int] | None:
    if x.table == fact and y.table != fact:
        return x, y, 1
    if y.table == fact and x.table != fact:
        return y, x, -1
    return None


def _shifted(date: exp.Expr, other: exp.Expr, fact: str, kind: DayKind) -> tuple[tuple[Col, Col, int], int, bool] | None:
    """`d op a + n` (n days, or INTERVAL n DAY; a a DATE): (d, a, 1), n, and whether d holds whole days."""
    d = _day(date, kind)
    if d is None or d[0].table != fact:
        return None
    while isinstance(other, exp.Paren):
        other = other.this
    n = 0
    if isinstance(other, (exp.Add, exp.Sub)):
        step = _days(other.expression)
        if step is None:
            return None
        n = step if isinstance(other, exp.Add) else -step
        other = other.this
    a = _day(other, kind)
    if a is None or a[0].table == fact or not a[1]:
        return None
    return (d[0], a[0], 1), n, d[1]


def _days(node: exp.Expr) -> int | None:
    if isinstance(node, exp.Interval):
        unit = node.args.get("unit")
        if (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else "").lower() not in ("day", "days"):
            return None
        ok, v = literal(node.this) if isinstance(node.this, exp.Expr) else (False, None)
        if ok and isinstance(v, str) and v.strip().lstrip("-").isdigit():
            return int(v.strip())
        return v if ok and isinstance(v, int) and not isinstance(v, bool) else None
    return _number(node)


def _number(node: exp.Expr) -> int | None:
    ok, v = literal(node)
    return v if ok and isinstance(v, int) and not isinstance(v, bool) else None


def anchor_view(db: Tables) -> Callable[[exp.Select, str], exp.Select | None]:
    """The callback of views.inline for a view that aggregates: the first day per key (`SELECT k, min(d) AS a FROM t
    [WHERE ...] GROUP BY k`) as a plain view of the table keyed by k whose date column holds that day for every key
    (and nothing for the keys the view has not), checked in the data; None for any other view; Unread when no table
    holds it."""
    def found(body: exp.Select, what: str) -> exp.Select | None:
        shape = _first_shape(body)
        if shape is None:
            return None
        table, key, date, k_out, a_out = shape
        types = db.columns(table) or {}
        if key not in types or date not in types or not db.is_date(table, date):
            return None
        view = body.copy()
        view.set("expressions", [exp.alias_(exp.column(key), "__key"), exp.alias_(exp.Min(this=exp.column(date)), "__first")])
        view.set("group", exp.Group(expressions=[exp.column(key)]))
        sql = _unqualified(view).sql("duckdb")
        for t in db.names():
            cols = db.columns(t) or {}
            if t == table or key not in cols or not db.unique(t, key):
                continue
            for col in db.dates(t):
                by_day = cols[col] != types[date]
                if db.holds_first(sql, t, key, col, by_day):
                    first = exp.column(col, table="e")
                    if by_day:
                        first.meta[DAY_ONLY] = f"{what} holds the moment of the first {date}; {t}.{col} its day"
                    return exp.select(exp.alias_(exp.column(key, table="e"), k_out), exp.alias_(first, a_out)).from_(
                        exp.Table(this=exp.to_identifier(t), alias=exp.TableAlias(this=exp.to_identifier("e")))).where(
                        exp.Not(this=exp.Is(this=exp.column(col, table="e"), expression=exp.Null())))
        raise Unread(f"{what}: the first {date} of {table} per {key}, computed in the query; the model's anchor is a date column of the "
                     f"entity's table, and no table keyed by {key} has one that holds this day for every {key} (a column to add, as dbt would)")
    return found


def _first_shape(body: exp.Select) -> tuple[str, str, str, str, str] | None:
    """(table, key, date, the key's output name, the first day's) of `SELECT k, min(d) AS a FROM t [WHERE ...] GROUP BY k`."""
    frm = body.args.get("from_") or body.args.get("from")
    if frm is None or not isinstance(frm.this, exp.Table) or body.args.get("joins") or body.args.get("having"):
        return None
    group = body.args.get("group")
    items = body.expressions
    if group is None or len(group.expressions) != 1 or len(items) != 2:
        return None
    keys = [e for e in items if isinstance(e.unalias(), exp.Column)]
    firsts = [e for e in items if isinstance(e.unalias(), exp.Min) and isinstance(e.unalias().this, exp.Column)]
    if len(keys) != 1 or len(firsts) != 1 or not isinstance(firsts[0], exp.Alias):
        return None
    k = keys[0].unalias()
    g = group.expressions[0]
    position = isinstance(g, exp.Literal) and not g.is_string and str(g.this) == str(items.index(keys[0]) + 1)
    if not position and not (isinstance(g, exp.Column) and g.name.lower() in (k.name.lower(), keys[0].alias_or_name.lower())):
        return None
    table = ".".join(p.name.lower() for p in frm.this.parts)
    return table, k.name.lower(), firsts[0].unalias().this.name.lower(), keys[0].alias_or_name.lower(), firsts[0].alias.lower()


def _unqualified(tree: exp.Select) -> exp.Select:
    def strip(node: exp.Expr) -> exp.Expr:
        return exp.column(node.name) if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star) else node
    out = tree.copy().transform(strip)
    frm = out.args.get("from_") or out.args.get("from")
    if frm is not None and isinstance(frm.this, exp.Table):
        frm.this.set("alias", None)
    assert isinstance(out, exp.Select)
    return out


def day_level(tree: exp.Expr) -> None:
    """Unread when a column that holds only the day of the moment the query read is used other than by its day."""
    for c in tree.find_all(exp.Column):
        why = c.meta.get(DAY_ONLY)
        if not why:
            continue
        node: exp.Expr = c
        parent = node.parent
        while isinstance(parent, exp.Paren):
            node, parent = parent, parent.parent
        if not _by_day(parent, node):
            raise Unread(f"{why}: read only by its day (date_trunc, a cast to DATE, date_diff in days, a bound of whole days), not as "
                         f"{'a column of its own' if parent is None or isinstance(parent, (exp.Select, exp.Alias, exp.Group)) else parent.sql('duckdb')[:60]}")


def _by_day(parent: exp.Expr | None, node: exp.Expr) -> bool:
    if isinstance(parent, (exp.DateTrunc, exp.TimestampTrunc)):
        unit = parent.args.get("unit")
        return (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else "").lower() in GRAINS
    if isinstance(parent, exp.DateDiff):
        unit = parent.args.get("unit")
        return (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else "day").lower() in ("day", "days", *GRAINS)
    if isinstance(parent, (exp.Cast, exp.TryCast)):
        return bool(parent.to.this == exp.DataType.Type.DATE)
    if isinstance(parent, (exp.Date, exp.TsOrDsToDate, exp.Is)):
        return True
    if isinstance(parent, (exp.GTE, exp.LT)):
        other = parent.expression if parent.this is node else parent.this
        ok, v = literal(other)
        return ok and isinstance(v, str) and len(v.strip()) == 10
    return False
