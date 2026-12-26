"""The mutations of the area `filters` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import CORE, Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- a request's filters (allowed.py): every measure reads them ---
    M("filter_between_open", "filters", "allowed.py",
      '(hi, "<=")',
      '(hi, "<")',
      "`between` read as half-open, the upper bound left out", (*CORE, "test_filter_tree.py")),
    M("filter_not_drops_empty", "filters", "allowed.py",
      'parts.append(t.paren(t.or_(t.is_null(t.fresh(x)), t.not_(dialect.one_of_t(t.fresh(x), [_lit_t(v) for v in self.none_of])))))',
      'parts.append(t.not_(dialect.one_of_t(t.fresh(x), [_lit_t(v) for v in self.none_of])))',
      "`not` written as SQL's NOT IN, which drops the rows without a value (three-valued logic)", (*CORE, "test_filter_tree.py")),
    M("filter_gt_inclusive", "filters", "allowed.py",
      '(self.above, ">")',
      '(self.above, ">=")',
      "`gt` read as at least", (*CORE, "test_filter_tree.py")),
)
