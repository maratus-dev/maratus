"""The mutations of the area `joined`: a fact's columns through its joins (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
OWN = ("test_joined_columns.py",)
MUTATIONS: tuple[Mutation, ...] = (
    M("joined_inner_join", "joined", "joined_sql.py",
      'f" LEFT JOIN {rel[h.to]}',
      'f" JOIN {rel[h.to]}',
      "a line whose order is not there is lost from every total: 150 for 310", OWN),
    M("joined_repeats_double", "joined", "derived.py",
      "rows = joined_rows_sql(table, rows, joined, lambda h: _on_the_way(model, h, rel))",
      "rows = joined_rows_sql(table, rows, joined, lambda h: rel(h.to))",
      "an order written twice doubles its lines", OWN),
    M("joined_instant_lost", "joined", "model/joined.py",
      'out[f.table] = (out.get(f.table) or held(f.table)) | {f"{JOINED}{d}"}',
      "pass",
      "a moment of the joined table is read in the session's zone, not in the one asked", OWN),
    M("joined_read_is_left_out", "joined", "joined_sql.py",
      "anywhere = {name for of, name in read if of not in tables}",
      "anywhere = set[str]()",
      "a column a statement reads is taken for one it does not", OWN),
    M("joined_entity_unread", "joined", "unread_entity.py",
      'return False\n    around = s.parent',
      'return True\n    around = s.parent',
      "the person is taken out of a statement that reads it in a condition or a key", OWN),
    M("joined_key_of_the_row", "joined", "model/groups.py",
      "return Groups(name, of, per, read, columns,",
      "return Groups(name, of, per, per, columns,",
      "a table of persons is grouped by a column of the orders of the person's name", OWN),
    M("joined_quoted_path", "joined", "model/sources.py",
      '|"[^"./',
      '|"[^"/',
      "a quoted source with a dot in it reads a file of the machine", ("test_sources.py",)),
    M("joined_role_without_columns", "joined", "model/objects.py",
      "return self.columns.get(self.source(table), ())",
      "return self.columns.get(table, ())",
      "a role of a table has not the columns the model gave its rows", ("test_names_from_outside.py",)),
    M("joined_date_still_with_the_day", "joined", "features_scan.py",
      "names |= set(m.joined_to(table))           # a date",
      "pass           # a date",
      "features by a date read through a table of groups take the last day's for every day", ("test_joined_databases.py",)),
)
