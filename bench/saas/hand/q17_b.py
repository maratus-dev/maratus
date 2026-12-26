from second import Data

data = Data()


def index(day) -> int:
    return day.year * 12 + day.month - 1


active_users: set[tuple[int, int]] = set()
active_orgs: set[tuple[int, int]] = set()
for org, user, at in data.rows("usage_events", "organization_id, user_id, occurred_at"):
    active_orgs.add((org, index(at)))
    if user is not None:
        active_users.add((user, index(at)))
result = []
for entity, table, columns, active in (
    ("organization", "organizations", "organization_id, signed_up_on", active_orgs),
    ("user", "users", "user_id, joined_on", active_users),
):
    born = data.rows(table, columns)
    for month in range(1, 10):
        cohort = [key for key, day in born if (day.year, day.month) == (2025, month)]
        shares = [round(sum((key, 2025 * 12 + month - 1 + k) in active for key in cohort) / len(cohort), 4) for k in (1, 2, 3)]
        result.append((entity, f"2025-{month:02d}", len(cohort), *shares))
data.compare("q17", result)
