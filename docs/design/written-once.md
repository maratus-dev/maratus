# Design: what a statement reads several times is written once

The evidence is four of the fields in `bench/`: a question of the ads field over five values of a parameter read its file, and
numbered its rows, five times; one of the finance field with four nested measures made the same groups four times. Nothing here changes an answer.

## The rule

An inner statement (the groups of a nested measure, the answer for one value of a parameter, a total row) is compiled as if it stood alone, which is what
makes its meaning easy to state. It therefore writes the CTEs it needs again. After the statement is assembled, `written_once.py` moves the CTEs that say
the same thing into the outermost `WITH`:

- two CTEs are the same when they are written alike and the CTEs they read are the same ones (a name alone says nothing: `p0` of one inner
  statement is not `p0` of another);
- the CTEs of a fact's rows (`f_...`) that differ only in the columns they keep become one with the columns of all, unless one name is two
  different columns;
- a table of groups that several joins read (`SELECT ... GROUP BY ...` in FROM) becomes a CTE;
- a CTE of the outermost `WITH` keeps its name (the statement `run` sends reads some of them beside the answer), a CTE that reads itself, one inside an
  expression of a row, and one whose name the model's own SQL has stay where they are;
- a CTE moves with every CTE it reads, though one of them has a single copy: two equal CTEs of one `WITH` read the same one. (Until the evening of 23 Dec 2026
  it did not: a trimmed measure beside its total over a dimension, with a total row, read a CTE that was not in scope, and DuckDB refused the statement.)

After the move each name read anywhere in the statement is looked up again by the rules of SQL alone, apart from the code that moved it: it must be the CTE it
was before, or the copy that stands for it, and a name that was a table of the database must still be one. A statement that fails this is left as it was; in the
tests it is an error (`STRICT`), so it is seen.

DuckDB computes a CTE read in several places once. It also has an optimizer of its own for equal parts of a plan (`common_subplan`), which found
none of the cases below. The other databases keep the statement as it was: ClickHouse and Trino compute a CTE at each reading, PostgreSQL loses the
statistics of a table behind a CTE it materializes; whether it pays there is to be measured (`writes_once`).

## Numbers

DuckDB 2.0.1, 4 threads, 4 GB, seconds; the rows of every request of the four fields (ads, finance, staff, logistics) were compared before and after.

| request | before | after | why |
|---|---:|---:|---|
| finance q17, four nested measures by one key | 1.6 | 0.6 | the rows of the fact and the groups are made once |
| logistics q11, two nested measures | 1.2 | 0.7 | the same |

On the ads field a question by the five values of a parameter reads its file, and numbers its rows, once for five times: about a fifth of the time.

## Windows of whole months

The rows a window over dates may read are added up by day before they meet the windows. By month, quarter or year, `last(n, month)` and `to_date(year)`
start and end with a month, but for the one window that ends inside a month (`as_of`): they are added up by month, the days that window takes of the month it
starts in apart (`step_day_t`, on every database). Flights chronically late five months running, over 14.6 million flights: 77 to 87 s before,
10.7 s after (logistics q11, the second request).

## A date made of text

`strptime(x, format)` of a model stops the statement at a text that is no date, so DuckDB calls it for every row; `try_strptime` cannot stop it and is
called once per entry of a column's dictionary. DuckDB's statement therefore has `coalesce(try_strptime(x, format), strptime(x, format))`
(`dialect_dates_of_text.py`): the same values and the same error. On 26 million rows with twelve months written as text the conditions of a period take
1.6 s for 4.6 s (2 threads); the questions of the staff field:

| request | before | after |
|---|---:|---:|
| q01, headcount by department | 2.6 | 1.1 |
| q02 | 5.7 | 3.3 |
| q06 | 5.6 | 1.9 |
| q17, a year's difference of the headcount | 14.2 | 7.9 |
| q19 | 26.1 | 13.7 |
| q20 | 8.6 | 2.9 |

(One run each. A part of q17, q19 and q20 is the CTEs written once.)

## The first and the last value of a group

A table of groups takes a `first` or `last` value by `first_value` over the rows of the group, sorted, on six databases. DuckDB has the aggregate
`first(value ORDER BY ...)`, which keeps one row a group (`ordered_first`); the order is the same text, so ties and empty values are decided alike. Over the 1.1
million rows of the expense budget and its 183 agencies: 0.24 s for the window, 0.03 s for the aggregate (4 threads); finance q17 0.6 s before, 0.4 s after.
