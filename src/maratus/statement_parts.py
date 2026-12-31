"""The parts of a statement: one CTE per scan of a fact (its rows aggregated by the keys), per window over dates and per inner statement,
with what else reads the same rows (each entity's totals of an interval, the counts of orphans). A part's rows are rows of the answer
(`parts`), or only give values to them (`lookups`). Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from sqlglot import exp

from . import sqltree as t
from .builder import REAGG, _Builder
from .builder.bootstrap import by_rows as rowed_instance
from .builder.guests import GUEST
from .builder.noise_kinds import Reading, noise_kind, other_values
from .builder.rollups import grand_mean_t
from .builder.sql import Source, agg_t
from .builder.survey import weight_totals
from .dialect import DuckDB
from .errors import Conflict
from .model import ENTITY, Hop, Model
from .model.durations import WRITTEN
from .orphans import Counted, Hoisted, dims_through, empties_of
from .request import OTHER, Query
from .resolve import Inst, Resolver, _show
from .statement_ctes import SharedRows
from .statement_groups import by_groups, groups_noise
from .statement_inner import _frame, _nest_part, _other_anchor
from .statement_missing import keyed
from .statement_notes import _said_after
from .statement_types import Lookup, Merged, Part, Scan, Trims, reads_cte
from .statement_warned import counts_rows, skips_empties, valued_name
from .stocks import stock_summed
from .totals import _levels, _marks


@dataclass(slots=True)
class Parts:
    """The parts written so far, and what every one of them is written with."""
    model: Model
    q: Query
    tables: dict[str, str]
    dialect: DuckDB
    b: _Builder
    insts: dict[Inst, str]               # instance -> output column
    ctes: list[exp.CTE]
    trims: Trims
    merge: Merged | None                 # the answer (or an inner statement of it) merges its small groups into one row
    noisy: bool                          # intervals from the entities' own totals (builder/noise.py)
    one_scan: bool                       # the rows of the breakdown and of every level of total rows from the same scan
    shared: SharedRows | None            # what the inner statements share with the answer's
    hoisted: Hoisted | None
    tally: Hoisted | None                # where the rows an average has a value in are counted: `hoisted`, or beside total rows this alone
    parts: list[Part] = field(default_factory=list)            # their keys are the answer's rows
    lookups: list[Lookup] = field(default_factory=list)        # they only give values to rows: @total, @ignore
    read: dict[Inst, Reading] = field(default_factory=dict)    # `intervals`: the instances whose parts are read per entity too
    rowed: dict[Inst, str] = field(default_factory=dict)       # ... the bootstrap's quantiles (and the like): the CTE of their part's rows
    made: set[str] = field(default_factory=set)                # the outliers of windowed rankings written so far
    valued: list[tuple[str, Inst, list[int]]] = field(default_factory=list)      # (part, instance, its keys) whose rows with a value are counted beside it (statement_warned.py)
    keyed: list[tuple[str, Inst, tuple[int, ...]]] = field(default_factory=list)      # (part, an instance, the keys that read codes of missing answers) (statement_missing.py)
    trimmed: list[tuple[Scan, list[Inst]]] = field(default_factory=list)      # the scans a trim or a cap changes, whose rows it does not rank are counted (NOT_RANKED)
    inside: list[Inst] = field(default_factory=list)           # the nested measures that merge their small groups themselves, as the answer its rows

    def name(self) -> str:
        """The next part's CTE."""
        return f"p{len(self.parts) + len(self.lookups)}"

    def add(self, p: str, members: list[Inst], js: list[int], rows_of_answer: bool) -> None:
        if rows_of_answer:
            self.parts.append(Part(p, members))
        else:
            self.lookups.append(Lookup(p, members, js))

    def value_name(self, i: Inst) -> str:
        """The column of an instance's value in the rows a part aggregates."""
        return f"v{self.insts[i]}"

    def noise_kind(self, i: Inst) -> str:
        return noise_kind(self.model, i)

    def by_rows(self, i: Inst) -> bool:
        """Whether the bootstrap reads the instance's rows (or its entities' values) one by one: a quantile, a standard deviation."""
        return self.q.bootstrap is not None and rowed_instance(self.model, i)

    # ---- a scan of a fact

    def scan(self, s: Scan, members: list[Inst]) -> None:
        """The part of the instances that read the same rows by the same keys under the same conditions."""
        b, q, model, insts = self.b, self.q, self.model, self.insts
        p, table, js = self.name(), model.facts[s.fact].table, [j for j, _ in s.keys]
        plain = reads_cte(s.source, f"f_{s.fact}")
        # the rows whose key finds no row of a joined table, summed in this scan (orphans.py): the parts that read the fact's rows as they are
        orphaned = [c for c, _ in b.orphaned.get(s.fact, [])] if (self.hoisted is not None and plain and not s.funnel and not s.entity_level
                                                                  and not self.one_scan) else []
        rolled_rows, rolled_orph, rolled_unknown = (b.rolled_orphans(members, table)
                                    if (self.hoisted is not None and not s.funnel and not s.entity_level and not self.one_scan and members[0] in b.rolled)
                                    else ([], [], []))
        if self.hoisted is not None:
            self.hoisted.unknown.extend((s.fact, h) for h in rolled_unknown)
        own = [f"k{j}" for j in js]
        capped = s.trim is not None and model.modifiers[s.trim[0]].kind == "cap"
        src = self._rows(s, members, [*orphaned, *self._row_ids(s, members[0])], table, rolled_rows)
        if s.funnel:       # one row per key that started: its furthest step, in the row of the start that got there first
            steps, rel = b.funnel_rows_t(p, members, insts, s.keys, s.conds, s.source)
            self.ctes.append(steps)
            src = Source(rel)
        untrimmed = src
        ids = self._row_ids(s, members[0])
        if s.trim:
            self.trimmed.append((s, members))
            src = self._trimmed(src, s, s.trim, capped, members, [*orphaned, *ids], rolled_orph)
        if self.merge and s.rows_of_answer:
            src = self._merged(src, self.merge, js, s, members, orphaned, rolled_orph, ids, capped)
            own = [*own, "ko"]
        if any(b.covers(i) for i in members):         # the time several rows hold at once a single time, of the rows that are left
            src = b.covered_t(src, [*own, *(["__per"] if s.per is not None else [])], [*own, "__entity", *(["__per"] if s.per is not None else []), *orphaned], members, insts)
        if any(b.rolled_stddev(i) for i in members):
            def partition() -> list[exp.Expr]:
                return [t.col(k, "r", quoted=False) for k in own]
            extra = [t.aliased(grand_mean_t(t.col(f"n{insts[i]}", "r"), t.col(f"v{insts[i]}", "r"), partition), f'"__mg_{insts[i]}"')
                     for i in members if b.rolled_stddev(i)]
            src = Source(t.subquery(src.select([t.star("r"), *extra]), "r"))

        def agg_of(i: Inst, capped: bool = capped) -> str:         # a capped count is the sum of its rows' factors, a running count of its totals
            agg = str(model.measures[i.measure].agg)
            if agg in WRITTEN:                                 # a union's rows hold what each adds to it (durations.py)
                agg = WRITTEN[agg]
            if b.allocation(i) == "weighted" and agg == "count":  # a count over a weighted bridge is the sum of the shares
                return "sum"
            return "sum" if capped or b.running(i) else REAGG[agg] if i in b.rolled else agg

        def v(i: Inst) -> exp.Expr:
            return t.col(self.value_name(i), "r")

        def value(i: Inst) -> exp.Expr:
            total = agg_t(agg_of(i), v(i), b.d, b.sketches_of(i))
            return t.func("round", total, t.lit(9)) if b.on(i) == "duration" else total      # 24 times 20 minutes are 8 hours, not 7.999...
        if self.noisy and not self.merge:
            if s.trim and (again := [i for i in members if b.reranks(i)]):      # the bootstrap: the outliers ranked again in each replicate
                self._rerank(p, (untrimmed, src), own, s.trim, again, {i: agg_of(i, False) for i in again} if s.per is not None else None)
            self._noise(p, src, own, s, members, {i: agg_of(i) for i in members}, capped)
            self.ctes.extend(weight_totals(b, p, s, members, insts))
        def reagg(i: Inst) -> exp.Expr:
            qcol = t.col(f"q{insts[i]}", "r") if b.rolled_stddev(i) else None
            mgcol = t.col(f"__mg_{insts[i]}", "r") if b.rolled_stddev(i) else None
            return b.reagg_t(i, v(i), t.col(f"n{insts[i]}", "r"), qcol, mgcol)
        aggs = [t.alias(reagg(i) if i in b.rolled else value(i), insts[i]) for i in members]
        counted: exp.Expr = t.agg("count")
        if s.entity_level:   # per key and entity first: the interval reads each entity's total in the cell
            src, aggs, counted = b.entity_totals_t(src, own, members, insts, {i: value(i) for i in members})
        if self.tally is not None:
            empties_of(self.tally, b, members[0], plain and not (s.funnel or s.entity_level or self.one_scan or self.merge or s.trim), table, s)
        if self.tally is not None and not (self.merge or s.trim or self.one_scan):
            self.tally.empties += [e for i in members if (e := b.unkeyed(i, s.conds, table)) is not None]
        if s.per is not None:            # nested: the measure per entity or per value of the dimension, then the nested aggregate over those
            keys = [*own, "__per"]
            src = Source(t.subquery(src.select([*_kept(keys), *(t.alias(value(i), self.value_name(i)) for i in members),
                                                *_summed(orphaned), *_summed([c for c, _ in rolled_orph])],
                                               group_by=[_c(k, "r") for k in keys]), "r"))
            aggs = [t.alias(agg_t(i.per[1], v(i), b.d, b.sketches_of(i)), insts[i]) for i in members if i.per]
        if places := keyed(self, js) if self.tally is not None and counts_rows(self, s, members[0]) else ():
            self.keyed.append((p, members[0], places))
        skipping = [i for i in members if skips_empties(self, s, i)]
        aggs += [t.alias(t.agg("count", v(i)), valued_name(insts[i])) for i in skipping]
        self.valued += [(p, i, js) for i in skipping]
        group: list[exp.Expr] = [_c(k, "r") for k in own]
        marks: list[exp.Alias] = []
        if self.one_scan:       # the rows of the breakdown and of every level of total rows, a mark per key (1 where it is added up)
            assert js == list(range(len(q.by))), js
            group = [t.grouping_sets(own, "r", [tuple(js), *_levels(q)])]
            marks = [t.alias(t.func("grouping", _c(f"k{j}", "r")), f"t{j}", quoted=False) for j in sorted({j for _, ks in _marks(q) for j in ks})]
        self.ctes.append(t.cte(p, src.select([*_kept(own), *marks, *aggs, t.alias(counted, "__h", quoted=False),
                                              *_summed(orphaned), *_summed([c for c, _ in rolled_orph])], group_by=group)))
        if self.hoisted is not None:
            for flag, h in b.orphaned.get(s.fact, []):
                if flag in orphaned:
                    read_through = dims_through(model, model.facts[s.fact], h)
                    self.hoisted.counts.append(Counted(p, flag, s.fact, h, read_through, tuple(d for d in q.by if d in read_through),
                                                       "" if h.frm == table else h.frm))
            for flag, h in rolled_orph:
                read_through = dims_through(model, model.facts[s.fact], h)
                self.hoisted.counts.append(Counted(p, flag, s.fact, h, read_through, tuple(d for d in q.by if d in read_through),
                                                   "" if h.frm == table else h.frm))
        self.add(p, members, js, s.rows_of_answer)

    def _rows(self, s: Scan, members: list[Inst], orphaned: list[str], table: str, rolled_rows: list[exp.Expr]) -> Source:
        """The fact's rows a part reads: its keys, the entity (what a trim leaves out), `per`, each member's value."""
        b = self.b

        def value(i: Inst) -> exp.Expr:       # through a weighted bridge: the row's share of it
            v = b.value_t(i)
            return t.times(t.paren(v), t.column("__bw", table)) if b.allocation(i) == "weighted" else v
        unit = b.trim_key_t(s.trim[0]) if s.trim else None         # what a trim leaves out: the entity, or a value of its `per` (an order)
        rows: list[exp.Expr] = [*(t.alias(e, f"k{j}", quoted=False) for j, e in s.keys), *([t.alias(b.guest_t(members[0]), GUEST, quoted=False)] if self._guests(s, members) else []),
                                t.alias(t.lit(None), "__entity", quoted=False) if members[0] in b.rolled else t.column("__entity"),
                                # never aliased as __entity: ClickHouse reads an alias first
                                *([] if unit is None or unit.name == "__entity" else [t.alias(unit, "__unit", quoted=False)]),
                                *([t.alias(s.per, "__per", quoted=False)] if s.per is not None else []),
                                *(t.alias(value(i), self.value_name(i)) for i in members),
                                *(t.alias(t.col(col), f"{suf}{self.insts[i]}") for i in members for col, suf in b.stats_of(i)),
                                *map(t.column, orphaned), *rolled_rows,
                                *(t.aliased(e, c) for e, c in b.covering_columns(members, self.insts) if c not in orphaned)]
        return Source(t.subquery(t.select(rows, s.source, where=t.and_(*s.conds) if s.conds else None), "r"))

    def _guests(self, s: Scan, members: list[Inst]) -> bool:
        """Whether the rows of a part without an entity are named (builder/guests.py): those of the fact as they are, read as they are."""
        b = self.b
        return self.noisy and not self.merge and s.per is None and not s.funnel and all(b.guest_key(i) is not None for i in members) and reads_cte(s.source, b.source(members[0]))

    def _trimmed(self, src: Source, s: Scan, trim: tuple[str, Inst], capped: bool, members: list[Inst], orphaned: list[str],
                 rolled_orph: list[tuple[str, Hop]]) -> Source:
        """The rows without the trim's outliers; a cap keeps every entity, one above the threshold with its rows scaled so that it sums
        to the threshold."""
        b = self.b
        rs = [j for j, _ in s.keys if j in b.kept(self.trims.ranks[trim])]
        mine = t.compare(_c("__entity", "x"), "=", _c("__entity" if b.trim_key_t(trim[0]).name == "__entity" else "__unit", "r"))
        same = b.same_keys_t("x", "r", rs, keyed=True) if rs else None
        joined = t.join(t.table(self.trims.names[trim], "x"), mine if same is None else t.and_(same, mine), "LEFT")
        if not capped:
            return Source(src.rel, (joined,), t.is_null(_c("__hit", "x")))
        factor = t.func("coalesce", _c("__f", "x"), t.lit(1))
        apart = bool(self.merge and s.rows_of_answer and self._row_ids(s, members[0]))      # a row in several small groups: scaled once it counts once (_merged)
        cols = [*_kept([*(f"k{j}" for j, _ in s.keys), "__entity", *(["__per"] if s.per is not None else [])]),
                *([*_kept([f'"{self.value_name(i)}"' for i in members]), t.alias(factor, "__f", quoted=False)] if apart else
                  [t.alias(t.times(t.col(self.value_name(i), "r"), t.fresh(factor)), self.value_name(i)) for i in members]),
                *_kept(orphaned), *_kept([c for c, _ in rolled_orph])]
        return Source(t.subquery(t.select(cols, src.rel, joins=[joined]), "r"))

    def _row_ids(self, s: Scan, i: Inst) -> list[str]:
        """The columns that tell the rows of a scan apart, where a merge may bring several copies of a row into one row of the answer (recounted). A
        weighted bridge gives each copy its share, which add up."""
        b = self.b
        if self.merge is None or not s.rows_of_answer or i in b.rolled or b.allocation(i) == "weighted" or not b.recounted(i):
            return []
        if s.funnel:
            return ["__key"]
        assert isinstance(s.source, exp.Table)
        return b.copies_by(i, s.source.name)

    def _merged(self, src: Source, merge: Merged, js: list[int], s: Scan, members: list[Inst], orphaned: list[str],
                rolled_orph: list[tuple[str, Hop]], ids: list[str], capped: bool) -> Source:
        """The rows with ko: a row of a small group takes empty keys and ko = 1, the GROUP BY merges them into one row. `ids`: what tells the
        rows apart, where a row may be in several small groups (_row_ids): it counts once, `capped` with the largest of its factors there, as a trim keeps a row that one
        of them keeps."""
        if len(js) != len(self.q.by):
            raise Conflict(f"{merge.word}: {_show(members[0])} is not broken down by every dimension of `by` ({OTHER} cannot be told)")
        b, keys = self.b, [f"k{j}" for j in js]
        carry = ["__entity", *(["__per"] if s.per is not None else []), *(f'"{self.value_name(i)}"' for i in members),
                 *(f'"{suf}{self.insts[i]}"' for i in members for _, suf in b.stats_of(i)), *orphaned,
                 *(f'"{c}"' for c, _ in rolled_orph), *(c for _, c in b.covering_columns(members, self.insts))]
        several, ids = bool(ids), [c for c in ids if c not in carry]            # the seconds of a union tell its rows apart too: read once
        # a calendar key, a step of life, an axis stays: the small rows of a month merge into that month's row is_other
        keeps = merge.keeps and not merge.alone                # `alone`: every row read is of a group listed, and each of those is merged

        def stays() -> exp.Expr:
            there = t.is_null(_c("__small", "sm"))
            return t.not_(there) if keeps else there
        ko = t.case([(stays(), t.lit(0))], t.lit(1)) if keeps else t.func("coalesce", _c("__small", "sm"), t.lit(0))
        mapped = [*(t.alias(t.case([(stays(), _c(k, "r"))]) if j in merge.emptied else _c(k, "r"), k, quoted=False) for j, k in zip(js, keys)),
                  t.alias(ko, "ko", quoted=False), *_kept(carry)]
        listed = t.join(t.table(merge.cte, "sm"), b.same_keys_t("sm", "r", merge.told), "INNER" if merge.alone else "LEFT")
        scaled = capped and several
        rows = t.select([*mapped, *_kept(ids), *_kept(["__f"] if scaled else [])], t.subquery(src.select(_kept([*keys, *carry, *ids, *(["__f"] if scaled else [])])), "r"),
                        joins=[listed], distinct=several and not scaled)
        if not scaled:
            return Source(t.subquery(rows, "r"))
        values = [f'"{self.value_name(i)}"' for i in members]
        same = [*keys, "ko", *carry, *ids]
        once = t.select([*_kept(same), t.alias(t.agg("max", _c("__f", "r")), "__f", quoted=False)], t.subquery(rows, "r"), group_by=[_c(c, "r") for c in same])
        cols = [*_kept([c for c in same if c not in values]), *(t.alias(t.times(t.col(self.value_name(i), "r"), _c("__f", "r")), self.value_name(i)) for i in members)]
        return Source(t.subquery(t.select(cols, t.subquery(once, "r")), "r"))

    # ---- the noise of a part: its rows per entity

    def _take(self, got: tuple[Reading, exp.CTE] | None, members: list[Inst]) -> None:
        """A part read per entity: its CTE, its members' reading."""
        if got is None:
            return
        trim = members[0].trim
        capped = trim is not None and self.model.modifiers[trim[0]].kind == "cap"
        if trim is not None and trim in self.trims.names and self.model.modifiers[trim[0]].per is None:     # its trim's (cap's) threshold read from the data: its noise too
            self.ctes.extend(self.b.threshold_noise(got, trim, self.trims.names[trim], self.trims.ranks[trim], self.trims.partner(trim),
                                                     frozenset(f"c_{self.insts[i]}" for i in members if (capped and i.per and i.per[1] == "count") or other_values(self.model, i))))
            got = replace(got[0], rows=f"{got[0].cte}0"), got[1]
        else:
            self.ctes.append(got[1])
        self.read.update({i: got[0] for i in members})

    def _values_by_rows(self, p: str, own: list[str], members: list[Inst], values: Source) -> None:
        """The bootstrap of a quantile (a standard deviation) of the entities' values: each entity's value a row, weighted by the entity's."""
        self.ctes.append(t.cte(f"{p}_q", values.select(_kept([*own, "__entity", *(f'"{self.value_name(i)}"' for i in members)]))))
        self.rowed.update(dict.fromkeys(members, f"{p}_q"))

    def _groups(self, i: Inst, p: str, rows: str | None = None, frame: tuple[str, tuple[int, ...]] | None = None, named: str | None = None) -> None:
        """The noise of an instance read from its inner statement (statement_groups.py)."""
        self.ctes.extend(groups_noise(self.model, self.q, self.tables, self.dialect, self.b, i, p, self.insts[i], self.read, self.rowed, rows, frame, named))

    def _rerank(self, p: str, src: tuple[Source, Source], own: list[str], trim: tuple[str, Inst], members: list[Inst], aggs: dict[Inst, str] | None) -> None:
        """What each replicate ranks again for a trim (builder/reranked.py): the rows before it and after it (`src`); of a measure
        per entity, each entity's value of them (`aggs`)."""
        b, trims = self.b, self.trims
        before, after = src if aggs is None else [Source(b.entity_values_t(x, own, members, self.insts, aggs)) for x in src]
        self.ctes.extend(b.rerank(p, before, own, members, self.insts, trims.names[trim], trims.ranks[trim], trims.partner(trim), after))

    def _noise(self, p: str, src: Source, own: list[str], s: Scan, members: list[Inst], aggs: dict[Inst, str], capped: bool) -> None:
        """The part's rows per (its keys, entity) too: fewer keys than the row (@total), a funnel's keys as well."""
        b, insts = self.b, self.insts
        if s.per is None:
            guests = self._guests(s, members)
            self._take(b.noise_reading_t(p, b.alone_t(src, own, members, insts, guests), own, members, insts,
                                           {i: a for i, a in aggs.items() if capped or b.covers(i)} or None, guests=guests), members)
            if self.q.bootstrap is not None and (by_rows := b.bootstrap_rows_t(p, src, own, members, insts)):
                self.ctes.append(by_rows[0])
                self.rowed.update(dict.fromkeys(by_rows[1], f"{p}_q"))
            return
        by_entity = isinstance(s.per, exp.Column) and s.per.name == "__entity"
        if by_entity and self.noise_kind(members[0]) != "none":     # nested per entity: each entity's value (a sample's as they are)
            self._take(b.noise_reading_t(p, Source(b.entity_values_t(src, own, members, insts, aggs)), own, members, insts), members)
        elif by_entity and (rowed := [i for i in members if self.by_rows(i)]):
            self._values_by_rows(p, own, rowed, Source(b.entity_values_t(src, own, rowed, insts, {i: aggs[i] for i in rowed})))
        elif summed := [i for i in members if self.noise_kind(i) != "none"]:     # per another dimension: its share of the groups'
            values = Source(b.group_values_t(src, own, summed, insts, {i: aggs[i] for i in summed}))
            self._take(b.noise_reading_t(p, values, own, summed, insts, dict.fromkeys(summed, "sum")), summed)
        for i in [i for i in members if by_groups(self.model, b, i, i in self.rowed or i in b.reranked)]:      # any other aggregate of the groups, of any measure
            self._groups(i, p)

    # ---- windows over dates, inner statements

    def window(self, members: list[Inst], p: str) -> list[int]:
        """The part of the instances read on the days of each row's window (the outliers of those windows first)."""
        b, insts, trims, i = self.b, self.insts, self.trims, members[0]
        trim = i.trim
        if trim and trims.names[trim] not in self.made:
            self.made.add(trims.names[trim])
            mine = b.outliers_t(trims.names[trim], trim[0], trims.ranks[trim], trims.partner(trim))
            if (other := trims.pools.get(trim)) is not None and trims.names[other] not in self.made:      # a pooled threshold: both sides' scores first
                self.made.add(trims.names[other])
                theirs = b.outliers_t(trims.names[other], other[0], trims.ranks[other], trims.names[trim])
                mine = [mine[0], theirs[0], *mine[1:], *(theirs[1:] if other not in trims.scored else [])]
            self.ctes.extend(mine)
        outliers = (trims.names[trim], trims.ranks[trim]) if trim else None
        part, js = b.window_part_t(p, i, members, insts, outliers)
        self.ctes.append(part)
        if self.noisy and not self.merge and not i.per:      # each entity's rows of each row's window (its outliers left out), per entity
            guests = outliers is None and all(b.guest_key(m) is not None for m in members)
            vals: list[tuple[t.Piece, str]] = [(b.value_t(m), f'"{self.value_name(m)}"') for m in members]
            if guests:
                vals.append((b.guest_t(i), GUEST))
            rows = b.windowed_rows_t(i, vals) if outliers is None else b.trimmed_rows_t(i, vals, [v for _, v in vals], outliers, entity=True)
            capped = trim is not None and self.model.modifiers[trim[0]].kind == "cap"         # a capped count: the sum of its rows' factors
            keys = [f"k{j}" for j in sorted(js)]
            read = b.alone_t(Source(t.subquery(rows, "r")), keys, members, insts, guests)
            self._take(b.noise_reading_t(p, read, keys, members, insts, dict.fromkeys(members, "sum") if capped else None, guests=guests), members)
        elif self.noisy and not self.merge:
            for i in members:      # a nested measure over the window: its groups' values, each row's window read by an inner statement
                self._groups(i, p, self.q.frame[0] if self.q.frame is not None else self.ends(i, p) if b.ending else "g")
        return js

    def windows(self, windowed: list[list[Inst]], ending: bool = False) -> None:
        """The windowed measures that make rows: those of each window (`ending`: of the answer's own statement, window_ends.py; else the groups of
        a nested measure, in the windows of the rows of the answer around it)."""
        self.b.ending = ending
        for members in windowed:
            p = self.name()
            js = self.window(members, p)
            if ending:
                self.add_ending(p, members, js)
            else:
                self.add(p, members, js, self.b.makes_rows(members[0]))
        self.b.ending = False

    def ends(self, i: Inst, p: str) -> str:
        """The CTE of the periods the windows of a measure that makes rows end in, for the inner statement that reads them (written once)."""
        name, cal = f"{p}e", self.b.calendar(i)
        if cal and not any(c.alias == name for c in self.ctes):
            self.ctes.append(t.cte(name, self.b.ends_t(i, cal), materialized=self.b.d.once_t))      # read by a join on a range: PostgreSQL made the days again for each row
        return name

    def add_ending(self, p: str, members: list[Inst], js: list[int]) -> None:
        """The windowed part `p` of a measure that makes rows: a part like any other, or, where some of its keys are no rows of the answer
        (window_ends.possible_t), the others make the rows, and it gives its values to every row."""
        if (kept := self.b.possible_t(members[0], p, f"{p}e")) is None:
            self.parts.append(Part(p, members))
            return
        self.ctes.append(t.cte(f"{p}r", kept))
        self.parts.append(Part(f"{p}r", []))
        self.lookups.append(Lookup(p, members, js))

    def nest(self, i: Inst, p: str, rows: str | None = None) -> list[int]:
        """The part of an instance counted by an inner statement; `rows`: where the windows under it read the answer's rows
        (their calendar keys go in a CTE named after this part and the statements around: no other has the name)."""
        q, b, merge = self.q, self.b, self.merge
        more, frame = _frame(b, i, rows, f"{q.frame[0] if q.frame else ''}{p}w") if rows is not None else ([], None)
        other = (merge.told_by, tuple(merge.emptied), q.other[2] if q.other else q.fill) if merge and i in self.inside else None
        noisy = self.noisy and not merge and not i.own_days
        if i.own_days:
            b.whynot[i] = "a measure per day over a state or a window of each day, under a shift that moves several days into one"
        by_units = noisy and by_groups(self.model, b, i, self.by_rows(i))                    # its noise read from its inner statement's units
        per_entity = noisy and not by_units and (self.noise_kind(i) != "none" or self.by_rows(i))      # each entity's value too (a sample's as they are)
        ctes, js, notes, values = _nest_part(self.model, q, self.tables, self.dialect, b, i, p, self.insts[i], other, frame, per_entity=per_entity,
                                             shared=self.shared, named=by_units and i.anchor is None)
        self.ctes.extend([*more, *ctes])
        b.notes.extend(n for n in notes if n not in b.notes and not _said_after(b.notes, n, _show(i)))
        if by_units:
            self._groups(i, p, frame=frame, named=next((c.alias for c in ctes if c.alias == f"{p}_n"), None))
            return js
        if values is None:
            return js
        own = [f"k{j}" for j in sorted(js)]
        if self.noise_kind(i) == "none":
            self._values_by_rows(p, own, [i], Source(values))
        else:
            grouped = i.per is not None and i.per[2] != ENTITY             # per another dimension: the values are each entity's share of the groups'
            self._take(b.noise_reading_t(p, Source(values), own, [i], self.insts, {i: "sum"} if grouped else None), [i])
        return js

    def nested(self, r: Resolver, live: list[Inst], nests: list[Inst]) -> list[Inst]:
        """The parts of the instances counted by inner statements, but those counted once the answer's rows are known (returned): one
        with a window over dates (on it, in its formula), or a windowed measure of another anchor, that makes no rows: its windows end on
        those of the others. One that makes rows is counted for each period its windows can end in."""
        b, q, merge = self.b, self.q, self.merge
        self.inside = [i for i in nests if merge and b.makes_rows(i) and not _other_anchor(r, i)]      # not one counted from another anchor
        apart = [i for i in nests if i.windowed and (i.anchor is not None or self.model.measures[i.measure].nested) and q.frame is None]
        framed = [i for i in apart if not (q.by and b.makes_rows(i))]
        for i in nests:
            if i in framed:
                continue
            p, ending = self.name(), i in apart
            js = self.nest(i, p, self.ends(i, p) if ending else q.frame[0] if q.frame is not None and i.windowed else None)
            if ending:
                self.add_ending(p, [i], js)
                continue
            if merge and not merge.alone and b.makes_rows(i) and not self.inside and not any(b.makes_rows(j) for j in live):
                raise Conflict(f"{merge.word}: {_show(i)} is counted from another anchor, not merged into {OTHER} yet; "
                               f"ask with another measure next to it, or without {b.merger}")
            # not merged inside: in the row of the merged small groups it is empty (as a value broken down by fewer keys), with a note
            self.add(p, [i], js, b.makes_rows(i) and (i in self.inside or not merge))
        return framed


