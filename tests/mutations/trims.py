"""The mutations of the area `trims` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import COHORTS, CORE, TRIMS, Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- the cut of a fact at a unit's exposure (derived.py) ---
    M("exposure_day_by_the_time", "trims", "derived.py",
      "{_day(fact.start('__f'), d)} >= {_day(at, d)} THEN",
      '{_day(t, d)} = {_day(at, d)} THEN',
      "a sale of the evening before the exposure, booked on the exposure day, is the variant's effect", ("test_experiments.py",)),
    M("exposure_day_alone", "trims", "derived.py",
      "{_day(fact.start('__f'), d)} >= {_day(at, d)} THEN",
      "{_day(fact.start('__f'), d)} = {_day(at, d)} THEN",
      "a sale before the exposure, booked the day after it, is the variant's effect", ("test_experiments.py",)),
    # --- trims and caps (builder/trims.py, statement.py) ---
    M("trim_top_inclusive", "trims", "builder/trims.py",
      't.compare(t.column("__s", "a"), ">", self.threshold_t(t.column("__qh", "q")))',
      't.compare(t.column("__s", "a"), ">=", self.threshold_t(t.column("__qh", "q")))',
      "an entity exactly at the quantile trimmed", (*CORE, *TRIMS)),
    M("trim_bottom_inclusive", "trims", "builder/trims.py",
      't.compare(t.column("__s", "a"), "<", self.threshold_t(t.column("__ql", "q")))',
      't.compare(t.column("__s", "a"), "<=", self.threshold_t(t.column("__ql", "q")))',
      "an entity exactly at the lower quantile trimmed", (*CORE, *TRIMS)),
    M("top_n_one_less", "trims", "builder/trims.py",
      't.compare(t.column("__rn", "a"), "<=", t.lit(mod.drop_largest))',
      't.compare(t.column("__rn", "a"), "<", t.lit(mod.drop_largest))',
      "drop_largest leaves out n - 1 entities", (*CORE, *TRIMS)),
    M("top_n_smallest", "trims", "builder/trims.py",
      't.ordered(t.column("__s"), True)',
      't.ordered(t.column("__s"))',
      "drop_largest ranks the smallest first", (*CORE, *TRIMS)),
    M("top_n_whole_answer", "trims", "builder/trims.py",
      't.window(t.func("row_number"), partition=[t.column(k) for k in ks],',
      't.window(t.func("row_number"), partition=[],',
      "drop_largest ranks over the whole answer, not in each row's group", (*CORE, *TRIMS)),
    M("trim_per_step", "trims", "builder/trims.py",
      '''life = tuple(k.name for k in self.by if k.kind == "life" or (k.name in self.q.per and k.name not in ends)    # nor within a group of a nested measure
                     or (own and k.name == self.q.entity_rows)
                     or (self.m.trial is not None and k.name == self.m.trial.name))''',
      "life = ()",
      "outliers ranked within each step of life: a whale left out only where it spends most", (*CORE, *TRIMS, *COHORTS)),
    M("trim_any_group", "trims", "statement_parts.py",
      'rs = [j for j, _ in s.keys if j in b.kept(self.trims.ranks[trim])]',
      'rs: list[int] = []',
      "an outlier of one group left out of every group (the join without the group's keys)", (*CORE, *TRIMS)),
    M("ranked_without_the_guard", "trims", "builder/trims.py",
      "if self.m.measures[rank.measure].guard is None or not self.q.ranks_guarded:",
      "if True:",
      "a trim ranks by the bare value of a measure whose guard shows none for that customer", ("test_ranked_by_guarded.py",)),
    M("cap_not_scaled", "trims", "statement_parts.py",
      '[t.alias(t.times(t.col(self.value_name(i), "r"), t.fresh(factor)), self.value_name(i)) for i in members]',
      '[t.alias(t.col(self.value_name(i), "r"), self.value_name(i)) for i in members]',
      "a cap that does not scale the capped entities' rows", (*CORE, *TRIMS)),
)
