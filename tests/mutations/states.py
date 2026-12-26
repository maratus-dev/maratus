"""The mutations of the area `states` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import CORE, STATES, Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- states: rows of interval facts held on days (builder/states.py, state_rows.py) ---
    M("state_end_day_held", "states", "builder/state_rows.py",
      't.compare(eve(), ">=", rd())',
      't.compare(eve(), ">", rd())',
      "a row held at the end of its last day not counted on that day", (*CORE, *STATES)),
    M("state_days_held_off", "states", "builder/state_rows.py",
      "return t.plus(d.days_t(upper(), lower()), t.lit(1))",
      "return t.plus(d.days_t(upper(), lower()), t.lit(0))",
      "the days a row holds in a piece counted as a difference of dates (one day short)", (*CORE, *STATES)),
    M("state_average_whole", "states", "builder/state_rows.py",
      "return t.paren(t.plus(d.days_t(e(), s_base()), t.lit(1)))",
      "return t.paren(t.plus(d.days_t(e(), s_base()), t.lit(0)))",
      "`average` divides by the piece's days less one", (*CORE, *STATES)),
    M("state_any_day_start", "states", "builder/state_rows.py",
      't.compare(first(), "<=", e())',
      't.compare(first(), "<", e())',
      "a row that starts on a piece's last day is not held in it", (*CORE, *STATES)),
    M("changes_first_day_unfiltered", "states", "builder/state_rows.py",
      'where=t.piece(" AND ".join(carrying(f, src))))',
      'where=t.piece(" AND ".join(carrying(f, src)[1:2])))',
      "the first day of a fact of changes taken from a source row that carries no value", ("test_changes_fact.py",)),
    M("duration_whole_rows", "states", "builder/durations.py",
      't.case([(t.compare(starts, "<", first()), first())], t.fresh(starts))',
      "t.fresh(starts)",
      "a row that starts before the days read brings its whole time into them", ("test_durations.py",)),
    M("union_overlap_twice", "states", "builder/durations.py",
      "t.minus(hi(), before()))], t.lit(0))",
      "t.minus(hi(), lo()))], t.lit(0))",
      "the time two rows of one key hold at once counted twice", ("test_durations.py",)),
    M("before_by_the_time", "states", "builder/moments.py",
      "return dim.before and a_day(self.m.facts[str(dim.state)].date)",
      "return False",
      "a row that starts on a day is in force just before the time of the event that started it: no new users", ("test_before_the_day.py",)),
)
