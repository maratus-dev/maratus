# Columns no request may read (`private` of a table)

A table of customers holds e-mails, phones, names. An assistant, a web page or a BI tool that may ask anything of the model must not get them, and must not find
one out by asking (`filters: {email: ...}` tells whether somebody is a customer). A model that names no dimension over the column is not enough: the column
comes out of a distinct count's rows, of the entity's key in a list of rows, of a dimension somebody adds next year.

## What others do

| tool | what it hides | what stays |
|---|---|---|
| Snowflake, projection policy | a column cannot be projected | filters and joins on it |
| Power BI, object-level security | a column does not exist for a role; what refers to it does not either | nothing |
| Cube, `access_policy` with `member_level: {excludes}`, `public: false` | a member of the cube, per group | another member over the same column |
| LookML, `required_access_grants` | a field, per user attribute | another field over the same column |

Taken: the column, not the member over it, is what is named (Snowflake, Power BI), and what refers to it goes with it (Power BI), here by a refusal when the
model is loaded, so that nobody finds a report without its measure. Not taken from Snowflake: a filter on the column. Its own documentation names three ways round the
policy: a condition on one person's name, a join to an unprotected column that holds the same values, an error message that quotes a value. Each is closed here (decisions 2, 3 and 6):
a request comes from an assistant as often as from a colleague. Not taken: groups and
roles. The engine knows no users; who may see more gets another model (`extends`) or the database.

## Decisions

1. **What stays is what a number needs.** Count it (`count`, `count_distinct`, also of `lower(email)` and of `CASE WHEN paid THEN email END`, where it is handed on
   and decides nothing), join by it, tell rows apart by it (an entity's key, `previous_per`, `row_number`, sessions), ask whether it is there (`email IS NOT NULL`:
   the share of customers with an address is a real question, and the answer is not an address).
2. **A comparison is refused, the author's too** (`where: "email LIKE 'a%'"`). The model's owner may know what he does; the next change of the model is somebody else's.
   A flag made upstream (`is_company_mail`) says it on purpose.
3. **What is made of it is private, and what it joins.** A column of `columns`, `groups`, `union`, `sql` or `changes` made of it, the key of a session of it, the
   other side of a join: the same values under another name. They need not be listed; the error says why such a column is private. A query (`sql`) hands it on under
   its own name only, since after `email AS note` nothing in the model would tell.
4. **An entity known by a private key** is counted, has cohorts, trims and life windows. The rows behind a cell come without it, with the note `PRIVATE`; a list of its entities (a
   feature table per entity, the groups of a measure per entity) is refused.
5. **A request's `define`** may take a distinct count of the model and ask for its `max`: refused, since that shows one value.
6. **The words of the database** quote values (`Could not convert string 'ann@x.org' to INT64`, when a text key joins a number): an error of a statement that reads a
   private column is not repeated.
7. **The name of the column** is no secret where the model is a file beside the code: the statement (`result.sql`, `EXPLAIN` over the PostgreSQL endpoint, the HTTP example),
   the notes and `check` name it, never a value. The MCP server does not: its catalog says `private_column`, and a statement that reads one is not shown.
8. **A misspelt name hides nothing**, so it is looked for in the database when the engine is made (a warning) and by `check` (a problem).

9. **A list nobody wrote is asked for, not made up.** `check` names the columns whose names say so (`email`, `phone`, `api_token`, `first_name`; `private_names.py`) in a table without
   `private`, with the line to write. Not hidden by default: a name is a guess, and a dimension refused by a guess is a model that stops loading after a column is renamed. The type is asked
   too: `email_sent BOOLEAN` is nobody's address. A table with a list is taken as thought about, so a column its author left off is not named.

## What it is not

A guard against a leak **through a request**. The statement runs with the rights of its connection, a view under another name is not known to the model, stored samples and
rollups are tables of the database with columns of their own, and SQL written by hand in `controls` is the owner's. Small groups are another matter (`min_group`): a sum of one
customer is that customer's sum whoever he is. What must not be read at all is taken from the role of the connection, or left out of the table.

How: `model/reads.py` says of each column the model reads what for (its value, a link, a count); `model/private.py` follows the values and refuses. `tests/test_private.py`
tries every way out of the engine.
