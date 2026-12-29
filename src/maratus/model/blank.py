"""A model's YAML read, with a fact's `entity:` left blank told from a written `entity: null`.

YAML reads both as nothing. The written one says that the fact's rows are nobody's on purpose (undeclared.py); the blank one is a line nobody finished, so it is read
as no line at all, and `check` and the answers ask about it. The numbers are the same. Where the line could stand over another (a model that `extends`, a merge `<<`, a
key written twice) it is kept as it was: it takes that one's column away."""
from __future__ import annotations

from typing import Any

import yaml

NULL = "tag:yaml.org,2002:null"


def read_yaml(text: str) -> Any:
    """yaml.safe_load of a model's file, without the blank `entity:` of its facts."""
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        if "<<" not in text and not _value(node, "extends"):
            for facts in _value(node, "facts"):
                for _, fact in facts.value if isinstance(facts, yaml.MappingNode) else ():
                    if len(given := _value(fact, "entity")) == 1 and given[0].tag == NULL and given[0].value == "":
                        fact.value = [(k, v) for k, v in fact.value if k.value != "entity"]
        return loader.construct_document(node)
    finally:
        loader.dispose()


def _value(node: yaml.Node, key: str) -> list[yaml.Node]:
    """What a mapping has under a key, as many times as it is written."""
    return [v for k, v in node.value if k.value == key] if isinstance(node, yaml.MappingNode) else []
