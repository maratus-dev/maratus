"""The noise of a split (docs/design/change.md, "Decisions: the noise of a group's lift"): every part of a split, and
a group's lift, is a function of each group's a and b in both periods (four components a group); each entity is one
draw (docs/design/noise.md), its totals in a group its components there. The split's statement gets the entities'
totals per group and period (the measure's a and b by the dimension and the entity's key, in both periods), joined to
themselves on the entity: the cross moments M of every two groups that share an entity, and each group's sums of its
entities' totals (to check that they are the group's numbers). The gradient of each number is the split's own
arithmetic (change_math.group_parts, lift_of) run on numbers that carry their derivatives; V = g' M g, the interval
the value -+ z sqrt(V)."""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from sqlglot import exp

from . import sqltree as t
from .builder.noise_kinds import level_z, noise_kind, why_none
from .change_math import TOLERANCE, Parts, Side, group_parts, lift_of
from .compiler import Compiled, compile_query, parse
from .errors import QueryError
from .features import entity_key
from .model import Model
from .request import Query, with_formulas
from .resolve import Resolver
from .sqltree import Piece

PAIRS = 2                     # the step of the moments' rows in the split's stack (0 and 1: the two periods' answers)
C = 4                         # a group's components: a and b in the period compared with, a and b in `period`
MOMENTS = C * C               # the columns of a row of moments: x_c * y_d, then the x side's own sums
SLOTS = 2 * C + 2             # a number's derivatives: the group's four, the whole's four, the weights' and the rate parts' sums
MAX_GROUPS = 500              # a split with more groups (in the two periods together) gets no interval: the moments are not read


@dataclass(frozen=True, slots=True)
class Plan:
    """The noise asked of a split: its level, and why it has no interval when that is known as it is compiled."""
    level: float
    entity: str | None
    why: str | None


@dataclass(frozen=True, slots=True)
class Noise:
    """The half-widths of a split's numbers (z sqrt(V)): per group its parts (volume, mix, rate) and their sum, its
    lift (None: no lift); the totals row's parts and the change. `why`: why there is none (then every tuple is empty)."""
    level: float
    why: str | None
    parts: tuple[tuple[float, ...] | None, ...] = ()
    lifts: tuple[float | None, ...] = ()
    total: tuple[float, ...] = ()

    @property
    def z(self) -> float:
        return level_z(self.level)


def plan_t(model: Model, body: dict[str, Any], q: Query, a: str, b: str, formulas: tuple[tuple[str, str], ...], dims: Sequence[str],
           periods: Sequence[tuple[Any, Any]], as_of: str, tables: dict[str, str] | None, each: Any, rollups: dict[str, Any] | None,
           limit: int | None = None, answers: Sequence[str] = ()) -> tuple[tuple[exp.Expr, exp.Expr] | None, Plan]:
    """The part of the split's statement that reads the entities' totals (None: no interval, the plan says why). The
    moments are read only when the groups of both periods together are at most `cap` (the split's bound twice over:
    past it a period has too many and the split is refused; MAX_GROUPS without one). With `limit`, `answers` are the
    split's two answers (cut to limit + 1 groups and the totals row): in the split's one statement the entities' rows
    are joined only when each has at most limit groups. The part comes twice: as it stands in that statement, and
    without the look at the answers, for a search that has read them first (drivers.py): the database reads the
    entities' rows before it evaluates a condition on the answers, so only a search that reads the answers first and
    then asks nothing of a dimension past its bound (a brand) is spared the reading."""
    assert q.intervals is not None
    level = q.intervals
    if q.sample is not None:
        return None, Plan(level, None, "a sampled request: the sample's error is not added to a split's noise yet")
    m, ent = entity_key(model)
    mm = with_formulas(m, formulas)
    r = Resolver(mm, q.guards, q.period)
    for ref in (a, b):
        r.ref(ref)
    for i in r.insts:
        kind = noise_kind(mm, i)
        if kind != "total":
            why = "of a fact without an entity" if kind == "exact" else why_none(mm, i).split(";")[0]
            return None, Plan(level, ent, f"{i.measure} is {why}: not a total of the entities' own rows")
    by = [*dims, *([ent] if ent not in dims else [])]
    steps: list[Compiled] = []
    for p in periods:
        req = {**body, "by": by, "measures": [a, b], "formulas": dict(formulas), "totals": False, "min_group": False, "as_of": as_of,
               "period": [p[0].isoformat(), p[1].isoformat()]}
        try:
            steps.append(compile_query(m, parse(m, req), tables, each, rollups))
        except QueryError as e:
            return None, Plan(level, ent, f"the measure by {ent} is refused ({e})")
        if (unlinked := next((n for n in steps[-1].notes if getattr(n, "code", None) == "NO_LINK"), None)) is not None:
            return None, Plan(level, ent, f"no link to {ent}: {unlinked}")
    guard: exp.Expr | None = None
    if limit is not None:
        guard = t.and_(*(t.compare(t.paren(t.select([t.agg("count")], t.subquery(t.piece(sql), "g"))), "<=", t.lit(limit + 1)) for sql in answers))
    whole = _sql_t(steps, len(dims), by.index(ent), cap(limit), guard)
    bare = whole if guard is None else _sql_t(steps, len(dims), by.index(ent), cap(limit))
    return (whole, bare), Plan(level, ent, None)


