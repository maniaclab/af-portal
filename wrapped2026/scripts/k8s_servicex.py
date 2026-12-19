#!/usr/bin/env python3
"""Per-user 2026 ServiceX usage -> raw/k8s_servicex.json.

ServiceX (namespace ``servicex``) keeps requests in the bitnami Postgres
``servicex-postgresql``. ``requests.submitted_by`` points at ``users``, which
carries the e-mail and the OIDC ``sub``. That ``sub`` is a user id in the
Keycloak ``servicey`` realm, whose users federate from ATLAS IAM
(``atlas-oidc``). Resolution order: e-mail, ``servicey`` federated subject or
username matched against the ``connect`` realm, then an exact unique full-name
match against users.json (flagged as ``name``).

  pixi run python wrapped2026/scripts/k8s_servicex.py
"""

from __future__ import annotations

from k8s_common import (
    load_identity_map,
    match_name,
    name_lookup,
    psql_json,
    write_source,
)

NS, POD, CTR, DB = "servicex", "servicex-postgresql-0", "postgresql", "servicex"
USER, PASSWORD_ENV = "postgres", "POSTGRES_PASSWORD"
KC_NS, KC_POD, KC_CTR, KC_DB = (
    "keycloak",
    "keycloak-prod-pgsql-base1-577b-0",
    "database",
    "keycloak-prod",
)

SERVICEY_SQL = """
select coalesce(json_agg(json_build_object('id', u.id, 'email', lower(u.email),
  'fed', (select coalesce(json_agg(json_build_object('sub', f.federated_user_id,
                 'name', lower(f.federated_username))), '[]')
          from federated_identity f where f.user_id = u.id))), '[]')
from user_entity u join realm r on r.id = u.realm_id where r.name = 'servicey'
"""

# Timestamps are 'timestamp without time zone' written by the app in UTC.
WINDOW = "submit_time >= '2026-01-01' and submit_time < '2027-01-01'"

PER_USER_SQL = f"""
with r as (
  select * from requests where {WINDOW}
), input_bytes as (
  -- Input size of every file a request transformed successfully.
  select t.request_id, sum(f.file_size) as input_bytes
  from transform_result t
  join r on r.request_id = t.request_id
  join files f on f.id = t.file_id
  where t.transform_status = 'success'
  group by t.request_id
), daily as (
  select submitted_by, submit_time::date as day, count(*) as n,
         row_number() over (partition by submitted_by order by count(*) desc, submit_time::date) as rk
  from r group by submitted_by, submit_time::date
), per_user as (
  select r.submitted_by,
    count(*) as requests,
    count(*) filter (where r.status = 'complete') as requests_complete,
    count(*) filter (where r.status = 'canceled') as requests_canceled,
    count(*) filter (where r.status = 'bad_dataset') as requests_bad_dataset,
    coalesce(sum(r.files_completed), 0) as files_processed,
    coalesce(sum(r.files_failed), 0) as files_failed,
    coalesce(sum(r.total_bytes), 0) as output_bytes,
    coalesce(sum(r.total_events), 0) as events,
    coalesce(sum(ib.input_bytes), 0) as input_bytes,
    count(distinct r.did) as distinct_dids,
    count(distinct r.code_gen_image) as distinct_codegens,
    min(r.submit_time) as first_request,
    max(r.submit_time) as last_request
  from r left join input_bytes ib on ib.request_id = r.request_id
  group by r.submitted_by
)
select coalesce(json_agg(json_build_object(
  'email', lower(u.email), 'sub', u.sub, 'name', u.name,
  'requests', p.requests, 'requests_complete', p.requests_complete,
  'requests_canceled', p.requests_canceled, 'requests_bad_dataset', p.requests_bad_dataset,
  'files_processed', p.files_processed, 'files_failed', p.files_failed,
  'output_bytes', p.output_bytes, 'input_bytes', p.input_bytes, 'events', p.events,
  'distinct_dids', p.distinct_dids, 'distinct_codegens', p.distinct_codegens,
  'busiest_day', d.day, 'busiest_day_requests', d.n,
  'first_request', p.first_request, 'last_request', p.last_request)), '[]')
from per_user p
join users u on u.id = p.submitted_by
left join daily d on d.submitted_by = p.submitted_by and d.rk = 1
"""

