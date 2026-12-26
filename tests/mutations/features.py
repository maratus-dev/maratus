"""The mutations of the area `features` (what a mutation is: tests/mutations/__init__.py). No control is a feature table, so these run
with --always-test."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
ONE_SCAN = ("test_features_one_scan.py",)
MUTATIONS: tuple[Mutation, ...] = (
    # --- the entity's rows (statement_ctes.py) ---
    M("empty_key_left_out", "features", "statement_ctes.py",
      "why.append(t.and_(t.not_(t.is_null(_c(k, final))), t.not_(t.in_query(_c(k, final), kept))))",
      "why.append(t.not_(t.in_query(_c(k, final), kept)))",
      "the row without an entity empty when no entity meets a condition: NULL NOT IN an empty list is true (the defect of 22 Dec 2026)",
      ("test_features_entity_rows.py",)),
    # --- the dates as a key of one scan (features_scan.py) ---
    M("one_scan_life_day_late", "features", "features_scan.py",
      "back = lived_day(i.life)",
      "back = lived_day(i.life) + 1",
      "a cohort has lived 7 days on its eighth: D7 a day late", ONE_SCAN),
    M("one_scan_refund_before_its_order", "features", "features_scan.py",
      'out.append((_c("__main"), "__d1"))',
      "pass",
      "a refund dated before its order known on the refund's day, when the order is not there yet: a leak", ONE_SCAN),
    M("one_scan_distinct_on_its_last_date", "features", "features_scan.py",
      't.alias(t.agg("min", _c("__i", "r")), "__i", quoted=False)',
      't.alias(t.agg("max", _c("__i", "r")), "__i", quoted=False)',
      "a distinct value counted from the last date it is seen on, not the first", ONE_SCAN),
    M("one_scan_as_of_in_a_condition", "features", "features_scan.py",
      "if first.measures[i.measure] != x or",
      "if",
      "a condition on {as_of} read with the last date's day for every date (the defect of 22 Dec 2026)", ONE_SCAN),
    M("one_scan_window_main_date", "features", "features_scan.py",
      't.paren(t.or_(t.is_null(_c("__m", "r")), t.compare(_c("__m", "r"), "<=", _c("__e", "d"))))',
      't.or_(t.is_null(_c("__m", "r")), t.compare(_c("__m", "r"), "<=", _c("__e", "d")))',
      "a condition of OR without its parentheses: a window's rows are in the windows of every other date (the defect of 22 Dec 2026)", ONE_SCAN),
)
