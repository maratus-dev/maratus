"""The mutations of the area `resolve` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import CORE, Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- before() and after() of a relative period (model/refs.py) ---
    M("cut_from_the_periods_end", "resolve", "model/refs.py",
      "day = relative_span(words.period, as_of, cal)[0]",
      "day = relative_span(words.period, as_of, cal)[1]",
      "before(this month) keeps the days of this month before as_of, after(last 1 month) starts on its last day", ("test_relative_cuts.py",)),
    # --- references: share, delta, relative_change (resolve_compare.py) ---
    M("change_over_now", "resolve", "resolve_compare.py",
      "return exp.Paren(this=exp.Div(this=exp.Paren(this=delta), expression=exp.Nullif(this=then.copy(), expression=exp.Literal.number(0))))",
      "return exp.Paren(this=exp.Div(this=exp.Paren(this=delta), expression=exp.Nullif(this=now.copy(), expression=exp.Literal.number(0))))",
      "@relative_change divided by the current value, not the shifted one", (*CORE, "test_comparisons.py")),
    # --- a nested measure over a measure with a guard (resolve.py) ---
    M("guard_lost_per_group", "resolve", "resolve.py",
      "not of.funnel and of.guard is None and x.per not in GRAINS",
      "not of.funnel and x.per not in GRAINS",
      "a nested measure per a dimension or per entity leaves out the guard of the measure in its `of`", ("test_nested_guards.py",)),
    # --- a measure's `round` (rounding.py) ---
    M("rounded_as_the_database_does", "resolve", "rounding.py",
      "t.lit(STEADY_PLACES))\n    return",
      "t.lit(15))\n    return",
      "a half of a sum of floats goes down or up by the digits a database keeps: 1.005 to two places is 1.0", ("test_rounding.py",)),
    M("share_in_the_other_dimensions", "resolve", "resolve_compare.py",
      """numerator, denominator = others, [*others, scope_name("total", dims)]""",
      """numerator, denominator = others, [*others, scope_name("by", dims)]""",
      "share(country) divides by the country's own total over the other keys, not by the total over the countries", ("test_share_of_dimension.py", *CORE)),
    # --- power, sqrt, ln, exp of a formula outside their domain (domain.py) ---
    M("ln_of_zero", "resolve", "domain.py",
      'node.set("this", exp.Nullif(this=exp.Greatest(this=node.this.copy(), expressions=[_number(0)]), expression=_number(0)))',
      'node.set("this", node.this.copy())',
      "ln of 0 or less is the database's error, not empty", ("test_formula_math.py",)),
)
