"""What `check` says of columns that look private by their names (an email, a phone, a token) in a table that declares no `private` (docs/design/private-columns.md).

A warning, never a default that hides: a name is a guess (`email` may be a company's own box), and a column hidden by a guess is a question answered with less than the
model says. A table with a `private` list has been thought about, and nothing is said of it."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from .data_types import Family, family
from .model import Model
from .model.private import home
from .model.refs import IDENT

# the last words of a column's name (user_email, c_first_name) -> what its values are kept as: `email_sent BOOLEAN` and `max_token INTEGER` hold nobody's
Kept = Literal["text", "text or number"]
LIKELY: dict[str, Kept] = {
    **dict.fromkeys(("email", "e_mail", "email_address", "e_mail_address", "first_name", "last_name", "full_name", "surname", "street_address", "home_address", "ip_address",
                     "password", "passwd", "pwd", "password_hash", "secret", "token", "api_key", "iban"), "text"),
    **dict.fromkeys(("phone", "phone_number", "telephone", "mobile_phone", "mobile_number", "passport", "passport_number", "ssn", "social_security_number", "card_number"), "text or number"),
}
RUN_TOGETHER = ("email", "password", "phonenumber", "firstname", "lastname", "fullname")      # userEmail, which a catalog may write in lower case; no other word ends so
FAMILIES: dict[Kept, tuple[Family, ...]] = {"text": ("text", "other"), "text or number": ("text", "number", "other")}


def looks_private(column: str, type_: str) -> bool:
    """Whether a column's name says that its values are somebody's own, or let one in, and its type can hold them."""
    name = re.sub(r"_?\d+$", "", column.lower()).strip("_")            # phone_2, email1
    kept = next((k for words, k in LIKELY.items() if name == words or name.endswith(f"_{words}")), "text" if name.endswith(RUN_TOGETHER) else None)
    return kept is not None and family(type_) in FAMILIES[kept]


def private_notes(model: Model, names: Mapping[str, str], catalog: Mapping[str, Mapping[str, str]] | None) -> list[str]:
    """A note for each table read that has such columns and no `private`. `names`: the tables of the model by the names the catalog (table -> column -> type) knows them by."""
    out: dict[str, str] = {}
    for t in names:
        table = model.source(t)
        kept = model.private.get(home(model, t), {})
        if home(model, t) in out or any(not x.why for x in kept.values()):
            continue
        found = sorted(c for c, type_ in (catalog or {}).get(names[t].lower(), {}).items() if c.lower() not in kept and IDENT.fullmatch(c) and looks_private(c, type_))
        if found:
            one = len(found) == 1
            out[home(model, t)] = (f"table {table}: {', '.join(found)} {'looks' if one else 'look'} private by {'its name' if one else 'their names'}, and the table declares no `private`: nothing keeps "
                                   f"{'it' if one else 'them'} out of an answer; if {'it is' if one else 'they are'}, write under `tables`: `{table}: {{private: [{', '.join(found)}]}}` "
                                   f"(what reads {'it' if one else 'one'} is then refused when the model is loaded)")
    return list(out.values())
