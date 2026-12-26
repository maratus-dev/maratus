"""One way to ask why a number is what it is, for an assistant (the tool `why` of mcp_server.py): the engine's eight explanations under one name.

What is explained is the difference of two numbers. Which two: the request's period and the one before it (or `shift` away), the number as known when it was
sent and as known now (`sent`), or two requests (`end`). What is asked of it: `ask`. A parameter the question does not read is refused, never ignored."""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, assert_never, get_args

from .errors import Conflict, QueryError
from .result import Result

if TYPE_CHECKING:
    from .engine import Engine

Ask = Literal["groups", "mix", "dimensions", "tree", "definitions"]
ASKS: tuple[Ask, ...] = get_args(Ask)
SENT: tuple[Ask, ...] = ("groups", "dimensions")         # what may be asked of a number already sent
READS: dict[Ask, tuple[str, ...]] = {                   # the parameters each question reads
    "groups": ("dimension", "shift", "limit"), "mix": ("dimension", "shift", "volume"), "dimensions": ("dimensions", "shift", "volume"),
    "tree": ("dimensions", "shift", "volume", "depth", "branches"), "definitions": ("end", "split")}


def why(engine: Engine, ask: Ask, request: dict[str, Any], given: Mapping[str, Any]) -> Result:
    """The answer to `ask`; `given`: the other parameters, None where the caller left one out."""
    if ask not in ASKS:
        raise QueryError(f"ask: expected one of {', '.join(ASKS)}, got {ask!r}")
    x = {k: v for k, v in given.items() if v is not None}
    sent = x.pop("sent", None)
    _read(ask, x, sent is not None)
    if sent is not None:
        if ask == "dimensions":
            return engine.revision_drivers(request, sent, x.get("volume"), x.get("dimensions"))
        return engine.revision(request, sent, x.get("dimension"), x.get("limit", 10))
    match ask:
        case "groups":
            return engine.change_by(request, _dimension(ask, x), x.get("shift"), x.get("limit", 10))
        case "mix":
            return engine.mix_rate(request, _dimension(ask, x), x.get("shift"), x.get("volume"))
        case "dimensions":
            return engine.drivers(request, x.get("shift"), x.get("volume"), x.get("dimensions"))
        case "tree":
            return engine.drivers_tree(request, x.get("shift"), x.get("volume"), x.get("dimensions"), x.get("depth", 2), x.get("branches", 2))
        case "definitions":
            return engine.difference(request, x.get("end"), split=x.get("split"))
        case _:
            assert_never(ask)


def _read(ask: Ask, given: Mapping[str, Any], sent: bool) -> None:
    """Refuse what the question does not read: an answer that passed over `volume` would be taken for one that used it."""
    if sent and ask not in SENT:
        raise Conflict(f"ask {ask}: between a number as sent and as known now ask `groups` (with a `dimension`, a calendar key too: day tells which days the late "
                       "rows were for) or `dimensions` (which of them explain it)")
    reads = tuple(k for k in READS[ask] if not (sent and k == "shift"))
    if left := [k for k in given if k not in reads]:
        users = ", ".join(a for a in ASKS if left[0] in READS[a])
        raise Conflict(f"ask {ask} does not read `{left[0]}`" + (" with `sent`" if sent and left[0] == "shift" else "") + f": leave it out, or ask {users}; {ask} reads {', '.join(reads)}")


def _dimension(ask: Ask, given: Mapping[str, Any]) -> Any:
    if "dimension" not in given:
        raise QueryError(f'ask {ask}: give `dimension`, the one whose groups explain the change ("country"); `dimensions` finds which one does')
    if ask == "groups" and not isinstance(given["dimension"], str):
        raise QueryError("ask groups: `dimension` is one name; ask mix takes a pair of them")
    return given["dimension"]
