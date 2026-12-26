"""The way from a fact's rows to a table for a measure with `via` (SEMANTICS section 1), worked out here from the fact's
own ways and the model's joins, not by the engine's loader."""
from __future__ import annotations

from maratus.model import Hop, Model


def ways(model: Model) -> dict[str, dict[str, tuple[Hop, ...]]]:
    """The model's routes, those of the facts read by another relationship replaced: the row of T is the row its role reaches
    from the fact, the tables after T are reached by T's own joins, and every table not behind T is reached as before."""
    out = dict(model.routes)
    for name, f in model.facts.items():
        if f.via is None:
            continue
        before = model.routes[f.via.of]
        chosen = dict(f.via.tables)
        now = {t: way for t, way in before.items() if not any(h.to in chosen for h in way)}
        for table, role in chosen.items():
            last = before[role][-1]
            now[table] = (*before[role][:-1], Hop(last.frm, last.column, table, str(model.tables[table])))
            todo = [table]
            while todo:
                t = todo.pop()
                for after, column in model.joins.get(t, {}).items():
                    now[after] = (*now[t], Hop(t, column, after, str(model.tables[after])))
                    todo.append(after)
        out[name] = now
    return out