def cap(limit: int | None) -> int:
    """The most groups (both periods together) whose moments are read."""
    return MAX_GROUPS if limit is None else min(MAX_GROUPS, 2 * (limit + 1))


def _sql_t(steps: Sequence[Compiled], w: int, at: int, most: int, guard: Piece | None = None) -> exp.Expr:
    """The moments' rows: (2, the x group's keys, empty values and flag, the y group's keys, the 16 moments, the x
    group's sums over the entities it shares with y); a group's own sums are on its row with itself."""
    def double(v: str) -> exp.Expr:
        return t.cast(t.qcol(v, "s"), "DOUBLE")

    def keys() -> list[exp.Column]:
        return [t.col(f"__k{j}") for j in range(w)]

    parts: list[exp.Expr] = []
    for n, c in enumerate(steps):
        cols: list[exp.Expr] = [t.alias(t.lit(n), "__p"), *(t.alias(t.col(c.keys[j], "s"), f"__k{j}") for j in range(w)),
                                t.alias(t.col(c.keys[at], "s"), "__e"),
                                *(t.alias(double(v), f"__{x}") for x, v in zip("ab", c.columns[len(c.keys):len(c.keys) + 2]))]
        parts.append(t.select(cols, t.subquery(t.piece(c.sql), "s")))
    comps = [t.alias(t.agg("sum", t.case([(t.compare(t.col("__p"), "=", t.lit(p)), t.func("coalesce", t.col(f"__{x}"), t.lit(0)))], t.lit(0))),
                      f"__x{2 * p + j}") for p in (0, 1) for j, x in enumerate("ab")]
    e = t.select([*keys(), t.col("__e"), *comps], t.subquery(t.union_all(parts), "u"), where=guard,
                 group_by=[*keys(), t.col("__e")])

    def pair() -> list[exp.Expr]:
        return [*(t.alias(t.col(f"__k{j}", "x"), f"__k{j}") for j in range(w)),
                *(t.alias(t.col(f"__k{j}", "y"), f"__l{j}") for j in range(w)),
                *(t.alias(t.times(t.col(f"__x{c}", "x"), t.col(f"__x{d}", "y")), f"__m{c * C + d}") for c in range(C) for d in range(C)),
                *(t.alias(t.col(f"__x{c}", "x"), f"__m{MOMENTS + c}") for c in range(C))]

    # the entities' rows, none when there are too many groups: an entity in n groups gives n^2 rows (a user who saw a
    # thousand brands), and such a split is refused or gets no interval anyway
    def few() -> exp.Expr:
        def distinct() -> exp.Select:
            return t.select([*(t.col(f"__k{j}") for j in range(w))], t.qtable("__ne"), distinct=True)
        return t.compare(t.paren(t.select([t.agg("count")], t.subquery(distinct(), "d"))), "<=", t.lit(most))

    def side(alias: str, only_none: bool = False) -> exp.Subquery:
        where = t.and_(t.is_null(t.col("__e")), few()) if only_none else few()
        return t.subquery(t.select([t.star()], t.qtable("__ne"), where=where), alias)

    part1 = t.select(pair(), side("x"), joins=[t.join(side("y"), t.compare(t.col("__e", "x"), "=", t.col("__e", "y")), "JOIN")])
    part2 = t.select(pair(), side("x", only_none=True), joins=[t.join(side("y", only_none=True), how="CROSS")])
    joined = t.union_all([part1, part2])
    out: list[exp.Expr] = [t.alias(t.lit(2), "__step"), *keys(), *(t.alias(t.cast(exp.Null(), "DOUBLE"), f"__v{j}") for j in range(3)),
                           t.alias(t.cast(exp.Null(), "BOOLEAN"), "__f0"), *(t.col(f"__l{j}") for j in range(w)),
                           *(t.alias(t.agg("sum", t.col(f"__m{j}")), f"__n{j}") for j in range(MOMENTS + C))]
    body = t.select(out, t.subquery(joined, "t"), group_by=[*keys(), *(t.col(f"__l{j}") for j in range(w))])
    return t.select([t.star()], t.qsubquery(t.with_(body, t.qcte("__ne", e)), "__noise"))


