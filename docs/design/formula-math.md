# power, sqrt, ln, exp and text in a formula

- **Outside its domain a function is empty**, as a division by 0 is (SEMANTICS section 3): DAX's `DIVIDE` sets the precedent
  of an empty cell instead of an error; the databases disagree (an error, NaN or inf), so the engine decides. It holds for the
  model's formulas too: there the only change is from an error or NaN to empty.
- **One writing where one is possible**: `ln`, `exp` and `power` to a constant negative number read their argument once
  through `greatest` / `least` and `nullif`; `sqrt` and a general `power` need a CASE that writes it again. A request's formula
  holds at most 4 of them inside each other and counts each writing against `MAX_REFERENCES`.
- **Text** only as the branches of a CASE (DAX `IF`/`SWITCH` returning text; Cube's and LookML's `case` with labels), all
  branches text: one type per column. Refused where a number is needed (shares, comparisons, intervals, calculations over
  rows), allowed where text is plain (`having` by words, `sort`, totals).
