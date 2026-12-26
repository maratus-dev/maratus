# Rows for declared values (`"fill": ["priority"]`)

"How many incidents of each priority" has no row for a priority nobody had, and the reader sees three priorities where there are
four. The engine knows the missing one when the model declares `values` (a closed list), and only then.

- **Asked for in the request, per dimension.** Power BI has it so ("Show items with no data", a switch of one field of a visual;
  `ADDMISSINGITEMS` in DAX). LookML fills by default and has `allow_fill: no`; here a default would add rows to every existing answer
  by a dimension with `values`. Cube and MetricFlow fill dates only. No new key: `fill` already says which rows without data are shown.
- **Taken as found, then filled.** The declared values join the rows found before the periods, the steps of life and the values of an
  axis are added, so one rule gives every combination its row (a month without any data has each priority). Two named dimensions cross.
  DAX keeps only the pairs a table has for two columns of one table; the engine reads no table for this, so name the one you want.
- **The request's conditions cut the values** (LookML turns filling off when the dimension is filtered, which loses the zero of
  `priority in (critical, low)`). A condition of `or` over several dimensions keeps a value when it may hold for some row.
- **Refused with `min_group`**: a value without rows is below any minimum, so the merge would hide it, or its 0 would say what the merge
  hides. Refused with `candidates`: a value the sample did not find would show 0 and have rows.
- **SQL.** The values are one CASE over a sequence of numbers, with the key itself as its other branch: the database gives the literals
  the key's type (an enum, a decimal), and the rows found are read once however many dimensions are named (`builder/listed.py`).
- Not built: bins of listed edges and booleans, whose values are known without `values` (LookML fills its `tier` and `yesno`).