def scans(b: _Builder, q: Query, model: Model, live: list[Inst], whole: str, squares: dict[str, Inst]) -> tuple[dict[Scan, list[Inst]], list[list[Inst]]]:
    """The instances that can share one scan of their fact, and those read on the days of each row's window, once the rows are known."""
    groups: dict[Scan, list[Inst]] = {}
    windowed: dict[tuple[object, ...], list[Inst]] = {}
    for i in live:
        if why := b.keys_refused(i) or stock_summed(b, i, whole):
            raise Conflict(f"{_show(i)}: {why}")
        fact, x = b.fact(i), model.measures[i.measure]
        source, per = b.source_t(i, fact.table), b.per_t(i) if i.per else None
        keys, conds = tuple(b.keys_t(i)), tuple(b.conds_t(i))
        if i.window:             # @ignore(period): a window that ends on as_of, not on the end of period
            windowed.setdefault((fact.name, source, keys, conds, per, i.window, i.trim, b.span(i), b.makes_rows(i)), []).append(i)
            continue
        entity_level = i.square or i.moment is not None or replace(i, square=True, raw=False) in squares.values()     # a guard's raw copy in the same part
        groups.setdefault(Scan(fact.name, source, keys, conds, i.trim, b.makes_rows(i) or not q.by, per,
                               (x.funnel[0], b.span(i) is not None) if x.funnel else None, entity_level), []).append(i)
    return groups, list(windowed.values())


def _c(name: str, table: str) -> exp.Column:
    """A column of the rows a part reads, by the builders' name of it: plain (`k0`) or quoted (`"vr0"`)."""
    return t.column(name, table)


def _kept(columns: list[str]) -> list[exp.Alias]:
    """The columns read as they are: `r.k0 AS k0`."""
    return [t.aliased(_c(c, "r"), c) for c in columns]


def _summed(orphaned: list[str]) -> list[exp.Alias]:
    """The sums of the rows' orphan flags."""
    return [t.aliased(t.agg("sum", _c(c, "r")), c) for c in orphaned]
