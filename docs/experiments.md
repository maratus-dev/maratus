# Experiments

An A/B test read the one right way. [Back to the README](../README.md).

An A/B test read by hand goes wrong in well-known ways: events counted instead of users, days before the exposure
counted, users who saw both variants kept, totals of arms of different sizes compared, each arm trimmed at its own
percentile, an interval read although the split itself is broken. A model declares its experiments, and a request
names one; the right reading is then the only one it can ask for (docs/design/experiments.md).

```yaml
experiments:
  new_checkout:
    table: exposures                 # who saw which variant when (several rows per customer are fine)
    entity: customer_id
    variant: variant
    exposed: exposed_at              # the first exposure starts the customer's life in the test
    control: control
    split: {control: 0.5, treatment: 0.5}   # the planned shares
    where: "experiment_id = 'new_checkout'"
    loaded_at: loaded_at            # optional: when a row was loaded, for `known_as_of` in a request
```

```python
engine.run({"experiment": "new_checkout", "measures": ["revenue@D14", "aov@D14"], "as_of": "2026-03-20"})
#   new_checkout  new_checkout.units  revenue  aov  revenue__lift  aov__lift  revenue__low ... revenue__lift_low  revenue__lift_high ...
#   control       ...
#   treatment     ...
# note: experiment new_checkout: a row per variant, each measure per unit from its exposure ...; sample ratio as planned (p = 0.1)
```

- The **unit** is the entity, and its life starts at its **first exposure**: the life windows count from it (`@D14`,
  the exposure day and the 13 after it, over the units that have lived them by `as_of`), and a measure without one
  counts from the exposure day to `as_of`; nothing before the exposure is read. A fact with `time` (its rows' moment)
  is read from the exposure's moment (a row timed before it is not counted, also when it is dated on that day or later);
  a fact with dates only counts the whole exposure day (`EXPOSURE_DAY`).
- A measure that adds up over units (revenue, orders, buyers) is read **per unit** exposed; a ratio (`aov`) as it is.
- `<measure>__lift` is the relative lift against the control, `m / m@control - 1`, with its interval from the units'
  own totals (the delta method; `"intervals": {"bootstrap": 200}` for the bootstrap). The control's row holds 0.
- A customer exposed to **two variants** is counted in none, and the note `VARIANTS_MIXED` says how many; exposed units
  that are no rows of the entity table are counted in `UNITS_UNKNOWN`.
- A trim (`revenue@D14@no_whales`) cuts every variant at **one threshold**, the quantile of their units together.
- The **sample ratio**: the units assigned to each variant against `split`, Pearson's chi-square; below p = 0.001 the
  note `SAMPLE_RATIO_MISMATCH` says the comparison must not be read (GrowthBook's and Eppo's threshold).
- **CUPED**: with `cuped: 14` in the experiment, each measure read per unit is also given adjusted by each unit's value
  of it in the 14 days before its exposure (Deng et al. 2013; one theta pooled over the variants, an indicator for the
  units that were not there before): `<measure>__cuped` and `<measure>__cuped_lift`, with intervals narrower by as much
  as the past explains the present; the chance imbalance of the arms before the test is taken out too.
- With `ends: 2026-03-31` in the model, a request as of a later day reads up to that day (note `EXPERIMENT_ENDED`).
- **Read every day?** An interval holds at 95 % for one reading at a planned size; read daily and stopped when it
  first leaves 0, it calls a null lift a win far more often. Before `ends` (or without it) the note `PEEKING` says so;
  with `sequential: 2000` the lifts' intervals are **always valid** (the mSPRT of Johari et al. 2017, tightest at 2000
  units, as GrowthBook's): wider, and right however often the test is read (note `SEQUENTIAL`).
- A request of an experiment is answered by `run`, `sql`, `compile` and the MCP server's `query`; `period`, `anchor`,
  `totals`, `sort`, `limit`, `@same_entities` (each unit is read from its own exposure on, with no answer periods to
  compare entities across) and a modifier that reads other days than the unit's own (a shift, `@total`) are refused
  with the reason. `known_as_of` is taken: the exposures (when the experiment has `loaded_at`) and the facts are read
  as loaded by that moment, as of its day.
