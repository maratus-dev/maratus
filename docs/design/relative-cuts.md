# Relative dates in before() and after()

`before(date)` and `after(date)` took a written date only, while `period` counts back from `as_of` ("last 7 days"), so a measure of a
model such as "the revenue before this month" could not be written (23 Dec 2026).

What others do. Looker's filters take `before 3 days ago`, Cube's `start of 1 month ago`; DAX moves dates from TODAY() inside CALCULATE.

Decided:

- **The words of `period`, no new language.** `before(P)` and `after(P)` with P = `last [N] units` or `this unit`; P stands for its first
  day. So `before(d)` still excludes `d` and `after(d)` includes it: `before(this month)` leaves the month out, `after(last 3 months)` keeps the
  three complete months and every later row (`period: "last 3 months"` is the way to stop at their end).
- **Counted from the request's `as_of`**, as `period` is, not from the machine's today and not from a fact's watermark; `as_of: data`
  is a date by then. A model's own measure follows each request's day (each day's, in a series of snapshots).
- **One date.** Once dated, the cut is the same cut as a written one: same SQL, same refusals (`grain`, a state, an empty cut).
