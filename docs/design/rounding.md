# Design: the decimal places a measure is given with (`round`)

The rule is in SEMANTICS.md, section 5 ("Rounded values"); the key in docs/reference.md.

## Why

A sum of floats comes back as the database adds it: 0.1 + 0.2 is 0.30000000000000004, and in another order it is 0.3. So two databases differ in the
last digits, two runs of one database may, and `sort` with `limit` cuts between two rows that are equal to the cent by a digit nobody sees.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Power BI, the data types | Fixed decimal number: four places, "useful in cases where rounding might introduce errors"; RANKX over floats is "noticeably inaccurate", so change the type "or do a forced rounding by using ROUND" | a rounding the model declares; a rank reads the rounded values |
| DAX | `ROUND` in the measure, whole numbers of places; `FORMAT` and format strings only show | the measure's value is rounded, not only its text |
| LookML | `value_format`: "rounding occurs after the measure has been aggregated"; `ROUND(...)` written in `sql:` of a measure | after the aggregate, in the answer |
| Cube | `format: currency`; the documentation divides cents and casts to NUMERIC(16, 2) in the table | a format is the reader's |
| dbt, MetricFlow, Malloy | `round` in the SQL of the models and queries; nothing on a metric | nothing |
| Apache Ossie (OSI), the expression language | `ROUND(x, d)` breaks ties half away from zero, "best effort" on binary floats | the same tie |

## Decisions

1. **A key of the measure, `round: 2`, not a type.** A decimal type is the table's to declare (a sum of DECIMALs is exact already on every database); the model cannot
   change the column, it can say what the number means. Whole places from 0 to 6: the engine tells two sums of floats apart by 6 places everywhere else.
2. **Only the answer rounds.** A formula, a nested measure, a guard, a trim, a dimension from a measure, a share of it read the value as computed: a profit of
   rounded parts is wrong by a cent (1.004 - 0.996 is 0.01, of rounded parts 0). A formula that should be rounded has its own `round` (a request's formula: `round(x, 2)`, the same number).
3. **What the answer does with its rows reads the rounded value**: `sort`, `limit`, `others`, `having`, and `rank(x)`: two rows shown alike share a rank. Sorted
   by hidden digits, the rows shown would look out of order.
4. **A total is counted, then rounded**, as every total here is counted again: it can differ by a cent from the sum of the rows shown, as in DAX.
5. **`@delta` is rounded, `@share` and `@relative_change` are not**: they are ratios, no longer in the measure's unit; two places of a share are whole percents. The difference is that of the values
   as computed. The ends of an interval are rounded with the value, so that it stays between them.
6. **A half goes away from zero**, as SQL's `ROUND` of a decimal does on all seven databases, DAX's and OSI's. Not to even (banker's): nobody's `ROUND` on
   decimals does it, and the reader checks with a calculator.
7. **The same half on every database.** DuckDB's own `round(1.005, 2)` is 1.0, because 1.005 * 100 is 100.49999999999999; PostgreSQL through NUMERIC says 1.01; a sum
   falls on either side by the order it was added in. So the half is told in the value times 10^n rounded to 6 further places, then the whole number is divided by 10^n:
   the double nearest to the decimal, bit for bit the same. The result is a DOUBLE: exact to 15 significant digits, 10^13 with two places. A sum that needs more is a sum of
   DECIMALs, and needs no `round`.
8. **What reads the numbers on has them as computed**: a difference, changes, drivers, an experiment, the invariants. The parts of a rounded difference would not add up.
   A feature table, a series, a saved request are answers: rounded.

9. **`round(x, n)` in a formula is the same rounding**. It was the database's: `round(orders / 200, 2)` of 543 orders was 2.71 on DuckDB (2.715 is 2.71499999999999986 in binary)
   where the same measure with `round: 2` said 2.72, on 36 of the shop's 127 days. SQL's own answer is no rule here, for the seven databases do not agree on it. `n` is written as a number, from -15 to
   15: the digits a double holds.
10. **`floor`, `ceil` and `trunc` in a model's formula are read by it too**: floor(0.29 * 100) is 28 on every database, for the product is 28.999999999999996; a whole number met but for the last digit is that number. They
    are written `floor(x + 0.0000005)`, not `floor(round(x, 6))`: from about 10^12 on a double times 10^6 and back may be the one below, and floor would take 1 off a whole number. A request's formulas do not have these
    three. A cast to an integer, `//` and `%` stay the database's, as does everything in the SQL of a column, where an exact DECIMAL is to stay one.
11. **A note where rounded rows do not add up to the rounded total** (`TOTAL_ROUNDED`), decided from the numbers shown: docs/design/warnings.md.

12. **`units: {EUR: {round: 2}}`, not a `round` of the whole model**. The unit of a measure is known (`unit:`, model/units.py), so revenue, the average basket and the profit get
    their places from one line, and a price per item or a conversion of 0.0342 does not. A default of the model would give 0.03 for the conversion: the places belong to what is measured. It is a mapping per
    unit so that what else holds for a unit has a place. A formula of a request is left alone: it says what it wants itself.

Refused at load: on a count or a count of distinct values, on a formula whose value is true or false, text or a payback's step (nothing to round), other than 0 to 6 places
(to thousands: divide in the formula and say so in the label). A `define` of the request keeps the `round` of the measure it copies, unless it counts.

Not built: a `round` for the whole model (decision 12).
