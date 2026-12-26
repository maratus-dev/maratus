"""What to write where a model takes a plain name (a word of letters, digits and _) and was given another thing: a key of several columns, a column out of
a spreadsheet, a table in a schema. Each is said in the model another way, and the error names it."""
from __future__ import annotations

import re

PATH = re.compile(r"\w+(\.\w+){1,2}")


def _plain(value: str) -> str:
    """The plain name nearest to a name: `Client ID` -> client_id."""
    word = re.sub(r"\W+", "_", value).strip("_").lower()
    return word if word and not word[0].isdigit() else f"c_{word}".rstrip("_")


def _by_columns(what: str, plain: str, sql: str) -> str:
    """How a table's `columns` give a value of its rows a plain name; the table by its name where the error is about one."""
    table = m[1] if (m := re.match(r"table (\w+): ", what)) else "t"
    return f"`{table}: {{{f'key: {plain}, ' if what.endswith(': key') else ''}columns: {{{plain}: '{sql}'}}}}`"


def quoted_source(value: str) -> str:
    """The end of the error for a `source` with a space or another sign, which stands in double quotes; "" for what is no name of a table."""
    name = value.strip().strip('"')
    return f". A name with a space or another sign stands in double quotes, as in SQL: `source: '\"{name}\"'`" if re.fullmatch(r"\w[\w $#%&()+-]*", name) else ""


def instead(value: object, what: str) -> str:
    """The end of the error for a name that is not plain; "" where there is nothing better to say. `what`: the key it was given to (`table sales: key`)."""
    own = ": " not in what             # the name of a thing of the model itself, not of a table or a column of the database
    is_table = what.endswith(": table") or what == "table"
    if isinstance(value, (list, tuple)):
        if not value or not all(isinstance(c, str) and re.fullmatch(r"\w+", c) for c in value):
            return ""
        joined = " || ''-'' || ".join(value)
        if (join := re.search(r": joins\.(\w+)$", what)) is not None:
            return (f": a join goes by one column. Give both tables one made of the {len(value)}, by the same SQL over the columns of each, "
                    f"{_by_columns(what, 'pair', joined)}, and join by it: `{join[1]}: {{key: pair}}`, `joins: {{{join[1]}: pair}}`")
        if not what.endswith(": key"):
            return ""
        return (f": a key is one column, by which other tables join this one. Leave it out if none does; else make one of the {len(value)}, "
                f"{_by_columns(what, 'row_key', joined)}")
    if not isinstance(value, str) or not value.strip():
        return ""
    name = value.strip().strip('"')
    if is_table:
        if PATH.fullmatch(value):
            last = value.rsplit(".", 1)[1]
            return f": a table in a schema is named once, `tables: {{{last}: {{source: {value}}}}}`, and is {last} everywhere else"
        return f": letters, digits and _. A table of the database with another name is named once, `tables: {{{_plain(value)}: {{source: '\"{name}\"'}}}}`, and is {_plain(value)} everywhere else"
    if own:
        return ": letters, digits and _, the first no digit; words for people go into `description`"
    if PATH.fullmatch(value) or "(" in value:
        return ""
    return f": letters, digits and _. A column with another name gets a plain one on its table, {_by_columns(what, _plain(value), f'{chr(34)}{name}{chr(34)}')}"
