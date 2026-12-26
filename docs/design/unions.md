# Design: a union of tables

The rules are in SEMANTICS.md, section 1; the keys in docs/reference.md (`table union`). From the fields: a job is started in
one log and resumed in another (its finish pairs with either), a player's progress is in six event tables, taxi trips in a table per service
(twelve measures and four sums of them for one question). A sum over several facts could be written as a formula; a distinct count of players
over all the logs, the first row, the row before, a funnel from one log to another could not: they need the rows together.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| DAX, UNION in a calculated table | the rows of both, repeats kept; the tables must have the same number of columns | UNION ALL; every part speaks of every column |
| Tableau, a union in the data source | columns matched by name, others empty, a column with the name of the table a row came from | the column that names the part; names as the default |
| Cube `sql`, LookML derived table, Malloy | `UNION ALL` written by hand in one dialect | nothing: that is the gap |
| MetricFlow, Snowflake, Databricks | a model or a view upstream; metrics of several sources added up | nothing |

## Decisions

1. **An entry of `tables`**, as a table of groups is: facts on it, dimensions, an entity, a bridge, joins, groups made of its fact, all by the rules
   they have. A union as a kind of fact would have needed each of them again.
2. **`columns` is the header**, a part maps only what differs. A column a part has no value for is written `null`: a column left out by
   mistake, or mistyped, is an error of the model or of the database, never a silent empty (Tableau's trap).
3. **Repeats are kept.** Two equal rows are two events; the engine cannot tell a retry from a second click. A row that is in two of the tables counts twice.
4. **An empty column takes its type from a part that has it**, by `(SELECT expr FROM that_table WHERE 1 = 0)`: the engine does not know the
   database's types, and a bare NULL in two parts of three is a text to PostgreSQL, which then refuses the third's date.
5. **Instants.** A column that is a column of instants in every part that has it is one of the union (`zoned` is not written on it). Where one part has
   local times, the instants of the others are read as local times in the parts: one column cannot be both.
6. **The union is read as a table of the database is** by `check`, the data profile, contracts and the probe of a filter's value; its size is the sum of its parts',
   its version their versions together. `known_as_of` cuts its rows by its fact's `loaded_at`, else each part's by the `loaded_at` of that part's fact;
   when only some have one it is refused.
7. **The last day of data** is that of the latest row of any part (`watermark: true`): a log that is no longer written must not end the others.

8. **A part that pauses or ends before the others is said**. The rows of the others hide it: the number is too small, not 0. The data profile
   reads the days of each part (one GROUP BY more of the same scan), and `DATA_GAP` and `DATA_ENDS` name the parts the answer counts, `gaps: empty` changes nothing
   for them. A part is left out of the note when a condition on `column` leaves it out of every measure (a filter, a `where` of texts through AND and OR); a condition
   the engine does not read leaves none out. An end is said when the others go on for a week more, or a day more for a part with rows on nine days of ten.

## Not built

- Values read through `{dimension}`s in a part's columns; a part made of a fact rather than of its table (its date and entity are two columns more).
- Removing repeats (a key of an event): an item of its own.
- A measure's rows are read from every part; the database leaves out the parts a filter on the part's name excludes.