def padding_t(keys: Sequence[str]) -> list[exp.Expr]:
    """The columns the answer `s` of a period adds in a stack with the moments' rows: the y keys and the moments, empty.
    An empty key is NULLIF(key, key), of the key's type, which only the database knows: two untyped NULLs stacked are text
    on PostgreSQL, and a third part whose key is a number or a date does not match them."""
    return [*(t.alias(t.func("nullif", t.col(k, "s"), t.col(k, "s")), f"__l{j}") for j, k in enumerate(keys)),
            *(t.alias(t.cast(exp.Null(), "DOUBLE"), f"__n{j}") for j in range(MOMENTS + C))]


def read(rows: Sequence[Sequence[Any]], w: int) -> dict[tuple[Any, Any], list[float]]:
    """The moments' rows: (x group, y group) -> the 16 moments and the x group's 4 sums (a group's key: its value, or a
    pair's tuple)."""
    out: dict[tuple[Any, Any], list[float]] = {}
    for r in rows:
        if int(r[0]) != PAIRS:
            continue
        x = r[1] if w == 1 else tuple(r[1:1 + w])
        y = r[5 + w] if w == 1 else tuple(r[5 + w:5 + 2 * w])
        out[(x, y)] = [float(v or 0) for v in r[5 + 2 * w:5 + 2 * w + MOMENTS + C]]
    return out


def measure(level: float, keys: Sequence[Any], sides: Sequence[Side], parts: Sequence[Parts], k: int,
            moments: dict[tuple[Any, Any], list[float]], most: int = MAX_GROUPS) -> Noise:
    """The half-widths of every part, lift and total of a split, from its groups' numbers and the moments read."""
    index = {key: n for n, key in enumerate(keys)}
    pairs: dict[tuple[int, int], list[float]] = {}
    for (x, y), v in moments.items():
        if x in index and y in index:
            pairs[(index[x], index[y])] = v[:MOMENTS]
    if len(keys) > most:
        return Noise(level, f"{len(keys)} groups, more than {most}: the entities' cross moments are not read")
    if (why := _adds(keys, sides, moments)) is not None:
        return Noise(level, why)
    z = level_z(level)
    g = len(keys)
    values = [[float(s.a[0]), float(s.b[0]), float(s.a[1]), float(s.b[1])] for s in sides]
    whole = [sum(v[c] for v in values) for c in range(C)]
    first: list[Any] = [_parts(values[n], whole, k) for n in range(g)]     # Parts of Duals
    both = {n for n, p in enumerate(parts) if p.both and p.parts is not None}
    weights = sum((first[n].weight for n in sorted(both)), _dual(0.0))
    rates = sum((_rate(first[n], k) for n in sorted(both)), _dual(0.0))
    directions = [[[1.0 if d == c else 0.0 for d in range(C)] for _ in range(g)] for c in range(C)]
    directions += [_dense([first[n].weight if n in both else None for n in range(g)]), _dense([_rate(first[n], k) if n in both else None for n in range(g)])]
    m = _Moments(g, pairs, directions)
    out_parts: list[tuple[float, ...] | None] = []
    lifts: list[float | None] = []
    for n, p in enumerate(first):
        if p.parts is None:
            out_parts.append(None)
            lifts.append(None)
            continue
        out_parts.append(tuple(z * m.root(n, x) for x in (*p.parts, p.part)))
        lift = lift_of(p.parts[k - 1], p.weight, _var(weights.v, 2 * C), _var(rates.v, 2 * C + 1)) if n in both else None
        lifts.append(None if lift is None else z * m.root(n, lift))
    totals = [z * math.sqrt(max(0.0, m.dense(_dense([None if p.parts is None else p.parts[j] for p in first])))) for j in range(k)]
    totals.append(z * math.sqrt(max(0.0, m.form(None, _change(whole, k)))))
    return Noise(level, None, tuple(out_parts), tuple(lifts), tuple(totals))


