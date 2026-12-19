#!/usr/bin/env python3
"""Per-user Keycloak logins in 2026 -> raw/k8s_keycloak.json.

Counts LOGIN events of human users (service accounts excluded) across all
realms. Connect-realm users map by Keycloak id; users of other realms map by
e-mail through the identity map. Keycloak keeps events for events_expiration
(15 days on every realm), so this covers only the last two weeks before the
extract.

  pixi run python wrapped2026/scripts/k8s_keycloak.py
"""

from __future__ import annotations

from k8s_common import WINDOW_SQL, load_identity_map, psql_json, write_source

NS, POD, CTR, DB = (
    "keycloak",
    "keycloak-prod-pgsql-base1-577b-0",
    "database",
    "keycloak-prod",
)

# One row per (user, client): login count and first/last login.
SQL = f"""
select coalesce(json_agg(row_to_json(t)), '[]') from (
  select r.name as realm, e.user_id, lower(u.email) as email, e.client_id,
         count(*) as logins,
         min(to_timestamp(e.event_time / 1000.0)) as first,
         max(to_timestamp(e.event_time / 1000.0)) as last
  from event_entity e
  join realm r on r.id = e.realm_id
  join user_entity u on u.id = e.user_id
  where e.type = 'LOGIN' and u.service_account_client_link is null
    and to_timestamp(e.event_time / 1000.0) {WINDOW_SQL}
  group by 1, 2, 3, 4
) t
"""

RETENTION_SQL = """
select json_build_object(
  'earliest_event', (select min(to_timestamp(event_time / 1000.0)) from event_entity),
  'events_expiration_s', (select json_object_agg(name, events_expiration) from realm))
"""


def main() -> None:
    idmap = load_identity_map()["lookups"]
    rows = psql_json(NS, POD, CTR, DB, SQL)
    retention = psql_json(NS, POD, CTR, DB, RETENTION_SQL)

    users: dict[str, dict] = {}
    unmapped: set[str] = set()
    for r in rows:
        un = idmap["keycloak_id"].get(r["user_id"]) or idmap["email"].get(
            r["email"] or ""
        )
        if not un:
            unmapped.add(f"{r['realm']}:{r['email'] or r['user_id']}")
            continue
        u = users.setdefault(
            un,
            {
                "logins": 0,
                "clients": {},
                "first_login": r["first"],
                "last_login": r["last"],
            },
        )
        u["logins"] += r["logins"]
        key = f"{r['realm']}/{r['client_id']}"
        u["clients"][key] = u["clients"].get(key, 0) + r["logins"]
        u["first_login"] = min(u["first_login"], r["first"])
        u["last_login"] = max(u["last_login"], r["last"])
    for u in users.values():
        top = sorted(u.pop("clients").items(), key=lambda kv: -kv[1])
        u["distinct_clients"] = len(top)
        u["top_clients"] = [{"client": c, "logins": n} for c, n in top[:3]]

    path = write_source(
        "keycloak",
        {
            "namespace": NS,
            "workload": "keycloak-prod (Crunchy keycloak-prod-pgsql)",
            "db": DB,
            "queries": [SQL.strip(), RETENTION_SQL.strip()],
            "earliest_data": retention["earliest_event"],
            "notes": (
                "LOGIN events only, service accounts excluded (CLIENT_LOGIN from af-mcp-broker-admin, "
                "connect-backend, owl-* dominate raw counts). Every realm has events_expiration=1296000 s "
                "(15 days), so data starts at earliest_data: these are NOT 2026 totals. Clients are "
                "'realm/client_id'. Connect-realm users mapped by Keycloak id, other realms by e-mail."
            ),
        },
        users,
        sorted(unmapped),
    )
    print(
        f"{path}: {len(users)} users, {len(unmapped)} unmapped, earliest {retention['earliest_event']}"
    )


if __name__ == "__main__":
    main()
