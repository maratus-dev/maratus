# Design: fits over an answer's aggregates

The rules are in SEMANTICS.md, section 17.

## The gap

How many more purchases a customer will make, and whether it is still alive, needs a likelihood maximised over
iterations (BG/NBD), which SQL has no good way to run. The statistic it needs is small: for each customer the repeat
purchases, the last one and the age, and customers alike in all three are one row with a count.

## What others do

PyMC-Marketing and `lifetimes` (BG/NBD, Gamma-Gamma) take a table of one row per customer that the user writes in SQL or
pandas; BTYD (R) takes the same. None of the semantic layers read fits them. We take the same summary, counted by
the model (so that what a purchase is comes from a measure), and add the groups of `by`.

## Decisions

1. **A method of the engine, not a key of a request**: `engine.lifetime(measure, days, by, filters, as_of, money, unit)`.
   An answer's columns are SQL's; a fit is not.
2. **One ordinary request.** The model is extended with a measure per part of a history (days with a purchase, the first
   day, the last day, with `money` the value of the days after the first), each a dimension from a measure, and the
   request counts the entities by them (and by `by`): no row per customer leaves the database unless customers differ.
3. **What a purchase is** comes from the measure: its fact and its `where`; a day with purchases is one purchase (the
   papers merge the transactions of a day, else a split order would count as two).
4. **`by` and `filters` are of the entity** (its table, or a table it reaches): a condition on a purchase would choose the
   entities that have one such purchase and count all of their others, silently. One fit over all the entities read; the
   groups of `by` differ in their histories only. A separate fit per group is another request with `filters`.
5. **The fit** is maximum likelihood by Nelder-Mead over the logarithms of the parameters (no penalty, as the papers),
   in plain Python: the histogram has at most a few thousand rows. It refuses, and says why, where no entity repeats, the
   histories are all alike, a parameter runs to a bound or the search does not converge; fewer than 200 repeating
   entities, or a value that goes with the number of purchases (correlation above 0.3), is a note `LIFETIME_UNSURE`.
   The entity of a history is read from the fact's own key (a dimension per that column), not from the entity table:
   a row of an entity the table does not hold is a purchase of an entity all the same (the empty group of `by`). Money is
   fitted to the means divided by their mean, so that its unit changes only gamma and the values.
6. **The unit of time** is the week by default, as in the papers (the parameter alpha is in it).

## Checked

Against the CDNOW sample of Fader, Hardie and Lee (2005), 2 357 customers (the summary file of the `lifetimes`
package, not kept in the repository): r = 0.2426, alpha = 4.4135, a = 0.7929, b = 2.4258, log-likelihood -9582.43
(paper: 0.243, 4.414, 0.793, 2.426, -9582.4); for a customer with x = 2, t_x = 30.43, T = 38.86 the expected purchases
of the next 39 weeks are 1.226 and P(alive) 0.727. Gamma-Gamma on the same customers with a repeat purchase (946):
p = 6.25, q = 3.74, gamma = 15.45 (Fader and Hardie 2013: 6.25, 3.74, 15.44). The tests recover the parameters from
simulated customers (tests/test_lifetime.py).

## Holt and Holt-Winters: nothing added

The automatic choice exists: `forecast(x, n, holt, auto)` (and `smooth`, `damped`, `winters`) chooses the factors by the
least one-step error over a grid, in the one statement, and shows them in the columns `<measure>__alpha`, `__beta`,
`__gamma`, with which the plain request can be written (docs/design/forecasts.md, "Factors chosen"). A second step in
Python would only make the grid finer (0.1 now): no model asked for it.

## Not built

- Covariates, Pareto/NBD, BG/BB, a fit per group of `by`, a forecast per single customer (give a dimension that names the
  customer in `by`), intervals of the parameters.