def _adds(keys: Sequence[Any], sides: Sequence[Side], moments: dict[tuple[Any, Any], list[float]]) -> str | None:
    """Why the entities' totals are not the groups' numbers; None when they are."""
    for key, s in zip(keys, sides):
        got = moments.get((key, key), [0.0] * (MOMENTS + C))[MOMENTS:]
        for c, want in enumerate((s.a[0], s.b[0], s.a[1], s.b[1])):
            scale = max(abs(float(want)), abs(got[c]))
            if abs(got[c] - float(want)) > float(TOLERANCE) * scale * 1000:
                return (f"the entities' totals of {_shown(key)} add up to {got[c]:,.6g}, the group's {'ab'[c % 2]} is {float(want):,.6g} in "
                        f"{('the period compared with', '`period`')[c // 2]}: a row counted in several entities, or none")
    return None


def _shown(key: Any) -> str:
    if isinstance(key, tuple):
        return "(" + ", ".join(_shown(k) for k in key) + ")"
    return "(empty)" if key is None else str(key)


class Dual:
    """A number with its derivatives by SLOTS variables (forward-mode automatic differentiation), adding, multiplying,
    dividing and comparing as the Fractions of change_math do."""
    __slots__ = ("d", "v")

    def __init__(self, v: float, d: tuple[float, ...]) -> None:
        self.v = v
        self.d = d

    def __add__(self, o: Any) -> Dual:
        if isinstance(o, Dual):
            return Dual(self.v + o.v, tuple(x + y for x, y in zip(self.d, o.d)))
        return Dual(self.v + float(o), self.d)

    __radd__ = __add__

    def __neg__(self) -> Dual:
        return Dual(-self.v, tuple(-x for x in self.d))

    def __sub__(self, o: Any) -> Dual:
        return self.__add__(-o)

    def __rsub__(self, o: Any) -> Dual:
        return self.__neg__().__add__(o)

    def __mul__(self, o: Any) -> Dual:
        if isinstance(o, Dual):
            return Dual(self.v * o.v, tuple(self.v * y + o.v * x for x, y in zip(self.d, o.d)))
        f = float(o)
        return Dual(self.v * f, tuple(x * f for x in self.d))

    __rmul__ = __mul__

    def __truediv__(self, o: Any) -> Dual:
        if isinstance(o, Dual):
            return Dual(self.v / o.v, tuple((x * o.v - self.v * y) / (o.v * o.v) for x, y in zip(self.d, o.d)))
        f = float(o)
        return Dual(self.v / f, tuple(x / f for x in self.d))

    def __rtruediv__(self, o: Any) -> Dual:
        f = float(o)
        return Dual(f / self.v, tuple(-f * x / (self.v * self.v) for x in self.d))

    def __bool__(self) -> bool:
        return self.v != 0

    def __float__(self) -> float:
        return self.v

    def __lt__(self, o: Any) -> bool:
        return self.v < float(o)

    def __gt__(self, o: Any) -> bool:
        return self.v > float(o)

    def __le__(self, o: Any) -> bool:
        return self.v <= float(o)

    def __ge__(self, o: Any) -> bool:
        return self.v >= float(o)


