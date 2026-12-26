"""A fact whose table holds rows of several kinds: totals beside the rows they are totals of (`stored_totals`), rows of different measures or
levels (`needs_one`): which of them an instance reads (docs/design/stored-totals.md)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlglot import exp

from .. import sqltree as t
from ..allowed import Allowed
from ..errors import Conflict
from ..filter_tree import FilterTree
from ..formula import AS_OF
from ..model import ENTITY, Fact
from ..model.facts import StoredTotal
from ..model.total_rows import is_column, tells
from ..resolve import Inst, _show
from .conditions import filled_t
from .core import _Core

DIM = "__d_"                    # a dimension's value in a condition's text, as the fact's rows name it


@dataclass(frozen=True, slots=True)
class KindRead:
    """Which rows of a column with stored totals an instance reads: a total, the parts, or each value on a row of its own."""
    of: StoredTotal
    read: Literal["total", "parts", "each"]
    value: str | int | float | bool | None = None       # the total read
    asked: bool = False                                 # the conditions keep these rows already
    keyed: bool = False                                 # broken down by the column: a total row chooses again


@dataclass(slots=True)
class _Named:
    """What the conditions of an instance say of a column: the values they list (all of the lists hold), whether another condition reads the
    column, and a total named where no list of values is (`x = 'Total' OR ...`)."""
    totals: frozenset[str]
    listed: frozenset[str] | None = None
    other: bool = False
    hidden: bool = False

    def list(self, values: tuple[object, ...]) -> None:
        texts = frozenset(map(str, values))
        self.listed = texts if self.listed is None else self.listed & texts


class _TotalRows(_Core):
    """The rows of one kind an instance reads."""

    def kinds_read(self, i: Inst) -> list[KindRead]:
        """Per column of `stored_totals`, what the instance reads. By the column (or a dimension told by it), or under a condition on it, the parts;
        where the conditions list one total and nothing else, that total; else what the model reads by default. Refused: a total and
        something it holds added up, and several values of a column of `needs_one`."""
        if self.nest(i) or i in self.rolled or not ((f := self.fact(i)).stored_totals or f.needs_one):
            return []
        for column in f.needs_one:
            self._one_kind(i, f, column)
        return [self._kind_read(i, f, x) for x in f.stored_totals]

    def _kind_read(self, i: Inst, f: Fact, x: StoredTotal) -> KindRead:
        said = self._said_of(i, f, x.column, frozenset(map(str, x.values)))
        keys = self._keys_of(i, f, x.column)
        named = [v for v in x.values if said.listed is not None and str(v) in said.listed]
        if len(named) == 1 and said.listed == frozenset({str(named[0])}):
            return KindRead(x, "total", named[0], asked=True, keyed=bool(keys))
        if named or (said.hidden and said.listed is None):
            if any(is_column(self.m, f, d, x.column) for d in keys):        # each value on its own row
                return KindRead(x, "each", asked=True, keyed=True)
            raise Conflict(f"{_show(i)}: the conditions on {x.column} name {_quoted(named or x.values)}, a total stored among the rows of {f.name} (`stored_totals`), beside "
                           f"values it holds already: their sum would count them twice. Keep the total alone or leave it out{self._by_it(f, x.column)}")
        if said.listed is not None:
            return KindRead(x, "parts", asked=True, keyed=bool(keys))
        if keys or said.other or x.default == "parts":
            return KindRead(x, "parts", keyed=bool(keys))
        return KindRead(x, "total", x.values[0])

    def _one_kind(self, i: Inst, f: Fact, column: str) -> None:
        said = self._said_of(i, f, column, frozenset())
        if (said.listed is not None and len(said.listed) <= 1) or any(is_column(self.m, f, d, column) for d in self._keys_of(i, f, column)):
            return
        shown = next((d for d in self.m.dimensions if is_column(self.m, f, d, column)), None)
        how = (f'keep one value of it ("filters": {{"{shown}": [...]}}){self._by_it(f, column)}, without total rows over it' if shown
               else f"declare a dimension on it ({{table: {f.table}, expr: {column}}}) and filter by one of its values")
        raise Conflict(f"{_show(i)}: the rows of {f.name} are of several kinds, told apart by {column} (the model's needs_one), and are not added up over it: {how}")

    def _by_it(self, f: Fact, column: str) -> str:
        shown = next((d for d in self.m.dimensions if is_column(self.m, f, d, column)), None)
        return f", or break down by {shown}" if shown else ""

    def _keys_of(self, i: Inst, f: Fact, column: str) -> list[str]:
        """The keys whose groups the instance is counted in that the column tells: of the breakdown, a nested measure's `per`, a ranking's."""
        keys = [self.by[j].name for j in self.kept(i) if self.by[j].kind == "dimension"]
        keys += [i.per[2]] if i.per and i.per[2] != ENTITY else []
        return [d for d in dict.fromkeys([*keys, *sorted(self.rank_per.get(i, ()))]) if tells(self.m, f, d, {column.lower()})]

    def _said_of(self, i: Inst, f: Fact, column: str, totals: frozenset[str]) -> _Named:
        out, x = _Named(totals), self.m.measures[i.measure]
        mods = [self.m.modifiers[name] for name in i.filters]
        for d, a in (*self.filters(i), *(pair for mod in mods for pair in mod.filters)):
            self._filtered(out, f, column, d, a)
        for _, w in self.filter_trees(i):
            if w.match is not None:
                self._filtered(out, f, column, *w.match)
            else:
                self._branches(out, f, column, w)
        if i.trim and (per := self.m.modifiers[i.trim[0]].per) and tells(self.m, f, per, {column.lower()}):       # the rows of outlying values are left out
            out.other = True
        for text in (x.where, *(mod.where for mod in mods)):
            if text:
                tree = filled_t(text, lambda d: self.known_t(f) if d == AS_OF else t.col(DIM + d))
                for part in (tree.flatten() if isinstance(tree, exp.And) else [tree]):
                    self._condition(out, f, column, part)
        if x.expr:
            self._condition(out, f, column, filled_t(x.expr, lambda d: self.known_t(f) if d == AS_OF else t.col(DIM + d)), value=True)
        return out

    def _filtered(self, out: _Named, f: Fact, column: str, d: str, a: Allowed) -> None:
        if a.one_of is not None and is_column(self.m, f, d, column):
            out.list(a.one_of)
        elif tells(self.m, f, d, {column.lower()}):
            out.other = True

    def _branches(self, out: _Named, f: Fact, column: str, w: FilterTree) -> None:
        """A condition of `or`: it reads the column, and may name a total in one branch."""
        if w.match is None:
            for part in w.parts:
                self._branches(out, f, column, part)
        elif tells(self.m, f, w.match[0], {column.lower()}):
            out.other = True
            out.hidden |= bool(out.totals & set(map(str, w.match[1].one_of or ())))

    def _condition(self, out: _Named, f: Fact, column: str, part: exp.Expr, value: bool = False) -> None:
        """A part of a condition in SQL (joined to the others by AND), or a measure's value (`value`), which chooses no rows by itself."""
        read = [c for c in part.find_all(exp.Column) if self._reads(f, column, c)]
        if not read:
            return
        x = part.unnest()
        if not value and (values := _values_of(x, lambda c: self._reads(f, column, c, itself=True))) is not None:
            out.list(values)
            return
        out.other = True
        excludes = isinstance(x, exp.NEQ) or (isinstance(x, exp.Not) and isinstance(x.this.unnest(), (exp.In, exp.EQ)))
        out.hidden |= not excludes and bool(out.totals & {str(v.this) for v in part.find_all(exp.Literal, exp.Boolean)})

    def _reads(self, f: Fact, column: str, c: exp.Column, itself: bool = False) -> bool:
        if c.name.startswith(DIM):
            d = c.name.removeprefix(DIM)
            return is_column(self.m, f, d, column) if itself else tells(self.m, f, d, {column.lower()})
        return c.table in ("", f.table) and c.name.lower() == column.lower()

    def kind_columns(self, i: Inst) -> list[str]:
        """The columns of the fact's rows the instance reads to choose their kind."""
        return [r.of.column for r in self.kinds_read(i) if not r.asked]

    def kind_conds_t(self, i: Inst) -> list[exp.Expr]:
        """The conditions that keep the rows of one kind: a total's, or all but the totals' (a row without a value of the column is a part)."""
        out: list[exp.Expr] = []
        for r in self.kinds_read(i):
            if r.asked:
                continue
            allowed = Allowed(one_of=(r.value,)) if r.read == "total" else Allowed(none_of=r.of.values)
            cond = allowed.sql_t(t.column(r.of.column), self.d)
            if r.read == "total" and self.dormant_markers(self.fact(i)):         # a row made for a dormant entity is of no kind
                cond = t.paren(t.or_(cond, t.is_null(t.column(r.of.column))))
            out.append(cond)
        return out


def _values_of(x: exp.Expr, itself: object) -> tuple[object, ...] | None:
    """The values a condition `column = 'x'` or `column IN ('x', 'y')` lists; None for any other condition."""
    assert callable(itself)
    if isinstance(x, exp.EQ):
        for column, value in ((x.this, x.expression), (x.expression, x.this)):
            if isinstance(column, exp.Column) and itself(column) and isinstance(value, (exp.Literal, exp.Boolean)):
                return (value.this,)
    if isinstance(x, exp.In) and isinstance(x.this, exp.Column) and itself(x.this) and x.expressions and all(isinstance(v, (exp.Literal, exp.Boolean)) for v in x.expressions):
        return tuple(v.this for v in x.expressions)
    return None


def _quoted(values: list[str | int | float | bool] | tuple[str | int | float | bool, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)
