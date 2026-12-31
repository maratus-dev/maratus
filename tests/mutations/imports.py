"""The mutations of the area `imports`: models and SQL read from elsewhere (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    M("osi_dates_rows_by_a_dimension", "imports", "osi/write.py",
      "if self.date is not None or not self.metrics:", "if True:",
      "a fact dated by SQL is dated, read back from the core, by the day of the refund, a dimension", ("test_osi_import.py",)),
    M("osi_own_date_not_first", "imports", "osi/write.py",
      'f["name"] != self.date, "dimension" not in f', '"dimension" not in f',
      "the first time field, by which the core's reader dates the rows, is another date than the fact's own", ("test_osi_import.py",)),
    M("osi_instructions_as_caveat", "imports", "osi/read.py",
      "if text.startswith(CAVEAT) else None", "if text.startswith(CAVEAT) else text or None",
      "what another tool tells its assistant stands on every answer as the author's warning", ("test_caveats.py",)),
    M("draft_sorts_by_the_first_column", "imports", "drafts/answer.py",
      "return tuple(found.items()), count, note", "return tuple(found.items())[:1], count, note",
      "a query's LIMIT after ORDER BY a, b keeps, in the drafted request, any of the rows tied on a", ("test_drafts.py",)),
    M("left_join_always_said_inner", "imports", "drafts/missed.py",
      "if kept and not passed:", "if kept:",
      "a LEFT JOIN whose rows without a match a condition keeps (`IS NULL`) is called an INNER JOIN", ("test_easily_missed.py",)),
    M("view_named_as_its_table_counted_twice", "imports", "drafts/missed.py",
      "_Rows(s, tree, ctes[:i], db)", "_Rows(s, tree, ctes, db)",
      "a WITH that hides a table under its own name is counted over itself, not over the table", ("test_easily_missed.py",)),
    M("count_of_a_column_is_count_of_rows", "imports", "outside.py",
      "if not self.db.full(self.q.fact, column):", "if False:",
      "count(tip) is read as the count of the orders with no word of the orders without a tip", ("test_easily_missed.py",)),
)
