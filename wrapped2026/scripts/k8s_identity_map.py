#!/usr/bin/env python3
"""Build raw/k8s_identity_map.json: AF unix name -> identities other services use.

Source of truth is the Keycloak ``connect`` realm, which carries a ``unixname``
user attribute. The map lets other extracts join on Keycloak user id, e-mail,
username or federated-identity subject (CILogon/GitHub/ATLAS).

  pixi run python wrapped2026/scripts/k8s_identity_map.py
"""

from __future__ import annotations

import json
from collections import defaultdict

from k8s_common import RAW, load_users, psql_json

NS, POD, CTR, DB = (
    "keycloak",
    "keycloak-prod-pgsql-base1-577b-0",
    "database",
    "keycloak-prod",
)

SQL = """
select coalesce(json_agg(row_to_json(t)), '[]') from (
  select u.id, u.username, lower(u.email) as email,
    (select value from user_attribute a where a.user_id = u.id and a.name = 'unixname' limit 1) as unixname,
    (select coalesce(json_agg(json_build_object('idp', f.identity_provider,
             'sub', f.federated_user_id, 'name', f.federated_username)), '[]')
       from federated_identity f where f.user_id = u.id) as fed
  from user_entity u join realm r on r.id = u.realm_id
  where r.name = 'connect'
) t
"""


def main() -> None:
    af_users = load_users()
    rows = psql_json(NS, POD, CTR, DB, SQL)
    by_unix: dict[str, dict] = defaultdict(
        lambda: {"keycloak_ids": [], "emails": [], "usernames": [], "federated": []}
    )
    no_unix = 0
    for r in rows:
        un = r["unixname"]
        if not un:
            no_unix += 1
            continue
        e = by_unix[un]
        e["keycloak_ids"].append(r["id"])
        e["usernames"].append(r["username"])
        if r["email"]:
            e["emails"].append(r["email"])
        e["federated"].extend(r["fed"])

    # Reverse lookups other extracts need; a value that maps to two unix names is
    # ambiguous and is dropped rather than guessed.
    reverse: dict[str, dict[str, set]] = {
        k: defaultdict(set)
        for k in ("email", "username", "keycloak_id", "sub", "federated_username")
    }
    for un, e in by_unix.items():
        for v in e["emails"]:
            reverse["email"][v].add(un)
        for v in e["usernames"]:
            reverse["username"][v.lower()].add(un)
        for v in e["keycloak_ids"]:
            reverse["keycloak_id"][v].add(un)
        for f in e["federated"]:
            reverse["sub"][f["sub"]].add(un)
            if f["name"]:
                reverse["federated_username"][f["name"].lower()].add(un)
    ambiguous = {
        k: sorted(v for v, s in m.items() if len(s) > 1) for k, m in reverse.items()
    }
    lookups = {
        k: {v: next(iter(s)) for v, s in m.items() if len(s) == 1}
        for k, m in reverse.items()
    }

    in_af = sorted(set(by_unix) & set(af_users))
    out = {
        "_source": {
            "namespace": NS,
            "workload": "keycloak-prod-pgsql",
            "db": DB,
            "queries": [SQL.strip()],
            "notes": (
                f"Keycloak realm 'connect': {len(rows)} users, {no_unix} without a unixname attribute. "
                f"{len(in_af)} of {len(af_users)} users.json keys found. Keycloak username is never the unix name."
            ),
        },
        "users": {un: by_unix[un] for un in in_af},
        "lookups": lookups,
        "ambiguous": ambiguous,
        "af_users_missing": sorted(set(af_users) - set(by_unix)),
    }
    (RAW / "k8s_identity_map.json").write_text(
        json.dumps(out, indent=1, sort_keys=True)
    )
    print(
        out["_source"]["notes"],
        "| ambiguous:",
        {k: len(v) for k, v in ambiguous.items()},
    )


if __name__ == "__main__":
    main()
