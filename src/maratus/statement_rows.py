"""The rows of the answer: the keys the parts have, each part's values for them (g), the periods and cells a fill adds, the values of the
parts broken down by fewer keys (h), and the entities a table by entity leaves out. Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlglot import exp

from . import sqltree as t
from .builder.coverage import covered_rows
from .builder.strata import across_strata
from .errors import Conflict
from .model import Fact
from .notes import Note
from .request import ADDED, OTHER, TOTAL
from .resolve import Inst, _show
from .statement_ctes import _empty_key, _entity_left_out, _every_key, _left_out, never
from .statement_parts import Parts
from .statement_tail import carried, fill_gaps, part_value
from .statement_types import Lookup
from .totals import NotOneScan, _marks


@dataclass(slots=True)
class Rows:
    """The answer's rows as they are built: the CTE that holds them last, and its columns."""
    s: Parts
    off: list[Inst]                      # the instances without a value: empty in every row
    nested: set[Inst]                    # those counted by an inner statement
    scaling: bool                        # a sample's values are scaled back
    keys: list[str]                      # k0, k1 ..., and ko (1 in the row of the merged small groups), a level's marks
    final: str = "g"
    added: list[str] = field(default_factory=list)          # a feature spine's column, carried to the answer
    has_rows: bool = False
    lazy: set[Inst] = field(default_factory=set)            # measures that only give values to the rows, empty in a row fill adds after as_of

    def value(self, p: str, i: Inst, stacked: str | None = None, row: str | None = None) -> exp.Expr:
        s = self.s
        return part_value(s.model, s.b, s.insts, self.nested, self.scaling, p, i, stacked, row, self._other_stratum(i, stacked is not None))

    def _other_stratum(self, i: Inst, stacked: bool) -> exp.Expr | None:
        """How many rows the other stratum of a sample has beside the instance's own (samples kept `whole`); None of one without strata."""
        if not i.stratum:
            return None
        twin = across_strata(i)
        n = next((n for n, (_, members) in enumerate(self.s.parts) if twin in members), None)
        if n is not None and stacked:
            return t.agg("max", t.col(f"__h{n}", "s", quoted=False))
        p = self.s.parts[n].name if n is not None else next((k.name for k in self.s.lookups if twin in k.members), None)
        return None if p is None else t.col("__h", p, quoted=False)

    def named(self, x: exp.Expr, i: Inst) -> exp.Alias:
        return t.alias(x, self.s.insts[i])

    def columns(self, *groups: Iterable[Inst]) -> list[str]:
        """The instances' columns, as the builders name them."""
        return [f'"{self.s.insts[i]}"' for g in groups for i in g]

    @property
    def made(self) -> list[Inst]:
        """The instances whose parts make the rows."""
        return [i for _, members in self.s.parts for i in members]

    @property
    def looked(self) -> list[Inst]:
        """The instances whose parts only give values to the rows."""
        return [i for _, members, _ in self.s.lookups for i in members]

    def have(self) -> list[str]:
        """The columns of the rows: the keys, the values."""
        return [*self.keys, *self.added, *self.columns(self.made, self.off, self.looked)]

    # ---- g: the keys some part has, and each part's values for them

    def build(self) -> None:
        s, ks = self.s, self.keys
        b, parts, none = s.b, s.parts, [self.named(s.b.d.empty_t(), i) for i in self.off]
        if len(parts) == 1 and ks:                             # one part: its rows are the answer's rows
            p, members = parts[0]
            rows = t.select([*(t.column(k) for k in ks), *(self.named(self.value(p, i), i) for i in members), *none], t.table(p))
        elif parts and ks and b.d.stack_parts:                 # parts stacked and grouped: every part is read once
            rows = self._stacked(none)
        elif parts and ks:                                     # every key some part has, then each part's values for it
            s.ctes.append(t.cte("k", t.union([t.select([t.column(k) for k in ks], t.table(p)) for p, _ in parts])))
            joins = [t.join(t.table(p), self._same("k", p), "LEFT") for p, _ in parts]
            rows = t.select([*carried(ks, "k"), *(self.named(self.value(p, i, row="k"), i) for p, members in parts for i in members), *none],
                            t.table("k"), joins=joins)
        elif parts:                                            # no breakdown: every part is one row
            first, *others = (p for p, _ in parts)
            rows = t.select([*(self.named(self.value(p, i), i) for p, members in parts for i in members), *none], t.table(first),
                            joins=[t.join(t.table(p), how="CROSS") for p in others])
        else:                                                  # nothing to compute: no rows with a breakdown, one empty row without it
            # typed as with rows: the spine's keys are added to them, and the small groups (min_group) joined to rows by them
            typed = [t.alias(_empty_key(s.model, b, k), f"k{j}", quoted=False) for j, k in enumerate(b.by)] + ([t.alias(t.lit(0), "ko", quoted=False)] if s.merge else [])
            rows = t.select([*typed, *none] or [t.alias(t.lit(1), "__one", quoted=False)], where=never() if ks else None)
        s.ctes.append(t.cte("g", rows))

    def _same(self, a: str, p: str) -> exp.Expr:
        """The rows of two CTEs have the same keys."""
        ko = [t.compare(t.column("ko", a), "=", t.column("ko", p))] if self.s.merge else []
        return t.and_(*(x for x in [self.s.b.same_keys_t(a, p), *ko] if x is not None))

    def _stacked(self, none: list[exp.Alias]) -> exp.Select:
        s, ks = self.s, self.keys
        rows_of = [f"__h{n}" for n in range(len(s.parts))]  # each part's rows, under its own name
        columns = [(p, i) for p, members in s.parts for i in members]

        def null(c: str, quoted: bool = True) -> exp.Alias:
            return t.alias(t.lit(None), c, quoted=quoted)
        stack = t.union_all([
            t.select([*(t.column(k) for k in ks), *(self.named(t.col(s.insts[i], q), i) if q == p else null(s.insts[i]) for q, i in columns),
                      *(t.alias(t.column("__h", p), h, quoted=False) if m == n else null(h, quoted=False) for m, h in enumerate(rows_of))], t.table(p))
            for n, (p, _) in enumerate(s.parts)])
        values = [self.named(self.value("s", i, rows_of[n], "s"), i) for n, (_, members) in enumerate(s.parts) for i in members]
        return t.select([*carried(ks, "s"), *values, *none], t.subquery(stack, "s"), group_by=[t.column(k, "s") for k in ks])

    # ---- the rows fill adds

    def fill(self, project: bool) -> None:
        """The periods of `period` and the lived cells of a triangle that no measure has rows for."""
        s, b, q = self.s, self.s.b, self.s.q
        # the cells of a triangle are those one of the facts that make its rows has lived (by its own last day of data)
        # (a measure counted by an inner statement over several facts: by the earliest of theirs, as its values are)
        cells: list[Fact | None | tuple[Fact, ...]] = [tuple(b.facts_of(i)) or None for i in self.made if b.nest(i) or b.life_keys(i) or b.curve_axis in b.axis_keys(i)]
        if s.merge and q.fill and q.fill_values:
            raise Conflict(f"fill, min_group: a declared value of {', '.join(q.fill_values)} without rows is a small group, which the model's min_group merges: "
                           'ask with "min_group": false, or without the list in `fill`')
        filled = b.spine_t("g0", project, cells) if q.fill and q.by and not s.merge else None
        if filled:
            if s.one_scan:                                # the periods to fill are rows of the breakdown only
                raise NotOneScan
            self.lazy = fill_gaps(s.model, b, q, s.ctes, filled, self.keys, s.parts, dict.fromkeys(self.off), s.lookups, s.insts)
            self.added = [ADDED] if q.spine_keys else []
        self.has_rows = bool(s.parts) or bool(filled and filled[1])

    # ---- h: the values of the parts broken down by fewer keys

    def look_up(self, windowed: list[list[Inst]], framed: list[Inst], keyed: bool) -> None:
        """Each value of a part broken down by fewer keys goes to every row with its keys; first the parts read once the rows are known.
        `keyed`: a key every lookup by every key has is a row too (statement_ctes._every_key)."""
        s, b = self.s, self.s.b
        for members in [*windowed, *([i] for i in framed)]:
            p, js = s.name(), []
            if self.has_rows or not self.keys:    # no rows, no windows to read (and the empty keys of g have no type to add days to)
                js = s.nest(members[0], p, "g") if members[0] in framed else s.window(members, p)
            s.lookups.append(Lookup(p, members, js))
        if not s.lookups:
            return
        carry = [*self.keys, *self.added, *self.columns(self.made, self.off)]
        if self.keys and not self.has_rows:    # nothing to join (and the empty keys of g have no type to compare with)
            values = [self.named(b.d.empty_t(), i) for i in self.looked]
            if s.merge and s.parts:
                self._note_other()
            s.ctes.append(t.cte("h", t.select([*carried(carry, "g"), *values], t.table("g"))))
            self.final = "h"
            return
        keys_of = "g"           # the CTE the rows' keys are read from
        joins: list[exp.Join] = []
        if keyed and self.has_rows and (every := _every_key(b, self.keys, [p for p, _, js in s.lookups if len(js) == len(b.by)])):
            assert not self.lazy and not s.merge, "an inner statement neither fills nor merges"
            s.ctes.append(every)
            keys_of, joins = "ka", [t.join(t.table("g"), b.same_keys_t("ka", "g"), "LEFT")]
        joins += [t.join(t.table(p), b.same_keys_t(keys_of, p, js), "LEFT") if js else t.join(t.table(p), how="CROSS") for p, _, js in s.lookups]
        values = [self.named(self._looked(p, i, js, keys_of), i) for p, members, js in s.lookups for i in members]
        if s.merge and s.parts:
            self._note_other()
        s.ctes.append(t.cte("h", t.select([*(t.aliased(t.column(c, keys_of if c in self.keys else "g"), c) for c in carry), *values],
                                          t.table(keys_of), joins=joins)))   # g.* keeps "g." on ClickHouse
        self.final = "h"

    def _looked(self, p: str, i: Inst, js: list[int], keys_of: str) -> exp.Expr:
        """The value of a lookup in a row. By every key: after as_of empty, as a part's value (part_value); a window has its value as in
        any row (SEMANTICS 5)."""
        v = self.value(p, i, row=keys_of)
        if self._none_in_other(js):              # a window by every key, a value by one of several merged keys: no meaning in the merged row
            return t.case([(t.compare(t.column("ko", "g"), "=", t.lit(0)), v)])
        if i in self.lazy:                   # a row fill added after as_of, where the measure has no rows: empty, not 0
            return t.case([(t.and_(t.compare(t.column("__late", "g"), "=", t.lit(1)), t.is_null(t.column("__h", p))), t.lit(None))], v)
        return v

    def _none_in_other(self, js: list[int]) -> bool:
        """Whether a lookup by the keys `js` has no value in the merged row. With `others`, one by keys the merge leaves alone (a share's
        `revenue@total`) has there the value it has in the rows beside it."""
        merge = self.s.merge
        return merge is not None and bool(self.s.parts) and (not merge.keeps or bool({*js} & {*merge.emptied}))

    def _note_other(self) -> None:
        self.s.b.notes += [Note("EMPTY_IN_OTHER", f"{_show(i)}: empty in the row {TOTAL if self.s.merge and self.s.merge.alone else OTHER}") for _, members, js in self.s.lookups if self._none_in_other(js)
                           for i in members]

    # ---- the periods a fact has no row in

    def leave_gaps(self) -> None:
        """The values of facts with `gaps: empty` in the periods they have no row in at all: empty, not 0."""
        s = self.s
        columns = {i: s.insts[i] for i in [*self.made, *self.looked]}
        if (rows := covered_rows(s.b, self.final, [*self.keys, *self.added, *self.columns(self.off)], columns)) is None:
            return
        if s.one_scan:                       # the total rows of one scan cover other periods than its rows
            raise NotOneScan
        s.ctes.append(rows)
        self.final = rows.alias

    # ---- the entities left out

    def leave_out(self, nothing: dict[str, exp.Expr], inner: bool) -> None:
        """A table by the entity: a row of every entity (an inner statement of one, `nothing`: each value over no rows), or an entity
        that a base measure leaves out empty for it."""
        s, b, q = self.s, self.s.b, self.s.q
        if not self.keys:
            return
        columns = {i: s.insts[i] for i in [*self.made, *self.off, *self.looked]}
        # every entity, a base measure that leaves it out empty for it
        if q.left_out and inner and (blank := _left_out(b, columns, s.trims.names, self.final, self.keys[0], nothing)):
            s.ctes.append(blank)
            self.final = "lo"
        if q.entity_rows is not None and not inner:     # a feature table by the entity: one it leaves out empty in every row
            k = self.keys[[key.name for key in b.by].index(q.entity_rows)]
            written = {trim: x for trim, x in s.trims.names.items() if not trim[1].window or x in s.made}     # a window's outliers: once its part is written
            if blank := _entity_left_out(b, columns, written, self.final, k, [*self.keys, *self.added]):
                s.ctes.append(blank)
                self.final = "sl"


def row_keys(s: Parts) -> list[str]:
    """The key columns of the answer's rows: k0, k1 ..., ko of the merged small groups, the marks of the total rows of one scan."""
    marks = sorted({j for _, js in _marks(s.q) for j in js}) if s.one_scan else []
    return [*(f"k{j}" for j in range(len(s.q.by))), *(["ko"] if s.merge else []), *(f"t{j}" for j in marks)]
