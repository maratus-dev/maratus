"""The time between two moments in the SQL of a model (SEMANTICS section 15, docs/design/row-zones.md): a column whose zone the engine knows (of `zoned`, or on
a clock of its own, row_zones.py) is read as its clock on the wall, but two of them are subtracted and compared as instants, as PostgreSQL subtracts `timestamptz`.
A moment is such a column alone, some time before or after one, the first or the greater of several, a branch of a CASE of them, and a value of the
previous or the next row that is one. What is written another way is read by the clocks, and named, so that the answer can say so (`by_clocks`)."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from sqlglot import exp

from ..formula import READ, _parse, fill, placeholders
from .pair import THIS
from .row_zones import IN_UTC, RowZone

FINE = frozenset(w for u in ("hour", "minute", "second", "millisecond", "microsecond") for w in (u, f"{u}s"))
COMPARED = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ)
EPOCHS = ("epoch", "epoch_ms", "epoch_us", "epoch_ns")


@dataclass(frozen=True, slots=True)
class Moment:
    """SQL of a fact's date, time or end that is a moment by its form (model/moments.py)."""
    wall: str                                       # as the fact holds it: what the clock of the zone shows
    utc: str                                        # as its wall clock in UTC
    raw: str                                        # as the model writes it, over the instants themselves


@dataclass(frozen=True, slots=True)
class Clocks:
    """The columns of a table that are moments, for whoever reads SQL over it."""
    table: str
    own: tuple[RowZone, ...]            # on clocks of their own
    zoned: frozenset[str]               # instants read in the zone `zone`
    zone: str                           # of the model, or of the request
    beside: Mapping[str, str]           # a value of the previous or the next row that is a moment -> its SQL
    in_utc: Callable[[str], str]        # SQL of a column of `zoned` as its wall clock in UTC
    wall_in_utc: Callable[[str, str, bool], str]     # SQL of a wall clock (SQL, zone, whether the zone is SQL of the row) as the wall clock in UTC
    moments: frozenset[str] = frozenset()   # {dimensions} whose value is the clock of a moment
    faces: frozenset[str] = frozenset()     # columns that hold such a clock, their instant lost (of a table of groups, of rows on clocks of their own)
    taken: set[str] = field(default_factory=set)       # the values of `beside` read as moments: the fact needs their instants

    @property
    def names(self) -> frozenset[str]:
        return frozenset({z.column for z in self.own} | self.zoned | set(self.beside))


    def is_moment(self, text: str) -> bool:
        """Whether SQL over the table is a moment by its form."""
        return not placeholders(text) and _Reader(self, {}).moment(_parse(text))

    def is_face(self, text: str) -> bool:
        """Whether SQL over the table gives what the clock of a moment shows: a moment, or a column that holds one's."""
        return self.is_moment(text) or text in self.faces

    def instant_of(self, text: str) -> str:
        """SQL that is a moment as its wall clock in UTC."""
        return _Reader(self, {}).utc(_parse(text)).sql(dialect=READ)


def moment_values(c: Clocks, facts: Iterable[Iterable[tuple[str, str]]]) -> dict[str, str]:
    """Of the values (a name, its SQL) that the rows of each fact on a table have of the rows beside them, those that are moments; not a name another fact gives
    to something else, as SQL over the table does not say whose it reads."""
    found: dict[str, list[str]] = {}
    for refs in facts:
        for n, e in refs:
            found.setdefault(n, []).append(e)
    return {n: es[0] for n, es in found.items() if all(map(c.is_moment, es))}


def by_moments(text: str, c: Clocks) -> tuple[str, str | None]:
    """The text with the time between two moments, and their order, taken of instants, and the columns on clocks of their own as those show them;
    and the first form in it that takes the time between two moments by the clocks on the wall, None without one."""
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
    if not text or c.names.isdisjoint(words) and c.moments.isdisjoint(words) and c.faces.isdisjoint(words):
        return text, None
    marks: dict[str, str] = {}

    def mark(d: str) -> str:
        marks[f"zph__{len(marks)}"] = d
        return f"zph__{len(marks) - 1}"
    reader = _Reader(c, marks)
    tree = _parse(fill(text, mark) if placeholders(text) else text)
    out = reader.walk(tree).transform(reader.local).sql(dialect=READ)
    return _put_back(out, marks), None if reader.left is None else _put_back(reader.left, marks)


