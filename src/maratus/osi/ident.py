"""Names of a document as plain names of a model (letters, digits and underscores)."""
from __future__ import annotations

import re
from typing import Any


def ident(name: str) -> str:
    """A name of the document as a plain name of the model (letters, digits and underscores)."""
    out = re.sub(r"\W", "_", str(name).strip().strip('"'))
    return out if re.match(r"[A-Za-z_]", out) else f"_{out}"


def primary_key(raw: dict[str, Any]) -> list[str]:
    """The primary key fields of a dataset, lower case (as field names resolve)."""
    return [str(k).lower() for k in raw.get("primary_key") or []]
