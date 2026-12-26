"""The mutations of the area `fits` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
LIFETIME = ("test_lifetime.py",)
MUTATIONS: tuple[Mutation, ...] = (
    M("lifetime_orders_not_days", "fits", "lifetime_request.py",
      "x = int(days) - 1\n",
      "x = int(days)\n",
      "the first purchase counted as a repeat one", LIFETIME),
    M("lifetime_age_from_last", "fits", "lifetime_request.py",
      "(today - int(first)) / size, n)",
      "(today - int(last)) / size, n)",
      "T counted from the last purchase (recency), not from the first", LIFETIME),
    M("lifetime_alive_without_repeat", "fits", "lifetime.py",
      "        if x == 0:\n            return 1.0\n",
      "        if x == 0:\n            return 0.0\n",
      "an entity without a repeat purchase taken as gone", LIFETIME),
    M("lifetime_gamma_not_scaled_back", "fits", "lifetime.py",
      "return Money(p, q, g * scale, -value - count * math.log(scale))",
      "return Money(p, q, g, -value - count * math.log(scale))",
      "gamma left in the unit of the values divided by their mean", LIFETIME),
    M("lifetime_money_likelihood_scaled", "fits", "lifetime.py",
      "return Money(p, q, g * scale, -value - count * math.log(scale))",
      "return Money(p, q, g * scale, -value)",
      "the log-likelihood of the divided values given as that of the values", LIFETIME),
    M("lifetime_unknown_entities_left_out", "fits", "lifetime_request.py",
      'return Dimension(name, fact.table, "", measure=name, per=UNIT, per_sql=unit.sql)',
      'return Dimension(name, ent.table, "", measure=name)',
      "the entity taken from the entity table, so that one it does not hold is left out", LIFETIME),
)