def _put_back(text: str, marks: Mapping[str, str]) -> str:
    for k, d in marks.items():
        text = re.sub(rf"\b{k}\b", "{" + d + "}", text)
    return text


class _Reader:
    def __init__(self, clocks: Clocks, marks: Mapping[str, str]):
        self.c, self.marks = clocks, marks
        self.own = {z.column: z for z in clocks.own}
        self.left: str | None = None
        self.epochs = 0                   # calls of epoch() on a moment that no subtraction pairs

    def column(self, x: exp.Expr) -> str | None:
        return x.name if isinstance(x, exp.Column) and x.table in ("", THIS, self.c.table) and x.name in self.c.names else None

    def zone(self, x: exp.Expr) -> tuple[str, bool] | None:
        """The zone of the clock a moment is read by, (its SQL or name, whether SQL); None where the columns of it have not one."""
        found = {(self.own[n].zone_name, True) if n in self.own else (self.c.zone, False) for y in x.find_all(exp.Column) if (n := self.column(y)) is not None and n not in self.c.beside}
        beside = any(self.column(y) in self.c.beside for y in x.find_all(exp.Column))
        return next(iter(found)) if len(found) == 1 and not beside else None

    def moment(self, x: exp.Expr | None) -> bool:
        match x:
            case exp.Column():
                return self.column(x) is not None
            case exp.Paren():
                return self.moment(x.this)
            case exp.Cast():
                return x.to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ, exp.DType.TIMESTAMPTZ) and self.moment(x.this)
            case exp.Add() | exp.Sub():
                length = _length(x.expression)
                return self.moment(x.this) and (length == "fine" or length == "days" and self.zone(x) is not None)
            case exp.Coalesce() | exp.Least() | exp.Greatest():
                return all(map(self.moment, (x.this, *x.expressions)))
            case exp.Case() if x.this is None:
                values = [i.args["true"] for i in x.args["ifs"]] + ([x.args["default"]] if x.args.get("default") is not None else [])
                return any(map(self.moment, values)) and all(isinstance(v, exp.Null) or self.moment(v) for v in values)
            case _:
                return False

    def utc(self, x: exp.Expr) -> exp.Expr:
        """A moment as its wall clock in UTC."""
        match x:
            case exp.Column():
                name, table = str(self.column(x)), x.args.get("table")
                if name in self.c.beside:
                    self.c.taken.add(name)
                if name in self.c.beside or name in self.own:
                    return exp.column(f"{IN_UTC}{name}", table=table)
                return _parse(self.c.in_utc(x.sql(dialect=READ)))
            case exp.Paren():
                return exp.paren(self.utc(x.this))
            case exp.Cast():
                return exp.cast(self.utc(x.this), "TIMESTAMP")
            case exp.Add() | exp.Sub() if _length(x.expression) == "days":      # a day is one of the calendar: the same time by the clock of the place
                zone = self.zone(x)
                assert zone is not None
                return _parse(self.c.wall_in_utc(x.transform(self.local).sql(dialect=READ), *zone))
            case exp.Add() | exp.Sub():
                return type(x)(this=self.utc(x.this), expression=x.expression.copy())
            case exp.Coalesce() | exp.Least() | exp.Greatest():
                out = x.copy()
                out.set("this", self.utc(x.this))
                out.set("expressions", [self.utc(y) for y in x.expressions])
                return out
            case exp.Case():
                default = x.args.get("default")
                return exp.Case(ifs=[exp.If(this=self.walk(i.this.copy()), true=self.branch(i.args["true"])) for i in x.args["ifs"]],
                                default=None if default is None else self.branch(default))
            case _:
                raise AssertionError(x)

    def branch(self, x: exp.Expr) -> exp.Expr:
        return x.copy() if isinstance(x, exp.Null) else self.utc(x)

    def epoch(self, x: exp.Expr) -> exp.Expr | None:
        """The moment whose seconds since 1970 a call gives; None for anything else."""
        while isinstance(x, exp.Paren):
            x = x.this
        match x:
            case exp.TimeToUnix() | exp.UnixToTime():
                of = x.this
            case exp.Extract() if x.this.name.lower() == "epoch":
                of = x.expression
            case exp.Anonymous() if x.name.lower() in EPOCHS and len(x.expressions) == 1:
                of = x.expressions[0]
            case exp.Anonymous() if x.name.lower() in ("date_part", "datepart") and len(x.expressions) == 2 and x.expressions[0].name.lower() == "epoch":
                of = x.expressions[1]
            case _:
                return None
        return of if self.moment(of) else None

    def walk(self, n: exp.Expr) -> exp.Expr:
        """The tree (changed in place) with every pair of moments in UTC."""
        if isinstance(n, exp.Between) and self.moment(n.this) and self.moment(n.args["low"]) and self.moment(n.args["high"]):
            n = exp.paren(exp.and_(exp.GTE(this=n.this.copy(), expression=n.args["low"]), exp.LTE(this=n.this.copy(), expression=n.args["high"])))
        fine = isinstance(n, exp.DateDiff) and str(n.args.get("unit") or "").lower() in FINE
        if isinstance(n, (*COMPARED, exp.Sub)) or fine:
            a, b = n.this, n.expression
            if self.moment(a) and self.moment(b):
                n.set("this", self.utc(a))
                n.set("expression", self.utc(b))
                return n
            if isinstance(n, exp.Sub) and (x := self.epoch(a)) is not None and (y := self.epoch(b)) is not None:
                x.replace(self.utc(x))
                y.replace(self.utc(y))
                return n
            if not isinstance(n, COMPARED) and (self.face(a) and self.timed(b) or self.face(b) and self.timed(a)):
                self.left = self.left or n.sql(dialect=READ)
        elif isinstance(n, exp.Anonymous) and n.name.lower() in ("date_sub", "datesub") and len(n.expressions) == 3 and n.expressions[0].name.lower() in FINE:
            unit, a, b = n.expressions
            if self.moment(a) and self.moment(b):
                n.set("expressions", [unit, self.utc(a), self.utc(b)])
                return n
            if self.face(a) and self.timed(b) or self.face(b) and self.timed(a):
                self.left = self.left or n.sql(dialect=READ)
        elif isinstance(n, exp.Anonymous) and n.name.lower() == "age" and len(n.expressions) == 2 and all(map(self.timed, n.expressions)):
            self.left = self.left or n.sql(dialect=READ)
        elif self.epoch(n) is not None:
            self.epochs += 1
            if self.epochs > 1:
                self.left = self.left or n.sql(dialect=READ)
        for key, value in list(n.args.items()):
            if isinstance(value, exp.Expr):
                n.set(key, self.walk(value))
            elif isinstance(value, list):
                n.set(key, [self.walk(x) if isinstance(x, exp.Expr) else x for x in value])
        return n

    def timed(self, x: exp.Expr) -> bool:
        """Whether SQL reads a moment, a {dimension} whose value is one too."""
        return any(self.column(y) is not None or self.shown(y) for y in x.find_all(exp.Column))

    def shown(self, x: exp.Expr) -> bool:
        """A {dimension} or a column that holds what the clock of a moment shows."""
        return isinstance(x, exp.Column) and (self.marks.get(x.name, "") in self.c.moments or x.name in self.c.faces and x.table in ("", self.c.table))

    def face(self, x: exp.Expr) -> bool:
        return self.moment(x) or self.shown(x)

    def local(self, n: exp.Expr) -> exp.Expr:
        name = self.column(n)
        return exp.column(self.own[name].local_name, table=n.args.get("table")) if name in self.own else n


def _length(x: exp.Expr) -> str | None:
    """What a length of time is made of: `fine`, hours or less, which pass alike everywhere; `days` or longer, of the calendar; None: no length of time."""
    match x:
        case exp.Interval():
            unit = (x.unit.name if x.unit is not None else "").lower()
            return "fine" if unit in FINE else "days" if unit else None
        case exp.ToDays():
            return "days"
        case exp.Paren():
            return _length(x.this)
        case exp.Mul():
            return _length(x.this) or _length(x.expression)
        case exp.Anonymous() if x.name.lower().startswith("to_"):
            return "fine" if x.name.lower()[3:] in FINE else "days"
        case _:
            return None