def _dual(v: float) -> Dual:
    return Dual(v, (0.0,) * SLOTS)


def _var(v: float, slot: int) -> Dual:
    return Dual(v, tuple(1.0 if j == slot else 0.0 for j in range(SLOTS)))


def _parts(own: Sequence[float], whole: Sequence[float], k: int) -> Parts:
    """A group's parts as numbers with derivatives: by its four components (slots 0 to 3) and the whole's (4 to 7)."""
    loc = [_var(x, j) for j, x in enumerate(own)]
    glob = [_var(x, C + j) for j, x in enumerate(whole)]
    side = Side((None, None), cast(Any, (loc[0], loc[2])), cast(Any, (loc[1], loc[3])))
    return group_parts(side, cast(Any, (glob[0], glob[2])), cast(Any, (glob[1], glob[3])), k)


def _rate(p: Parts, k: int) -> Any:
    return cast(Any, p.parts)[k - 1]


def _change(whole: Sequence[float], k: int) -> Dual:
    glob = [_var(x, C + j) for j, x in enumerate(whole)]
    return glob[2] / glob[3] - glob[0] / glob[1] if k == 2 else glob[2] - glob[0]


def _dense(values: Sequence[Any]) -> list[list[float]]:
    """The gradient by every group's four components of the sum of numbers given per group (None: left out): each
    one's derivatives by its own four, and its derivatives by the whole's four spread over every group's."""
    out = [[0.0] * C for _ in values]
    spread = [0.0] * C
    for n, x in enumerate(values):
        if x is not None:
            for c in range(C):
                out[n][c] += x.d[c]
                spread[c] += x.d[C + c]
    return [[row[c] + spread[c] for c in range(C)] for row in out]


class _Moments:
    """The cross moments of the groups' components, and the quadratic forms of the gradients: a group's number is its
    own four derivatives plus a few directions shared by every group (the whole's four components, the weights' and
    the rate parts' sums), so M times each direction is computed once."""

    def __init__(self, g: int, pairs: dict[tuple[int, int], list[float]], directions: list[list[list[float]]]) -> None:
        self.g, self.pairs, self.directions = g, pairs, directions
        self.u = [self._times(dk) for dk in directions]
        self.q = [[sum(dk[n][c] * ul[n][c] for n in range(g) for c in range(C)) for ul in self.u] for dk in directions]

    def _times(self, vec: list[list[float]]) -> list[list[float]]:
        out = [[0.0] * C for _ in range(self.g)]
        for (x, y), mo in self.pairs.items():
            for c in range(C):
                out[x][c] += sum(mo[c * C + d] * vec[y][d] for d in range(C))
        return out

    def form(self, n: int | None, f: Dual) -> float:
        """V of a number of group n (its slots: its own four, the whole's four, the weights' and rate parts' sums)."""
        alpha = [*f.d[C:2 * C], f.d[2 * C], f.d[2 * C + 1]]
        v = sum(alpha[i] * alpha[j] * self.q[i][j] for i in range(len(alpha)) for j in range(len(alpha)) if alpha[i] and alpha[j])
        if n is not None:
            own = f.d[:C]
            mo = self.pairs.get((n, n), [0.0] * MOMENTS)
            v += sum(own[c] * own[d] * mo[c * C + d] for c in range(C) for d in range(C))
            v += 2 * sum(alpha[i] * sum(own[c] * self.u[i][n][c] for c in range(C)) for i in range(len(alpha)) if alpha[i])
        return v

    def root(self, n: int, f: Dual) -> float:
        return math.sqrt(max(0.0, self.form(n, f)))

    def dense(self, vec: list[list[float]]) -> float:
        """V of a number whose gradient is given in full."""
        return sum(vec[x][c] * mo[c * C + d] * vec[y][d] for (x, y), mo in self.pairs.items() for c in range(C) for d in range(C))
