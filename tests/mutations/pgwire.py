"""The mutations of the area `pgwire`: the PostgreSQL endpoint (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
SETTINGS = ("test_pgwire_settings.py",)
SELECTS = ("test_pgwire.py",)
OUTER = ("test_pgwire_outer.py",)
MUTATIONS: tuple[Mutation, ...] = (
    M("pgwire_day_of_the_server", "pgwire", "pgwire/answer.py",
      "**({AS_OF: day} if (day := state.session.settings.get(AS_OF)) else {}), ",
      "",
      "SET as_of is taken and shown, and every answer still counts to the server's day", SETTINGS),
    M("pgwire_local_stays", "pgwire", "pgwire/settings.py",
      "self._put(self.kept if commit else self.before)",
      "self._put(self.session.settings.copy() if commit else self.before)",
      "a day of SET LOCAL stays after its transaction: the next report of a pooled connection is as of it", SETTINGS),
    M("pgwire_distinct_on_read_past", "pgwire", "pgwire/clauses.py",
      'exp.Distinct: ("expressions",),',
      'exp.Distinct: ("expressions", "on"),',
      "DISTINCT ON (country) gives a row per country and channel", SELECTS),
    M("pgwire_top_empty_last", "pgwire", "pgwire/plans.py",
      "        if o.nulls_first:",
      "        if o.nulls_first and o.source in keys:",
      "a top 2 leaves out the country without a value, which PostgreSQL puts first when descending", OUTER),
    M("pgwire_empty_equals", "pgwire", "pgwire/over.py",
      "return None if x is None or y is None else f(x, y)",
      "return f(x, y) if x is not None and y is not None else False",
      "NOT (r > 7) keeps the rows without a value: unknown taken for false", OUTER),
)
