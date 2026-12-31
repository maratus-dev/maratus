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
    M("filter_case_of_the_column_only", "filters", "allowed.py",
      't.lit(v if self.cased else small(v))',
      't.lit(v)',
      "`case_sensitive: false` lowers the column and leaves the request's text as it was written", ("test_request_words.py",)),
    M("filter_not_whatever_the_case_drops_empty", "filters", "allowed.py",
      'return t.paren(t.or_(t.is_null(t.fresh(x)), t.not_(dialect.one_of_t(read(), list(texts)))))',
      'return t.not_(dialect.one_of_t(read(), list(texts)))',
      "`not` with `case_sensitive: false` written as SQL's NOT IN, which drops the rows without a value", ("test_request_words.py",)),
    M("filter_ends_swapped", "filters", "allowed.py",
      'if k in named else None for k in ("gte", "lte")]',
      'if k in named else None for k in ("lte", "gte")]',
      "`gte` read as the upper end of `between`", ("test_request_words.py",)),
)
