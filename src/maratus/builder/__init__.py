"""_Builder: the SQL pieces of one statement, one module per topic (see compiler.py's docstring).

Each topic is a mixin over _Core, which holds the attributes; its base _Declared (declared.py) declares, for the type
checker, the methods one topic calls on another. A new method another topic calls gets its declaration there too (mypy
says so). A method that writes SQL returns a tree (sqltree.py), and its name ends with `_t`."""
from __future__ import annotations

from .around import _Around
from .arrivals import _Arrivals
from .axis_states import _AxisStates
from .beside import _Beside
from .beyond import _Beyond
from .bootstrap import _Bootstrap
from .clock import _Clock
from .cohorts import _Cohorts
from .conditions import _Conditions
from .core import _Core
from .distinct import _Distinct
from .dormant import _Dormant
from .durations import _Durations
from .elapsed import _Elapsed
from .facts import _Facts
from .funnels import _Funnels
from .guests import _Guests
from .hours import _Hours
from .later import _Later
from .like import _Like
from .lookups import _leaves_out, _longest_life, _Lookups, _simple
from .moments import _Moments
from .noise import _Noise
from .observed import _Observed
from .once import _Once
from .parts import _Parts
from .peers import _Peers
from .projections import _Projections
from .quantile_groups import _QuantileGroups
from .reranked import _Reranked
from .samples import _Samples
from .sketches import _Sketches
from .sql import ADDITIVE_EMPTY, DAILY, REAGG, _is_calendar
from .state_rollups import _StateRollups
from .state_rows import _StateRows
from .state_running import _Running
from .states import _States
from .strata import _Strata
from .taken import _Taken
from .thresholds import _Thresholds
from .total_rows import _TotalRows
from .trims import _Trims
from .versions import _Versions
from .watermarks import _Watermarks
from .window_ends import _WindowEnds
from .windows import _Windows

__all__ = ["ADDITIVE_EMPTY", "DAILY", "REAGG", "_Builder", "_is_calendar", "_leaves_out", "_longest_life", "_simple"]


class _Builder(_Facts, _Beside, _Conditions, _Cohorts, _Dormant, _Trims, _States, _StateRows, _Once, _Running, _Arrivals, _AxisStates, _Durations, _Elapsed, _Hours, _Around, _Windows, _WindowEnds, _Lookups, _QuantileGroups, _Peers, _Like, _Later, _Funnels, _StateRollups, _Moments, _Watermarks, _Projections,
               _Samples, _Sketches, _Strata, _Noise, _Guests, _Distinct, _Thresholds, _Reranked, _Beyond, _Bootstrap, _Observed, _Parts, _Clock, _Taken, _Versions, _TotalRows, _Core):
    """The pieces of SQL of one statement (fact CTEs, conditions, keys, outliers, windows, states, rollups), and what it
    collects while they are written (notes, the rollups read, CTEs shared by several instances)."""
