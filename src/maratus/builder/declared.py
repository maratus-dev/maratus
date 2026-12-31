"""The methods the topics of the builder call on one another, declared for the type checker (each is defined in its topic's
module): `<name>_t` gives the SQL as a tree (docs/design/sql-tree.md)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Iterable, Sequence
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from sqlglot import exp

from ..allowed import Allowed
from ..model import Fact, Grain, Hop, Rollup, Shift, Unit
from ..request import Key
from ..resolve import Inst
from ..sketches import Approximate
from ..sqltree import Piece

if TYPE_CHECKING:
    from ..model.facts import Versions
    from ..orphans import Emptied
    from .lookups import Outer
    from .noise_kinds import NoiseKind
    from .samples import SampleKind
    from .total_rows import KindRead

A = TypeVar("A", dt.date, dt.date | None)
B = TypeVar("B", dt.date, dt.date | None)


class _Declared:
    """The methods a topic calls on another (a mixin of the same builder, statement by statement)."""
    if TYPE_CHECKING:    # defined in the mixins, declared here for mypy
        # ---- around.py
        def event_joins_t(self, entity: Piece) -> list[exp.Join]:
            raise NotImplementedError

        def event_moment_t(self) -> tuple[exp.Expr, bool]:
            raise NotImplementedError

        def moment_column_t(self, f: Fact) -> exp.Expr:
            raise NotImplementedError

        # ---- arrivals.py
        def opening(self, i: Inst) -> bool:
            raise NotImplementedError

        def arrives(self, i: Inst) -> bool:
            raise NotImplementedError

        # ---- axis_states.py
        def axis_state(self, i: Inst) -> bool:
            raise NotImplementedError

        def axis_step(self, i: Inst) -> tuple[str, int]:
            raise NotImplementedError

        def axis_refused(self, i: Inst) -> str | None:
            raise NotImplementedError

        def axis_days_t(self, i: Inst, rows: str) -> tuple[exp.Expr, exp.Expr, exp.Expr, list[exp.Expr]]:
            raise NotImplementedError

        curve_axis: int | None        # cohorts.py
        tail_steps: int

        # ---- cohorts.py
        def uses_anchor(self, i: Inst) -> bool:
            raise NotImplementedError

        def cohort_by(self, i: Inst) -> bool:
            raise NotImplementedError

        def stage_keys(self, i: Inst) -> list[int]:
            raise NotImplementedError

        def lifeless(self, i: Inst) -> str | None:
            raise NotImplementedError

        def life_keys(self, i: Inst) -> list[int]:
            raise NotImplementedError

        def axis_keys(self, i: Inst) -> list[int]:
            raise NotImplementedError

        def axis_key_t(self, i: Inst, name: str) -> exp.Expr:
            raise NotImplementedError

        def complete_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def lifecycle_t(self, f: Fact, anchor: Piece) -> tuple[list[exp.Alias], list[str], list[exp.Join]]:
            raise NotImplementedError

        def lifecycle_key_t(self, i: Inst, name: str) -> exp.Expr:
            raise NotImplementedError

        # ---- guests.py
        def guest_key(self, i: Inst) -> str | None:
            raise NotImplementedError

        # ---- dormant.py
        def dormant_markers(self, f: Fact) -> list[Grain]:
            raise NotImplementedError

        def dormant_kept(self, i: Inst, g: Grain) -> bool:
            raise NotImplementedError

        def dormant_check(self, whole: str, facts: Iterable[Fact]) -> str | None:
            raise NotImplementedError

        def dormant_ctes(self, facts: Iterable[str]) -> list[exp.CTE]:
            raise NotImplementedError

        def dormant_from_t(self, f: Fact, cols: list[str], source: exp.Expr, tab: str) -> exp.Expr:
            raise NotImplementedError

        def dormant_columns(self, tab: str, pieces: Iterable[object], markers: list[Grain]) -> list[str]:
            raise NotImplementedError

        def lived_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def cell_end_t(self, i: Inst, left: bool = True) -> exp.Expr:
            raise NotImplementedError

        def left_cohorts(self, kept: Sequence[int]) -> list[Key]:
            raise NotImplementedError

        def step_lived_t(self, j: int, k: Piece, known: Piece, last: Piece) -> exp.Expr:
            raise NotImplementedError

        def step_key_t(self, j: int, own: bool = False) -> exp.Expr:
            raise NotImplementedError

        def axis_steps_t(self, j: int, g: str) -> exp.Expr:
            raise NotImplementedError

        # ---- conditions.py
        def own_days(self, i: Inst, first: A, last: B) -> tuple[str, A, B]:
            raise NotImplementedError

        def conds_t(self, i: Inst, bridged: bool = False) -> list[exp.Expr]:
            raise NotImplementedError

        def tail_t(self, i: Inst) -> list[tuple[exp.Expr, list[str]]]:
            raise NotImplementedError

        # ---- elapsed.py
        def since_t(self, f: Fact, axis: str) -> exp.Expr:
            raise NotImplementedError

        def hour_columns_t(self, f: Fact, joined: bool) -> list[tuple[str, exp.Expr]]:
            raise NotImplementedError

        def hour_end_t(self, f: Fact) -> exp.Expr:
            raise NotImplementedError

        def hour_since_t(self, f: Fact, axis: str) -> exp.Column:
            raise NotImplementedError

        def hour_at_t(self, f: Fact, axis: str, moment: Piece) -> exp.Expr:
            raise NotImplementedError

        def hour_clock_t(self, f: Fact, axis: str, wall: Piece) -> exp.Expr:
            raise NotImplementedError

        def funnel_clock_t(self, f: Fact) -> exp.Expr:
            raise NotImplementedError

        def funnel_over_t(self, f: Fact, over: Piece, a: str) -> exp.Expr:
            raise NotImplementedError

        def funnel_slack(self, f: Fact) -> int:
            raise NotImplementedError

        def _utc_t(self, x: Piece) -> exp.Expr:
            raise NotImplementedError

        def _moment_at_t(self, f: Fact) -> exp.Expr | None:
            raise NotImplementedError

        def _end_at_t(self, f: Fact) -> exp.Expr | None:
            raise NotImplementedError

        def _whole(self, f: Fact) -> bool:
            raise NotImplementedError

        # ---- facts.py
        def used_columns(self, i: Inst, value: bool = True) -> list[str]:
            raise NotImplementedError

        def dates(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
            raise NotImplementedError

        def _dates(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
            raise NotImplementedError

        def unknown_cut(self, f: Fact, tab: str) -> list[exp.Expr]:
            raise NotImplementedError

        def up_to_mark(self, f: Fact, tab: str, known: dt.date | None = None) -> exp.Expr:
            raise NotImplementedError

        def fact_select(self, f: Fact, dims: list[str], columns: list[str], anchor_needed: bool,
                        dates: tuple[dt.date | None, dt.date | None] = (None, None), held: dt.date | None = None, undated: bool = False,
                        extra_cols: list[tuple[str, exp.Expr]] | tuple[tuple[str, exp.Expr], ...] = (),
                        orphan_reads: Collection[str] = (), times: tuple[dt.date | None, dt.date | None] = (None, None),
                        starts: tuple[dt.date, dt.date, int] | None = None, pieces: Sequence[tuple[dt.date | None, dt.date | None]] = ()) -> exp.Select:
            raise NotImplementedError

        def starts(self, i: Inst) -> tuple[dt.date, dt.date, int] | None:
            raise NotImplementedError

        def events_off_the_day(self, anchor: str | None = None) -> bool:
            raise NotImplementedError

        def event_day_t(self, f: Fact) -> exp.Expr:
            raise NotImplementedError

        def off_the_day(self, i: Inst) -> bool:
            raise NotImplementedError

        def times(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
            raise NotImplementedError

        def counted(self, name: str) -> tuple[dt.date, dt.date] | None:
            raise NotImplementedError

        def span_of_t(self, f: Fact, tab: str, dates: tuple[dt.date | None, dt.date | None]) -> list[exp.Expr]:
            raise NotImplementedError

        def axis_names(self) -> list[str]:
            raise NotImplementedError

        def among_t(self, f: Fact, per: str, applied: Collection[str], span: Sequence[exp.Expr]) -> exp.Select | None:
            raise NotImplementedError

        def source_t(self, i: Inst, as_: str) -> exp.Expr:
            raise NotImplementedError

        def state_rows(self, i: Inst) -> str:
            raise NotImplementedError

        def late(self, i: Inst) -> bool:
            raise NotImplementedError

        def bridged_keys(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def bridged_values(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def each(self, i: Inst, d: str, a: Allowed) -> bool:
            raise NotImplementedError

        def everies_t(self, i: Inst) -> list[tuple[exp.Expr, list[str]]]:
            raise NotImplementedError

        def all_pass_t(self, cond: exp.Expr, row: exp.Expr) -> exp.Expr:
            raise NotImplementedError

        def origin(self, i: Inst) -> str:
            raise NotImplementedError

        def moved_day_t(self, day: Piece, i: Inst, end: bool) -> exp.Expr:
            raise NotImplementedError

        # ---- hours.py
        def hours_column(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def fact_column_t(self, f: Fact, column: str) -> exp.Expr:
            raise NotImplementedError

        def in_hours_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        # ---- durations.py
        def seconds_columns(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def held_second_t(self, f: Fact, column: str) -> exp.Expr:
            raise NotImplementedError

        def next_start_t(self, f: Fact, alias: str) -> exp.Expr | None:
            raise NotImplementedError

        def _zone(self) -> str:
            raise NotImplementedError

        def of_moments(self, name: str) -> bool:
            raise NotImplementedError

        def in_utc(self, name: str) -> bool:
            raise NotImplementedError

        def _by_instants(self, f: Fact) -> bool:
            raise NotImplementedError

        def _start_at_t(self, f: Fact, alias: str) -> exp.Expr:
            raise NotImplementedError

        def moment_of_t(self, name: str, f: Fact, tab: str) -> exp.Expr | None:
            raise NotImplementedError

        def next_row_t(self, f: Fact, alias: str) -> list[exp.Expr]:
            raise NotImplementedError

        def no_time_t(self, f: Fact) -> exp.Expr | None:
            raise NotImplementedError

        def clipped_t(self, f: Fact, sql: Piece, names: list[str]) -> exp.Expr:
            raise NotImplementedError

        def union_key_t(self, i: Inst) -> exp.Expr | None:
            raise NotImplementedError

        def unkeyed(self, i: Inst, conds: Sequence[exp.Expr], table: str) -> Emptied | None:
            raise NotImplementedError

        def longest_row(self, i: Inst) -> bool:
            raise NotImplementedError

        def number_rows_t(self, sql: exp.Expr) -> exp.Select:
            raise NotImplementedError

        def covers(self, i: Inst) -> bool:
            raise NotImplementedError

        # ---- later.py
        def later(self, i: Inst) -> Shift | None:
            raise NotImplementedError

        def dated(self, i: Inst) -> str:
            raise NotImplementedError

        def own_day(self, i: Inst, day: dt.date) -> dt.date:
            raise NotImplementedError

        def moved_to(self, i: Inst, own: dt.date) -> dt.date:
            raise NotImplementedError

        def own_last(self, i: Inst) -> dt.date:
            raise NotImplementedError

        def own_last_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def last_read_t(self, i: Inst, day: dt.date) -> exp.Expr:
            raise NotImplementedError

        def complete_later_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def old_enough(self, i: Inst) -> dt.date | None:
            raise NotImplementedError

        # ---- like.py
        def like_cond_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        # ---- lookups.py
        def lookup_t(self, query: Piece, as_: str) -> exp.Expr:
            raise NotImplementedError

        def lookup_ctes_t(self) -> list[exp.CTE]:
            raise NotImplementedError

        def per_entity_t(self, name: str) -> exp.Expr:
            raise NotImplementedError

        def per_entity_any_t(self, name: str) -> exp.Expr:
            raise NotImplementedError

        def per_value_any_t(self, name: str) -> exp.Expr:
            raise NotImplementedError

        def entity_way(self, f: Fact, d: str) -> tuple[Hop, ...] | None:
            raise NotImplementedError

        def value_groups(self, names: Sequence[str]) -> list[list[str]]:
            raise NotImplementedError

        def per_value_t(self, names: Sequence[str], outer: Outer | None = None) -> exp.Expr:
            raise NotImplementedError

        # ---- quantile_groups.py
        def entity_lookup_t(self, name: str) -> exp.Expr:
            raise NotImplementedError

        def grouped_t(self, name: str, each: exp.Expr) -> exp.Select:
            raise NotImplementedError

        def own_values_t(self, measure: str, names: Collection[str]) -> tuple[dict[str, str], list[exp.Join]]:
            raise NotImplementedError

        # ---- peers.py
        def of_peers_t(self, name: str, each: exp.Expr) -> exp.Select:
            raise NotImplementedError

        # ---- moments.py
        def reads_day(self, i: Inst) -> bool:
            raise NotImplementedError

        def day_read(self, i: Inst) -> str:
            raise NotImplementedError

        def stage_days(self, i: Inst) -> tuple[Unit, ...]:
            raise NotImplementedError

        def split_stages_t(self, sql: Piece, names: list[str], grains: tuple[Unit, ...], on: str) -> exp.Expr:
            raise NotImplementedError

        def by_day_t(self, sql: Piece, names: list[str]) -> exp.Expr:
            raise NotImplementedError

        def by_days(self, name: str) -> bool:
            raise NotImplementedError

        def held_at_t(self, name: str, s: str, moment: Piece, by_days: bool = False, instant: exp.Expr | None = None) -> exp.Expr:
            raise NotImplementedError

        def census_before_t(self, x: Piece, minutes: int, first: bool) -> exp.Expr:
            raise NotImplementedError

        def end_moment_t(self, f: Fact, t_: str) -> exp.Expr | None:
            raise NotImplementedError

        def end_labels_t(self, f: Fact, states: list[str], entity: Piece) -> tuple[list[exp.Alias], list[exp.Join]]:
            raise NotImplementedError

        # ---- once.py
        def parted(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def parts_key(self, i: Inst) -> tuple[object, ...]:
            raise NotImplementedError

        def part_conds_t(self, i: Inst) -> list[exp.Expr]:
            raise NotImplementedError

        def grouped_by(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def row_numbers_t(self, sql: exp.Expr) -> exp.Select:
            raise NotImplementedError

        def one_part_t(self, i: Inst, sql: exp.Expr, names: list[str]) -> exp.Select:
            raise NotImplementedError

        def first_part_t(self, sql: exp.Expr, names: list[str], by: list[str], conds: list[exp.Expr]) -> exp.Select:
            raise NotImplementedError

        # ---- clock.py
        def wall_t(self, f: Fact) -> exp.Expr:
            raise NotImplementedError

        def midnight_utc_t(self, f: Fact, midnight: exp.Expr) -> exp.Expr:
            raise NotImplementedError

        def placed_t(self, f: Fact, moment: exp.Expr, utc: bool) -> exp.Expr:
            raise NotImplementedError

        def clock_keys(self, i: Inst) -> list[int]:
            raise NotImplementedError

        def clock_key_t(self, i: Inst, name: str) -> exp.Expr:
            raise NotImplementedError

        def clock_refused(self, i: Inst) -> str | None:
            raise NotImplementedError

        def clock_rows(self, span: tuple[dt.date, dt.date]) -> int:
            raise NotImplementedError

        def clock_spine_t(self, keys: Sequence[tuple[int, str]], span: tuple[dt.date, dt.date]) -> exp.Expr:
            raise NotImplementedError

        def key_day_t(self, j: int, k: Piece) -> exp.Expr:
            raise NotImplementedError

        # ---- watermarks.py
        def facts_of(self, i: Inst) -> list[Fact]:
            raise NotImplementedError

        # ---- parts.py
        def on_period_t(self, i: Inst, name: str, a: Allowed) -> exp.Expr | None:
            raise NotImplementedError

        def filtered_days(self, i: Inst) -> tuple[dt.date | None, dt.date | None] | None:
            raise NotImplementedError

        def part_keys(self, i: Inst) -> list[int]:
            raise NotImplementedError

        def part_key_t(self, i: Inst, name: str) -> exp.Expr:
            raise NotImplementedError

        def reads_hour(self) -> bool:
            raise NotImplementedError

        def parts_refused(self, i: Inst) -> str | None:
            raise NotImplementedError

        # ---- projections.py
        def cell_lived_t(self, cols: Sequence[Piece], first: bool = False, facts: Iterable[Fact | None | tuple[Fact, ...]] = (), latest: bool = False,
                         cohorts: Sequence[int] | None = None) -> list[exp.Expr]:
            raise NotImplementedError

        # ---- rollups.py
        def rollup_rows_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def rollup_names(self, r: Rollup) -> list[tuple[str, str]]:
            raise NotImplementedError

        def needs(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def stats_of(self, i: Inst) -> tuple[tuple[str, str], ...]:
            raise NotImplementedError

        def rolled_stddev(self, i: Inst) -> bool:
            raise NotImplementedError

        def reagg_t(self, i: Inst, v: Piece, n: Piece, q: Piece | None = None, mg: Piece | None = None) -> exp.Expr:
            raise NotImplementedError

        def weighted(self, i: Inst) -> bool:
            raise NotImplementedError

        # ---- samples.py
        def sample_cut_t(self, f: Fact, entity: Piece) -> exp.Expr | None:
            raise NotImplementedError

        def fact_rel_t(self, f: Fact, as_: str) -> exp.Expr:
            raise NotImplementedError

        def over_t(self, power: Literal[1, 2]) -> exp.Expr:
            raise NotImplementedError

        def scaled_inside(self, i: Inst) -> bool:
            raise NotImplementedError

        # ---- sketches.py
        def count_end_t(self, v: exp.Expr, end: Literal["low", "high"]) -> exp.Expr:
            raise NotImplementedError

        def sketches_of(self, i: Inst) -> tuple[Approximate, ...]:
            raise NotImplementedError

        # ---- state_rows.py
        def day_spans_t(self, name: str, at: int | None = None) -> exp.Expr:
            raise NotImplementedError

        def valued_rel_t(self, f: Fact, as_: str) -> exp.Expr:
            raise NotImplementedError

        def keyed_t(self, f: Fact, per: str) -> exp.Select:
            raise NotImplementedError

        def in_life(self, i: Inst) -> bool:
            raise NotImplementedError

        def read_day_t(self, i: Inst, s: Piece, e: Piece) -> exp.Expr:
            raise NotImplementedError

        def bounds_t(self, i: Inst) -> tuple[exp.Expr, exp.Expr, exp.Expr]:
            raise NotImplementedError

        # ---- state_running.py
        def numbered_t(self, i: Inst, sql: Piece, names: list[str]) -> exp.CTE:
            raise NotImplementedError

        def summed_rows_t(self, insts: list[Inst], dims: list[str], columns: list[str]) -> tuple[exp.Select, list[str], list[str]]:
            raise NotImplementedError

        def state_key_t(self, x: str) -> exp.Expr:
            raise NotImplementedError

        def split_days_t(self, sql: Piece, looked: list[str], names: list[str], on: str, at: int | None = None) -> exp.Expr:
            raise NotImplementedError

        # ---- states.py
        def reading(self, i: Inst) -> tuple[Any, ...]:
            raise NotImplementedError

        def from_anchor(self, i: Inst) -> bool:
            raise NotImplementedError

        def piece_key(self, i: Inst) -> tuple[str, tuple[Unit, ...], exp.Expr, dt.date]:
            raise NotImplementedError

        def running(self, i: Inst) -> bool:
            raise NotImplementedError

        def summed(self, i: Inst) -> bool:
            raise NotImplementedError

        def recounted(self, i: Inst) -> bool:
            raise NotImplementedError

        def stages_merged(self, i: Inst) -> bool:
            raise NotImplementedError

        def first_piece_t(self, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def cap_day(self, i: Inst | None = None) -> dt.date:
            raise NotImplementedError

        def window_cap(self, i: Inst) -> dt.date:
            raise NotImplementedError

        def first_end(self, i: Inst, first: dt.date, last: dt.date) -> dt.date:
            raise NotImplementedError

        def _reach_back(self, i: Inst, end: dt.date | None) -> dt.date | None:
            raise NotImplementedError

        def held_t(self, f: Fact) -> list[exp.Alias]:
            raise NotImplementedError

        def census_t(self, x: Piece, minutes: int, first: bool) -> exp.Expr:
            raise NotImplementedError

        def uncapped_end_t(self, f: Fact) -> exp.Expr:
            raise NotImplementedError

        def axis_ends_t(self, f: Fact) -> list[exp.Expr]:
            raise NotImplementedError

        def capped_t(self, f: Fact, x: Piece) -> exp.Expr:
            raise NotImplementedError

        def in_force_t(self, name: str, gaps: bool = False) -> exp.Expr:
            raise NotImplementedError

        def moved_end_t(self, e: Piece, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def data_start_t(self, f: Fact) -> exp.CTE:
            raise NotImplementedError

        def segments_t(self, name: str, f: Fact, grains: tuple[Unit, ...], base: exp.Expr, end: dt.date) -> exp.CTE:
            raise NotImplementedError

        # ---- strata.py
        def stratum_t(self, i: Inst) -> list[exp.Expr]:
            raise NotImplementedError

        def kind_of(self, i: Inst) -> NoiseKind:
            raise NotImplementedError

        def kind(self, i: Inst) -> SampleKind:
            raise NotImplementedError

        def quantile_of_rows(self, i: Inst) -> float | None:
            raise NotImplementedError

        def beyond_t(self, cte: str, rows: str, i: Inst, value: exp.Column) -> exp.CTE:
            raise NotImplementedError

        def beyond_enough_t(self, cte: str, i: Inst) -> exp.Expr:
            raise NotImplementedError

        def enough_t(self, value: exp.Expr, reads: Sequence[tuple[Inst, str, exp.Expr]], final: str, over_rows: bool) -> exp.Expr:
            raise NotImplementedError

        def reranked_t(self, i: Inst, cte: str, written: set[str]) -> list[exp.CTE]:
            raise NotImplementedError

        def why_not(self, i: Inst) -> str:
            raise NotImplementedError

        # ---- taken.py
        def taken_t(self, name: str) -> exp.Select:
            raise NotImplementedError

        # ---- trims.py
        def threshold_t(self, edge: exp.Expr) -> exp.Expr:
            raise NotImplementedError

        def trim_key_t(self, mod_name: str) -> exp.Column:
            raise NotImplementedError

        # ---- watermarks.py
        def mark_day(self, f: Fact) -> dt.date | None:
            raise NotImplementedError

        def mark_t(self, f: Fact) -> exp.Expr | None:
            raise NotImplementedError

        def known_t(self, f: Fact, day: dt.date | None = None, back: int = 0) -> exp.Expr:
            raise NotImplementedError

        def known_among_t(self, facts: Iterable[Fact | None | tuple[Fact, ...]], latest: bool = False, day: dt.date | None = None, back: int = 0) -> exp.Expr:
            raise NotImplementedError

        def known_of_t(self, i: Inst, day: dt.date | None = None, back: int = 0) -> exp.Expr:
            raise NotImplementedError

        def marked(self, i: Inst) -> bool:
            raise NotImplementedError

        def knows(self, i: Inst) -> bool:
            raise NotImplementedError

        def mark_ctes_t(self) -> list[exp.CTE]:
            raise NotImplementedError

        # ---- beside.py
        def fact_rows_t(self, f: Fact, columns: list[str], pieces: Sequence[object], conds: Sequence[Piece], dates: tuple[dt.date | None, dt.date | None], undated: bool) -> exp.Expr:
            raise NotImplementedError

        def known_rows_t(self, f: Fact, as_: str, days: tuple[dt.date | None, dt.date | None] = (None, None), undated: bool = False) -> exp.Expr:
            raise NotImplementedError

        # ---- total_rows.py
        def kinds_read(self, i: Inst) -> list[KindRead]:
            raise NotImplementedError

        def kind_columns(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def kind_conds_t(self, i: Inst) -> list[exp.Expr]:
            raise NotImplementedError

        # ---- versions.py
        def version_keys(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def version_filters(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def version_column(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def version_read(self, i: Inst) -> list[str]:
            raise NotImplementedError

        def record_columns(self, v: Versions) -> list[str]:
            raise NotImplementedError

        def version_alone(self, i: Inst) -> str | None:
            raise NotImplementedError

        def version_conds_t(self, i: Inst) -> list[exp.Expr]:
            raise NotImplementedError

        def versioned_t(self, f: Fact, columns: list[str]) -> exp.Expr | None:
            raise NotImplementedError

        # ---- window_ends.py
        def ends_t(self, i: Inst, cal: list[int], parts: bool = False) -> exp.Expr:
            raise NotImplementedError

        # ---- windows.py
        def window_days(self, i: Inst) -> tuple[exp.Expr | None, exp.Expr, bool]:
            raise NotImplementedError

        def window_frame(self, i: Inst) -> tuple[list[int], list[tuple[int, exp.Expr]], exp.Expr, exp.Expr]:
            raise NotImplementedError

        def window_ends(self, i: Inst) -> list[int]:
            raise NotImplementedError

        def window_rows(self, i: Inst, values: Sequence[tuple[Piece, str]], cal: list[int], other: list[tuple[int, exp.Expr]],
                        cond: Piece, t_: Piece) -> exp.Subquery:
            raise NotImplementedError

        def windowed_rows_t(self, i: Inst, values: Sequence[tuple[Piece, str]], key: exp.Column | None = None) -> exp.Select:
            raise NotImplementedError
