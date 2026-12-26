"""`Evaluator`, the second reference evaluator: one `_Query` per request."""
from __future__ import annotations

from typing import Any

from maratus.model import Model

from .data import Data
from .query import _Query
from .values import NotCovered


class Evaluator:
    """The second reference evaluator: `Evaluator(model, con, data=None).answer(request)`."""

    def __init__(self, model: Model, con: Any, data: Data | None = None):
        self.model, self.con = model, con
        self.data = data if isinstance(data, Data) else Data(model, con)

    def answer(self, req: dict[str, Any]) -> list[tuple[Any, ...]]:
        if (name := req.get("entity")) is not None and name in self.model.entities:      # one of the model's entities: its own model
            return Evaluator(self.model.entities[name], self.con).answer({k: v for k, v in req.items() if k != "entity"})
        return _Query(self.model, self.data, {k: v for k, v in req.items() if k != "entity"}).answer()


# Keep the module's not-covered paths explicit for the reader of a failure.
def _unsupported(name: str) -> NotCovered:
    return NotCovered(name)
