"""The mutations of the area `survival` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import SURVIVAL, Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- survival and projected (survival.py) ---
    M("km_censored_as_lost", "survival", "survival.py",
      'return t.and_(t.compare(sc("k"), "=", t.lit(1)), t.not_(t.is_null(sc("p"))))',
      'return t.not_(t.is_null(sc("p")))',
      "Kaplan-Meier with the cohorts not old enough for a step counted as lost there (no censoring)", SURVIVAL),
    M("km_no_start", "survival", "survival.py",
      't.agg("count")), "=", t.lit(0)), first)],',
      't.agg("count")), "=", t.lit(0)), exp.Null())],',
      "survival(x, n) ignores n before the first step: the curve starts at 1", SURVIVAL),
    M("projected_from_start", "survival", "survival.py",
      't.func("coalesce", col("la"), t.lit(1.0)))',
      't.lit(1.0))',
      "projected(x) grows the last lived value by every share from the first step, not from that step on", SURVIVAL),
    M("band_one_sided_z", "survival", "survival.py",
      "z = NormalDist().inv_cdf(1 - (1 - level) / 2)",
      "z = NormalDist().inv_cdf(level)",
      "a 95% band with the one-sided z (1.645), not the two-sided one (1.96)", SURVIVAL),
    M("mack_sigma_n", "survival", "survival.py",
      't.func("nullif", t.minus(pairs(), t.lit(1)), t.lit(0))',
      't.func("nullif", pairs(), t.lit(0))',
      "Mack's sigma^2 over the pairs, not the pairs less one", SURVIVAL),
    M("tail_error_off_sigma", "survival", "survival_tail.py",
      'as_col(at("wy", "wx"), "wl")',
      'as_col(at("vy", "vx"), "wl")',
      "the standard error of a tail's factor read off sigma's line", ("test_survival_totals.py",)),
    M("total_steps_factors_apart", "survival", "projected_totals.py",
      't.times(t.times(_c(x, "c"), _c(y, "c")), _c(of_factor, "c"))',
      't.times(t.times(_c(x, "c"), _c(x, "c")), _c(of_factor, "c"))',
      "a total across steps with a factor's error of its own for each cohort, not one the cohorts share", ("test_survival_totals.py",)),
    M("axis_step_begun_is_lived", "survival", "builder/projections.py",
      't.plus(t.times(t.lit(n), t.paren(k)), t.lit(n - 1))',
      't.times(t.lit(n), t.paren(k))',
      "a week of an axis lived by a cohort on the week's first day", ("test_survival_axis.py",)),
)
