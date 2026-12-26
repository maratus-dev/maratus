"""The peers of an entity (`peers: {alike_in: need, nearest: 40}`, docs/design/peers.md): the other entities most like it by a number, whose values
of a measure a dimension from a measure adds up or averages (a school beside the 40 schools of its kind nearest in need)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .error import ModelError
from .facts import Fact
from .quantile_bins import conditions_checked, conditions_loaded, own_value
from .refs import NESTED_AGGS, known_agg

if TYPE_CHECKING:
    from ..allowed import Allowed
    from .dimensions import Dimension
    from .objects import Model

MAX_NEAREST = 1000
PEER_KEYS = ("alike_in", "nearest", "within", "same", "among")
SHAPE = "{alike_in: need, nearest: 40}, maybe with `within` (the largest distance), `same` (dimensions with one value) and `among` (filters)"


@dataclass(frozen=True, slots=True)
class Peers:
    """Who the peers of an entity are, and how their values are put together (`agg`): the entities nearest to it by the number `alike_in`, every one as
    near as the `nearest`-th; at most `within` away; with its values of the dimensions `same`; that pass `among`. Never the entity itself."""
    agg: str
    alike_in: str
    nearest: int | None = None
    within: float | None = None
    same: tuple[str, ...] = ()
    among: tuple[tuple[str, Allowed], ...] = ()

    @property
    def reads(self) -> tuple[str, ...]:
        """The dimensions that choose the peers."""
        return (self.alike_in, *self.same, *(d for d, _ in self.among))

    def text(self) -> str:
        """In words: the 40 others nearest in need, at most 5 away, with the same kind, and with in_2019 > 0."""
        near = f"the {self.nearest} others nearest in {self.alike_in}" if self.nearest is not None else f"the others at most {self.within} away in {self.alike_in}"
        return (near + (f", at most {self.within} away" if self.nearest is not None and self.within is not None else "")
                + (f", with the same {' and '.join(self.same)}" if self.same else "") + (f", with {' and '.join(a.text(d) for d, a in self.among)}" if self.among else ""))


def load_peers(value: Any, agg: Any, what: str, beside: dict[str, Any]) -> Peers | None:
    """`peers` and `agg` of a dimension from a measure, their shape checked (the names: check_peers); None without them. `beside`: its other keys."""
    if value is None:
        if agg is not None:
            raise ModelError(f"{what}: agg puts together the values of `peers` ({SHAPE}); a value of the entity's own is the measure's")
        return None
    if not isinstance(value, dict) or (unknown := [k for k in value if k not in PEER_KEYS]) or not isinstance(value.get("alike_in"), str):
        raise ModelError(f"{what}: peers{f': unknown key {unknown[0]}' if isinstance(value, dict) and unknown else ''}: {SHAPE}")
    if other := next((k for k in ("per", "bins", "labels") if beside.get(k)), None):
        raise ModelError(f"{what}: {other} beside peers: peers are entities, and the value is a number")
    if (how := known_agg(agg, NESTED_AGGS)) is None:
        raise ModelError(f"{what}: peers need agg, how their values are put together: {', '.join(NESTED_AGGS)}, not {agg!r} (a rate over all of them together "
                         "is the sum of its one part divided by the sum of the other)")
    nearest, within, same = value.get("nearest"), value.get("within"), value.get("same", ())
    if nearest is None and within is None:
        raise ModelError(f"{what}: peers: give nearest (how many), within (how far at most), or both: {SHAPE}")
    if nearest is not None and (isinstance(nearest, bool) or not isinstance(nearest, int) or not 1 <= nearest <= MAX_NEAREST):
        raise ModelError(f"{what}: peers: nearest is a number of entities from 1 to {MAX_NEAREST}")
    if within is not None and (isinstance(within, bool) or not isinstance(within, (int, float)) or not 0 <= within < float("inf")):
        raise ModelError(f"{what}: peers: within is the largest distance in {value['alike_in']}, a number of 0 or more")
    names = (same,) if isinstance(same, str) else tuple(same) if isinstance(same, (list, tuple)) else (None,)
    if not all(isinstance(d, str) for d in names):
        raise ModelError(f"{what}: peers: same is a dimension or a list of them: the peers have the entity's values of them")
    return Peers(how, value["alike_in"], nearest, within, names, conditions_loaded(value.get("among"), f"{what}: peers"))


def check_peers(model: Model, dim: Dimension, fact: Fact) -> Dimension:
    """The dimension with the names of its `peers` checked, each one value of an entity (`fact`: as check_among)."""
    if dim.peers is None:
        return dim
    what = f"dimension {dim.name}: peers"
    for key, name in (("alike_in", dim.peers.alike_in), *(("same", d) for d in dim.peers.same)):
        own_value(model, name, fact, f"{what}: {key}")
    if model.dimensions[dim.peers.alike_in].value_type == "date":
        raise ModelError(f"{what}: alike_in: {dim.peers.alike_in} is a date; peers are told by a number")
    return replace(dim, peers=replace(dim.peers, among=conditions_checked(model, dim.peers.among, fact, f"{what}: among")))


def peers_spec(p: Peers) -> dict[str, Any]:
    """`peers` as the model writes it (for the catalog and a draft)."""
    return {"alike_in": p.alike_in, **{k: v for k, v in (("nearest", p.nearest), ("within", p.within)) if v is not None}, **({"same": list(p.same)} if p.same else {}),
            **({"among": {d: a.spec() for d, a in p.among}} if p.among else {})}


__all__ = ["MAX_NEAREST", "PEER_KEYS", "Peers", "check_peers", "load_peers", "peers_spec"]
