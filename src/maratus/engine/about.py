"""What can be asked of the model, as data and as words: catalog, schema, a reference explained, a dimension's values."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..catalog import catalog, explain, markdown, request_schema
from ..catalog_steps import details, find, overview
from ..compiler import values_sql
from ..define import draft
from ..errors import QueryError
from ..topics import TOPICS, TopicName, short_schema, topic
from .core import EngineCore


class About(EngineCore):
    """What can be asked."""

    def catalog(self) -> dict[str, Any]:
        """Measures, dimensions and modifiers of the model as plain data: what can be asked and broken down by what; a
        dimension's values in the data (`known`) where the data profile has them."""
        return catalog(self.model, self._known())

    def overview(self) -> dict[str, Any]:
        """The first thing an assistant reads: the model's names, a line each, the short schema of a request and the topics that tell the rest. A few thousand
        tokens whatever the model's size (the names alone, then only the first, of a large one, which `find` searches)."""
        return overview(self.model, self._known(), self.profile.days if self.profile is not None else ())

    def find(self, text: str) -> dict[str, Any]:
        """The names of the catalog that hold the words of `text` in their name, synonyms, words or values, the nearest first."""
        return find(self.model, text, self._known())

    def details(self, names: Sequence[str]) -> dict[str, Any]:
        """All the catalog says of these names, a reference with modifiers written out as `explain` does."""
        return details(self.model, names, self._known())

    def topic(self, name: TopicName) -> dict[str, Any]:
        """The keys, functions and parts of the catalog of one subject (topics.py): what the short schema leaves out."""
        if name not in TOPICS:
            raise QueryError(f"topic: expected one of {', '.join(TOPICS)}, got {name!r}")
        return topic(self.model, name)

    def short_schema(self, *of: TopicName) -> dict[str, Any]:
        """The JSON Schema of a request without the model's names: the ten keys nearly every question needs, and those of the topics named."""
        return short_schema(self.model, *of)

    def _known(self) -> dict[str, tuple[str, ...]] | None:
        return self.profile.known() if self.profile is not None else None

    def request_schema(self) -> dict[str, Any]:
        """JSON Schema of a request to this model: only its measures, modifiers and dimensions can be named."""
        return request_schema(self.model)

    def explain(self, reference: str) -> str:
        """How a reference ("arpu@D7@no_whales") breaks down into base measures, and what each of them counts."""
        return explain(self.model, reference)

    def define_yaml(self, request: dict[str, Any]) -> str:
        """The measures the request defines (`define`) as entries of the model's `measures:`, in YAML: a draft for a person
        to add to the model, where someone owns them (docs/design/define.md). Refused as the request would be."""
        return draft(self.model, request)

    def describe(self) -> str:
        """The model as markdown for an assistant's system prompt: measures, dimensions, modifiers and the keys of a
        request, with the model's labels, synonyms, example values (the values in the data where the profile has them)
        and questions."""
        return markdown(self.model, self._known())

    def values(self, dimension: str, search: str | None = None, limit: int = 50, con: Any = None) -> list[tuple[Any, int]]:
        """(value, rows) of a dimension as they are in the data, the most frequent first; with `search`, the values that
        contain it, case aside. What an assistant reads before it writes a filter ("Germany" is "DE" here)."""
        return [(v, int(n)) for v, n in self._rows(values_sql(self.model, dimension, search, limit, self.tables, self.dialect), con)]
