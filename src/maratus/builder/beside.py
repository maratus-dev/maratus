"""What FROM reads for a fact whose rows have values of the rows beside them (`previous`, `next`, `row_number`, `counters`) or hold until the
next one: the values a statement reads, over the rows that matter to it (docs/design/nearest-row.md; the windows are in model/neighbours.py)."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from functools import partial

from sqlglot import exp

from .. import sqltree as t
from ..formula import columns_in, tables_in
from ..model import Fact
from ..model.neighbours import reading
from ..row_order import valued_t
from ..savings import saves
from ..sqltree import Piece, duckdb_text
from .core import _Core


def _own(f: Fact, cond: Piece) -> bool:
    """Whether a condition of the statement reads the columns of the fact's own table and nothing else, as far as its text says."""
    text = duckdb_text(cond) if isinstance(cond, exp.Expr) else cond
    if re.search(r"\bselect\b", text, re.IGNORECASE):
        return False
    columns = columns_in(text)
    return tables_in(text) == (f.table,) and not any(c.startswith("__") for c in columns) and set(columns).isdisjoint(f.row_values)


class _Beside(_Core):
    """The rows of a fact with what each has of the others."""

    def near_days(self, f: Fact, dates: tuple[dt.date | None, dt.date | None]) -> tuple[dt.date | None, dt.date | None]:
        """The days outside which no row of the fact matters to a row on `dates` (open: any may), read off the order the values of the
        rows beside a row are made in (docs/design/nearest-row.md): the row before, a row's number and a counter's growth need nothing after the last
        day; where every such value goes along the date itself (`previous_per: [tail_number, flight_date]`), nothing of another day."""
        if not (f.along or f.row_number) or f.interval or f.order_by or not f.date:
            return None, None
        keys = [*([f.sequence] if f.along else []), *(columns for _, columns in f.row_number)]
        if f.until is None and all(f.date in k for k in keys):
            return dates
        # an instant may come after another of an earlier day, where the clocks go back across midnight: days do not cut the order
        return None, None if f.next or f.utc(f.table, f.date) is not None else dates[1]

    def fact_rows_t(self, f: Fact, columns: list[str], pieces: Sequence[object], conds: Sequence[Piece], dates: tuple[dt.date | None, dt.date | None], undated: bool) -> exp.Expr:
        """What FROM reads for the fact: its table, with the values of the entity's previous and next rows, and the next row of the
        same key: among all the table's rows known as of the request (before any filter), of those that matter to the rows on
        `dates` (near_days; the rows without a date with `undated`). Of the values of the rows beside a row only those the `pieces` and the
        conditions `conds` read on it: each is a window over the fact's rows, or a join."""
        if (versioned := self.versioned_t(f, columns)) is not None:      # the versions of a record ranked (versions.py)
            return versioned
        if f.row_values:
            f = reading(f, self.dormant_columns(f.table, [*pieces, *conds], []))
        days = self.near_days(f, dates)
        alone = f.pairs and not (f.along or f.row_number) and f.date and not f.interval        # nothing but pairs: the rows asked for, joined to the others
        days = dates if alone else days

        def known(as_: str) -> exp.Expr:
            last = undated and bool(f.previous)             # a row without a date stands last: the row before it is the last one known, not the last of the table
            return self.known_rows_t(f, as_, days, undated) if f.looks_ahead or f.until == "until_next" or days != (None, None) or last else self.fact_rel_t(f, as_)

        def these(as_: str) -> exp.Expr:                # the rows asked for alone make their pairs: of the days, and those that pass what is asked of their own columns ...
            asked = (None, None) if f.interval or not f.date else dates
            own = [c for c in conds if _own(f, c)]
            return t.subquery(t.select([t.star(f.table)], self.known_rows_t(f, f.table, asked, undated), where=t.and_(*(t.fresh(c) for c in own))), as_) if own else \
                self.known_rows_t(f, as_, asked, undated)

        def others(as_: str) -> exp.Expr:               # ... with every row known, or those of the same days where the date ties them
            tied = f.date and not f.interval and all((f.date, f.date) in p.tied for p in f.pairs)
            return self.known_rows_t(f, as_, dates if tied else (None, None), undated)

        def near(as_: str) -> exp.Expr:
            return valued_t(self.m, f, known, as_, self.joined_t, these, others, partial(self.d.same_t, keyed=True), self.d.name == "duckdb" and saves("one_sort"))
        if f.until != "until_next":
            return near(f.table)
        return t.subquery(t.select([t.star("__x"), *self.next_row_t(f, "__x")], near("__x")), f.table)

    def valued_rel_t(self, f: Fact, as_: str) -> exp.Expr:
        """The fact's table as FROM reads it outside its own rows (a first value, a state in force), with its rows' values of the
        rows around them, of those known as of the request where the row after is read."""
        return valued_t(self.m, f, lambda x: self.known_rows_t(f, x) if f.looks_ahead else self.rel_t(f.table, x), as_, self.joined_t,
                        same=partial(self.d.same_t, keyed=True), one_sort=self.d.name == "duckdb" and saves("one_sort"))

    def known_rows_t(self, f: Fact, as_: str, days: tuple[dt.date | None, dt.date | None] = (None, None), undated: bool = False) -> exp.Expr:
        """The fact's table (as `as_`) without the rows dated after as_of (after its own last day of data, when before), for what
        looks at a row's neighbours: the row after (`next`, the end `until_next: K` gives a row) is not known before it
        is there. `days`: the rows on them only (and those without a date with `undated`)."""
        tab = f.table
        own = self.m.facts[f.of] if f.of is not None else f
        ahead = f.looks_ahead or f.until == "until_next" or days == (None, None) or (undated and bool(f.previous))       # `days` alone when no row after is read: they end by as_of
        cut = days[1] is not None and days[1] <= self.as_of and own is f              # the days end by as_of themselves
        conds, joins = self.unknown_cut(own, tab) if ahead and not cut else [], list[exp.Join]()
        if span := self.span_of_t(f, tab, days):
            conds.append(t.paren(t.or_(t.is_null(f.start(tab)), t.and_(*span))) if undated else t.and_(*span))
        if ahead and (known := self.mark_day(f)) is not None:
            conds.append(self.up_to_mark(f, tab, known))
        elif ahead and self.mark_t(f) is not None:
            joins.append(t.join(t.table(f"wm_{f.name}", "__w"), how="CROSS"))
            conds.append(self.up_to_mark(f, tab))
        return t.subquery(t.select([t.star(tab)], self.fact_rel_t(f, tab), joins=joins, where=t.and_(*conds)), as_) if conds else self.fact_rel_t(f, as_)
