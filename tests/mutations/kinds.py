"""A mutation, the areas of them and the test files that several of them name."""
from __future__ import annotations

from dataclasses import dataclass

AREAS = ("filters", "conditions", "facts", "cohorts", "windows", "trims", "states", "lookups", "funnels", "statement", "calcs",
         "survival", "resolve", "dialect", "samples", "noise", "change", "fits", "features", "clock", "row_zones", "joined", "chart", "warnings", "pgwire", "imports")

CORE = ("test_engine.py", "test_differential.py")
COHORTS = ("test_cohorts.py", "test_cohort_groups.py", "test_invariants.py")
WINDOWS = ("test_shifted_windows.py", "test_window_keys.py", "test_window_before_event.py")
STATES = ("test_intervals.py", "test_states_in_context.py", "test_moments.py", "test_axis_states.py")
TRIMS = ("test_trims_per.py", "test_cap_ends.py")
SURVIVAL = ("test_survival.py", "test_survival_bands.py", "test_differential.py")


@dataclass(frozen=True, slots=True)
class Mutation:
    id: str
    area: str
    file: str                      # under src/maratus
    old: str
    new: str
    why: str                       # the misreading it stands for
    tests: tuple[str, ...]         # under tests/
    k: str | None = None           # pytest's -k, DuckDB only by default
    dialects: tuple[str, ...] = ("duckdb",)     # the dialects whose control statements tell "no effect"
    equivalent: str = ""           # why no request can tell the mutation from the code (a survivor shown equivalent)
