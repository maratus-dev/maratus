"""The end of a row by its fact's latest_end told from its own end (`ended_by: latest_end | itself` on a measure read on ends): OULAD's
completions (a registration still open when its course run is over) apart from its withdrawals (the student
unregistered). The shop's tickets, held at most to the end of the third day after their opening: of the 257 that end,
7 are closed at the very midnight that ends that day (a tie: their own end), 30 later on the day after it (the cap ends
them first, though their closing falls on the same day), 61 on a later day, and 43 are never closed. Every engine test
compares with SQL written by hand against the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build

AS_OF = "2026-04-30"
CAP = "CAST(opened_at AS DATE) + 3"
# the moment the cap ends a ticket (the midnight after its third day), whether it ends on its own first, and the day it ends
ENDS = """(SELECT t.*, cm, closed_at IS NOT NULL AND closed_at <= cm AS own,
                  CAST(CASE WHEN closed_at IS NULL OR cm < closed_at THEN cm ELSE greatest(closed_at, opened_at) END AS DATE) AS gone
           FROM (SELECT t.*, CAST(CAST(t.opened_at AS DATE) + 4 AS TIMESTAMP) AS cm FROM tickets t) t)"""


def _raw(**measures: dict) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["tickets"]["latest_end"] = CAP
    raw["measures"].update({
        "closed_own": {"fact": "tickets", "agg": "count", "read": "ended", "ended_by": "itself", "description": "tickets closed before the cap"},
        "closed_by_cap": {"fact": "tickets", "agg": "count", "read": "ended", "ended_by": "latest_end", "description": "tickets the cap ended"},
        **measures})
    return raw


def _rows(backend, raw: dict, q: dict) -> list[tuple]:
    return backend.query(Engine(build(raw), dialect=backend.name).compile(q).sql)


def test_the_data_tells_the_moment_from_the_day(con):
    """Ties at the cap's midnight, closings later on the same day, later days and open tickets: each a plausible wrong
    rule (by the day of the closing, `closed_at IS NULL`, a tie to the cap) gives other numbers."""
    tie, same_day, later, never = con.execute(f"""SELECT count(*) FILTER (WHERE closed_at = cm),
        count(*) FILTER (WHERE closed_at > cm AND CAST(closed_at AS DATE) = CAST(cm AS DATE)),
        count(*) FILTER (WHERE CAST(closed_at AS DATE) > CAST(cm AS DATE)), count(*) FILTER (WHERE closed_at IS NULL) FROM {ENDS}""").fetchone()
    assert tie > 0 and same_day > 0 and later > 0 and never > 0


def test_own_ends_and_ends_by_the_cap_by_month(con, backend):
    """Each month's ends split in two: the tickets closed before the cap ends them (a tie at its midnight too), and those
    the cap ends, open or closed later; together every end."""
    q = {"measures": ["closed_own", "closed_by_cap", "tickets_closed"], "by": ["month"], "as_of": AS_OF}
    got = _rows(backend, _raw(), q)
    want = con.execute(f"""SELECT date_trunc('month', gone)::DATE, count(*) FILTER (WHERE own), count(*) FILTER (WHERE NOT own), count(*)
                           FROM {ENDS} e WHERE gone <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(r[1:]) for r in got] == [tuple(r[1:]) for r in want] and len(got) >= 3
    assert sum(r[2] for r in got) > 0 and sum(r[1] for r in got) > 0


def test_by_a_dimension_and_with_a_filter_by_day(con, backend):
    """By the customer's country and day, in a period, with a filter: the flag is the row's, read wherever the row goes."""
    q = {"measures": ["closed_own", "closed_by_cap"], "by": ["day", "country"], "as_of": AS_OF, "period": ["2026-01-01", "2026-02-15"],
         "filters": {"country": ["DE", "US", "FR"]}, "fill": False}
    got = _rows(backend, _raw(), q)
    want = con.execute(f"""SELECT gone, c.country, count(*) FILTER (WHERE own), count(*) FILTER (WHERE NOT own)
                           FROM {ENDS} e JOIN customers c USING (customer_id)
                           WHERE gone BETWEEN DATE '2026-01-01' AND DATE '2026-02-15' AND c.country IN ('DE', 'US', 'FR')
                           GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert [tuple(r) for r in got] == [tuple(r) for r in want] and len(got) > 20


def test_with_its_own_where_and_a_modifier(con, backend):
    """`ended` and a measure's own `where` both hold; a share of the ends by the cap among all, as a formula."""
    raw = _raw(late_own={"fact": "tickets", "agg": "count", "read": "ended", "ended_by": "itself", "where": "hour(opened_at) >= 12"},
               cap_share={"expr": "closed_by_cap / nullif(tickets_closed, 0)"})
    got = _rows(backend, raw, {"measures": ["late_own", "cap_share"], "by": ["quarter"], "as_of": AS_OF})
    want = con.execute(f"""SELECT date_trunc('quarter', gone), count(*) FILTER (WHERE own AND hour(opened_at) >= 12),
                                  count(*) FILTER (WHERE NOT own) / count(*)
                           FROM {ENDS} e WHERE gone <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1""").fetchall()
    assert len(got) == len(want) == 2
    for g, w in zip(got, want):
        assert g[1] == w[1] and g[2] == pytest.approx(w[2], rel=1e-9)


def test_a_cap_alone_ends_every_row_by_it(con, backend):
    """A fact without an end of its own, only a latest_end (a trial of three days): `ended_by: latest_end` is every end."""
    raw = _raw()
    raw["facts"]["trials"] = {"table": "tickets", "from": "opened_at", "latest_end": CAP, "entity": "customer_id"}
    raw["measures"]["trials_over"] = {"fact": "trials", "agg": "count", "read": "ended", "ended_by": "latest_end"}
    got = _rows(backend, raw, {"measures": ["trials_over"], "by": ["month"], "as_of": AS_OF})
    want = con.execute(f"""SELECT date_trunc('month', CAST(opened_at AS DATE) + 4), count(*) FROM tickets
                           WHERE CAST(opened_at AS DATE) + 4 <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [r[1] for r in got] == [r[1] for r in want]


@pytest.mark.parametrize(("change", "message"), [
    ({"measures": {"x": {"fact": "tickets", "agg": "count", "ended_by": "latest_end"}}}, "ended_by picks the ends a measure read on ends counts"),
    ({"measures": {"x": {"fact": "tickets", "agg": "count", "read": "started", "ended_by": "itself"}}}, "not read: started"),
    ({"measures": {"x": {"fact": "orders", "agg": "count", "ended_by": "itself"}}}, "not an ordinary fact"),
    ({"measures": {"x": {"fact": "tickets", "agg": "count", "read": "ended", "ended_by": "late"}}}, "ended_by is latest_end"),
    ({"measures": {"x": {"fact": "subscriptions", "agg": "count", "read": "ended", "ended_by": "latest_end"}}}, "has no latest_end, so every end is its own"),
    ({"facts": {"trials": {"table": "tickets", "from": "opened_at", "latest_end": CAP, "entity": "customer_id"}},
      "measures": {"x": {"fact": "trials", "agg": "count", "read": "ended", "ended_by": "itself"}}}, "has none, only a latest_end"),
])
def test_refused_when_loaded(change, message):
    raw = _raw()
    for section, items in change.items():
        raw[section].update(items)
    with pytest.raises(ModelError, match=message):
        build(raw)
