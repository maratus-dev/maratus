"""The mutations of the area `funnels` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import CORE, Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- funnels (builder/funnels.py) ---
    M("funnel_within_open", "funnels", "builder/funnels.py",
      'reached = [t.compare(at_col(at[m - 1]), "<=", limit()) for m in',
      'reached = [t.compare(at_col(at[m - 1]), "<", limit()) for m in',
      "a step reached exactly at the end of `within` not counted", (*CORE, "test_funnel_modes.py")),
    M("funnel_level_off", "funnels", "builder/funnels.py",
      't.case([(t.compare(t.col("__level", "r", quoted=False), ">=", t.lit(step)), t.lit(1))])',
      't.case([(t.compare(t.col("__level", "r", quoted=False), ">", t.lit(step)), t.lit(1))])',
      "a funnel's step counts the keys that went past it, not those that reached it", (*CORE, "test_funnel_modes.py")),
    M("funnel_step_without_a_date", "funnels", "builder/funnels.py",
      '        terms.append(t.not_(t.is_null(t.col("__date", quoted=False))))', "        pass",
      "a row with a time and no date a step, where a measure beside the funnel reads such rows", ("test_funnel_modes.py",)),
    M("funnel_best_start_latest", "funnels", "builder/funnels.py",
      "best_order: list[exp.Ordered] = [t.ordered(t.fresh(best[0]), desc=True), t.ordered(t.fresh(best[1])),",
      "best_order: list[exp.Ordered] = [t.ordered(t.fresh(best[0]), desc=True), t.ordered(t.fresh(best[1]), desc=True),",
      "of starts that get as far, the latest is kept (its time to the step is another)", (*CORE, "test_funnel_modes.py")),
)
