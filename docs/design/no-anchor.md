# Design: an entity without a birth date

The rule is in SEMANTICS.md, section 2; the key in docs/reference.md (`entity.anchor`, now optional).

## How others do it

An entity has no start of a life in MetricFlow (`entities`: a name, a type, an expression), Cube (a cube's primary key),
LookML and Malloy (a primary key): distinct counts and joins need the key alone. Where a life is read, its start is named
there: the first interaction of a retention report (Amplitude, Mixpanel), a date column in DAX. So `anchor` is asked for by
what reads it, not by the entity.

## Decisions

1. Without `anchor` everything that needs the key alone works, and what reads a life is refused with what to declare. Not
   a note and an empty value: with no anchor every cohort is empty, so the answer would be 0 everywhere and look like one.
2. Every entity of the table has a value of a dimension from a measure and of a feature, whatever `as_of`: nothing says
   it came later. With an anchor an entity whose anchor is empty has none; that rule is about a missing value of a declared
   date, not about a date nobody declared.
3. The refusal is of a measure that reads the life, not of the request's key: spend by `cohort_month` has its own date, a
   window around events its events, an experiment its exposure.
4. `anchors` without `anchor` is refused: a request that names none would have no day to count from, or silently another
   one. Name the default.
5. The words of a life leave the catalog and the request's JSON Schema, unless events can start one (`@each`).
