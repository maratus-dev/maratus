"""The mutations of the area `change` (what a mutation is: tests/mutations/__init__.py)."""
from __future__ import annotations

from .kinds import Mutation

M = Mutation
MUTATIONS: tuple[Mutation, ...] = (
    # --- the split in a request (model/splits.py) ---
    M("split_without_the_empty_group", "change", "statement_inner.py",
      "grouped: exp.Expr | None = None if x.split or not asked else t.and_(",
      "grouped: exp.Expr | None = None if not asked else t.and_(",
      "the rows without a grade in no group of a split: the parts miss the change by theirs", ("test_change_in_request.py",)),
    M("split_rest_kept", "change", "model/splits.py",
      'CANCELLED = 1e-10 ',
      'CANCELLED = 0.0 ',
      "the rest of doubles that cancel is the value of a mix or a rate, and has a share", ("test_change_in_request.py",)),
    M("split_mix_against_nothing", "change", "model/splits.py",
      '- ({rate}) - (({s1}) - ({s0})) * {mean}")',
      '- ({rate})")',
      "a group's mix not counted against the whole's ratio: a group that gains share raises the mix however low it pays", ("test_change_in_request.py",)),
    # --- the search's reading of a candidate (drivers.py) ---
    M("drivers_reads_every_candidate_per_entity", "change", "drivers.py",
      "if split_rows(replace(s, noise=None), got).parts is None:",
      "if False:",
      "a dimension left out for its number of groups still read per entity", ("test_change_noise.py",), k="reads_the_entities"),
    M("drivers_noise_never_read", "change", "drivers.py",
      'return f"{answers};\\n{noise}", [*got, *run(noise)]',
      "return answers, got",
      "the noise's statement compiled and not read: every driver without an interval", ("test_change_noise.py",)),
    M("drivers_date_part_as_dimension", "change", "drivers.py",
      "dim = model.dimensions.get(d)",
      "dim = model.dimensions[d]",
      "a part of a date (day_of_week) looked up among the model's dimensions", ("test_change.py",), k="part_of_a_date"),
    M("model_diff_day_of_one_measure", "change", "model_diff.py",
      'body = {**whole, "measures": [measure]}',
      'body = {**days.dated(model, {**(bodies[1] if any(c in own for c in flat) else bodies[0]), "measures": [measure]})[0]}',
      "the difference of one measure is as of the end of its own fact's data, not of the request's", ("test_model_diff.py",), k="as_of_its_data"),

    # --- one `why` for an assistant (why.py): no control asks through it, so this runs with --always-test ---
    M("why_passes_over_a_parameter", "change", "why.py",
      "    if left := [k for k in given if k not in reads]:", "    if left := [k for k in given if k not in reads and k == 'end']:",
      "a parameter the question does not read is passed over: a change by groups with a `volume` looks as if it used it", ("test_mcp_conversations.py",)),
)
