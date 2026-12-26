from datetime import date, timedelta

from second import Data, live

data = Data()
subs = data.subscriptions()
signup = {org: day for org, day in data.rows("organizations", "organization_id, signed_up_on") if date(2025, 1, 1) <= day <= date(2025, 9, 30)}
users: dict[int, set] = {org: set() for org in signup}
reports: set[int] = set()
for org, user, at, kind in data.rows("usage_events", "organization_id, user_id, occurred_at, event_type"):
    if org in signup and 0 <= (at.date() - signup[org]).days < 14:
        if user is not None:
            users[org].add(user)
        if kind == "report_run":
            reports.add(org)
result = []
for name, wanted in (("activated", True), ("not activated", False)):
    orgs = [o for o in signup if (len(users[o]) >= 2 and o in reports) == wanted]
    paying = sum(any(s["org"] == o and s["mrr"] > 0 and live(s, signup[o] + timedelta(days=90)) for s in subs) for o in orgs)
    result.append((name, len(orgs), paying, round(paying / len(orgs), 4)))
data.compare("q18", result)