RETENTION_SQL = """
select json_build_object(
  'earliest_request', (select min(submit_time) from requests),
  'min_request_id', (select min(id) from requests),
  'requests_total', (select count(*) from requests),
  'earliest_transform_result', (select min(created_at) from transform_result),
  'earliest_user_created', (select min(created_at) from users),
  'users_total', (select count(*) from users))
"""


def main() -> None:
    idmap = load_identity_map()["lookups"]
    rows = psql_json(
        NS, POD, CTR, DB, PER_USER_SQL, user=USER, password_env=PASSWORD_ENV
    )
    retention = psql_json(
        NS, POD, CTR, DB, RETENTION_SQL, user=USER, password_env=PASSWORD_ENV
    )

    servicey = {
        u["id"]: u for u in psql_json(KC_NS, KC_POD, KC_CTR, KC_DB, SERVICEY_SQL)
    }
    names = name_lookup()

    def resolve(email: str, sub: str, name: str) -> tuple[str | None, str]:
        if un := idmap["email"].get(email):
            return un, "email"
        sv = servicey.get(sub, {"email": None, "fed": []})
        if un := idmap["email"].get(sv["email"]):
            return un, "servicey_email"
        for f in sv["fed"]:
            if un := idmap["sub"].get(f["sub"]) or idmap["federated_username"].get(
                f["name"] or ""
            ):
                return un, "servicey_federated"
        if un := match_name(names, name):
            return un, "name"
        return None, "unmapped"

    users, unmapped, mapping = {}, [], {}
    for row in rows:
        email, sub, name = row.pop("email"), row.pop("sub"), row.pop("name")
        un, method = resolve(email, sub, name)
        if un is None:
            unmapped.append(email or sub)
            continue
        if un in users:
            msg = f"two ServiceX accounts map to {un}"
            raise RuntimeError(msg)
        mapping[email or sub] = {"unix_name": un, "method": method}
        users[un] = row

    notes = (
        "Requests keyed by users.id -> users.email/sub; sub is a Keycloak 'servicey' realm user id "
        "(ATLAS IAM federated). Mapped by e-mail, then servicey federated identity, then exact unique "
        "full name (see mapping[].method; 'name' matches are heuristic). "
        f"Retention: earliest request {retention['earliest_request']} (request ids start at "
        f"{retention['min_request_id']}, so older rows were purged; users exist since "
        f"{retention['earliest_user_created']}). Anything before ~2026-07-10 is missing. "
        "servicex-data-lifecycle-job (every 8 h, cutoff '2 days ago') and "
        "servicex-dataset-lifecycle-job (hourly, 24 h) call the app's lifecycle endpoints. "
        "output_bytes = sum(requests.total_bytes) as reported by transformers; input_bytes = "
        "sum(files.file_size) over successful transform_result rows. files_processed/files_failed "
        "are requests.files_completed/files_failed. Requests still running at extract time are included. "
        "Unmapped but likely the same person (first-name variant, same surname; NOT applied): "
        "zachariah.eberle@cern.ch -> zeberle, matt.foresi@cern.ch -> mforesi, "
        "adriana.sandra.cruz@cern.ch -> acruz. "
        "No other ServiceX instance found: servicex-token is a stateless token broker and mcp/servicex-mcp "
        "is a client."
    )
    path = write_source(
        "servicex",
        {
            "namespace": NS,
            "workload": "statefulset/servicex-postgresql",
            "db": DB,
            "queries": [
                PER_USER_SQL.strip(),
                RETENTION_SQL.strip(),
                SERVICEY_SQL.strip(),
            ],
            "notes": notes,
            "retention": retention,
            "mapping": mapping,
        },
        users,
        unmapped,
    )
    print(f"{path}: {len(users)} users, {len(unmapped)} unmapped")


if __name__ == "__main__":
    main()
