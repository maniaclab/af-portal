#!/usr/bin/env python3
"""Per-user 2026 REANA usage -> raw/k8s_reana.json.

REANA (namespace ``reana``) keeps workflows in ``__reana.workflow`` with
``owner_id`` -> ``__reana.user_`` (e-mail, username). The Invenio side
(``public.oauthclient_useridentity``, method ``keycloak``) records the Keycloak
subject the user logged in with. Resolution order: e-mail, Keycloak subject,
then an exact unique full-name match against users.json (flagged ``name``).

  pixi run python wrapped2026/scripts/k8s_reana.py
"""

from __future__ import annotations

from k8s_common import (
    kubectl,
    load_identity_map,
    match_name,
    name_lookup,
    psql_json,
    write_source,
)

NS, CTR, DB = "reana", "db", "reana"
PASSWORD_ENV = "POSTGRES_PASSWORD"
USER = "reana"

# 'timestamp without time zone', written by REANA in UTC.
WINDOW = "w.created >= '2026-01-01' and w.created < '2027-01-01'"

# Longer runs are stuck workflows, not real work; cap each at this many seconds.
MAX_RUN_SECONDS = 10 * 24 * 3600

PER_USER_SQL = f"""
with w as (
  select w.*,
    -- Wall-clock run time; stopped workflows end at run_stopped_at.
    extract(epoch from coalesce(w.run_finished_at, w.run_stopped_at) - w.run_started_at) as raw_run_s,
    -- least() ignores NULLs, so keep never-started/unfinished workflows NULL explicitly.
    case when coalesce(w.run_finished_at, w.run_stopped_at) is null or w.run_started_at is null then null
         else least(extract(epoch from coalesce(w.run_finished_at, w.run_stopped_at) - w.run_started_at),
                    {MAX_RUN_SECONDS}) end as run_s
  from __reana.workflow w where {WINDOW}
), daily as (
  select owner_id, created::date as day, count(*) as n,
         row_number() over (partition by owner_id order by count(*) desc, created::date) as rk
  from w group by owner_id, created::date
), engine as (
  select owner_id, json_object_agg(type_, n) as by_engine
  from (select owner_id, type_, count(*) as n from w group by 1, 2) s group by owner_id
), per_user as (
  select owner_id,
    count(*) as workflows,
    -- 'deleted' overwrites the final status for >99% of workflows, so report
    -- only whether a workflow ran (has a start time), not whether it succeeded.
    count(*) filter (where run_started_at is not null) as ran,
    count(*) filter (where run_started_at is null) as never_started,
    coalesce(sum(run_s) filter (where run_s >= 0), 0) as cpu_seconds,
    max(run_s) as longest_cpu_seconds,
    count(*) filter (where run_s < 0) as negative_runtime,
    count(*) filter (where raw_run_s > {MAX_RUN_SECONDS}) as capped_workflows,
    count(distinct split_part(name, '_', 1)) as distinct_name_prefixes,
    min(created) as first_workflow, max(created) as last_workflow
  from w group by owner_id
)
select coalesce(json_agg(json_build_object(
  'email', lower(u.email), 'username', u.username, 'full_name', u.full_name,
  'kc_subs', (select coalesce(json_agg(distinct i.id), '[]')
              from public.accounts_user a join public.oauthclient_useridentity i on i.id_user = a.id
              where lower(a.email) = lower(u.email) and i.method = 'keycloak'),
  'workflows', p.workflows, 'ran', p.ran, 'never_started', p.never_started, 'by_engine', e.by_engine,
  'cpu_seconds', round(p.cpu_seconds), 'longest_cpu_seconds', round(p.longest_cpu_seconds),
  'negative_runtime', p.negative_runtime, 'capped_workflows', p.capped_workflows,
  'busiest_day', d.day, 'busiest_day_workflows', d.n,
  'first_workflow', p.first_workflow, 'last_workflow', p.last_workflow)), '[]')
from per_user p
join __reana.user_ u on u.id_ = p.owner_id
join engine e on e.owner_id = p.owner_id
left join daily d on d.owner_id = p.owner_id and d.rk = 1
"""

RETENTION_SQL = """
select json_build_object(
  'earliest_workflow', (select min(created) from __reana.workflow),
  'workflows_total', (select count(*) from __reana.workflow),
  'earliest_user', (select min(created) from __reana.user_),
  'users_total', (select count(*) from __reana.user_),
  'stale_backup_rows', (select count(*) from af_backup.workflow_stale_20261021))
"""


def reana_pod() -> str:
    return kubectl(
        "get",
        "pod",
        "-n",
        NS,
        "-l",
        "app=reana-db",
        "-o",
        "jsonpath={.items[0].metadata.name}",
    ).strip()


def main() -> None:
    pod = reana_pod()
    idmap = load_identity_map()["lookups"]
    names = name_lookup()
    rows = psql_json(
        NS, pod, CTR, DB, PER_USER_SQL, user=USER, password_env=PASSWORD_ENV
    )
    retention = psql_json(
        NS, pod, CTR, DB, RETENTION_SQL, user=USER, password_env=PASSWORD_ENV
    )

    users, unmapped, mapping = {}, [], {}
    for row in rows:
        email, username, full_name, subs = (
            row.pop(k) for k in ("email", "username", "full_name", "kc_subs")
        )
        un, method = idmap["email"].get(email), "email"
        if un is None:
            un, method = (
                next(
                    (
                        (idmap["keycloak_id"].get(s) or idmap["sub"].get(s))
                        for s in subs
                        if idmap["keycloak_id"].get(s) or idmap["sub"].get(s)
                    ),
                    None,
                ),
                "keycloak_sub",
            )
        if un is None:
            un, method = match_name(names, full_name), "name"
        if un is None:
            unmapped.append(email or username)
            continue
        if un in users:
            msg = f"two REANA accounts map to {un}"
            raise RuntimeError(msg)
        mapping[email or username] = {"unix_name": un, "method": method}
        users[un] = row

    notes = (
        "Workflows keyed by owner_id -> __reana.user_.email; mapped by e-mail, then Invenio keycloak "
        "subject, then exact unique full name (mapping[].method). "
        f"Retention: earliest workflow {retention['earliest_workflow']}; REANA was (re)deployed then, so "
        "nothing earlier exists. Over 99% of 2026 workflows have status 'deleted' (workspace retention / "
        "user cleanup), which overwrites the final state, so success/failure is not reported: 'ran' counts "
        f"workflows with a run start time, 'never_started' the rest. cpu_seconds = sum(coalesce(run_finished_at, run_stopped_at) - run_started_at) over workflows, treated as CPU-equivalent time (each workflow's duration summed, so parallel workflows add up); each workflow's duration is capped at {MAX_RUN_SECONDS} s (10 days) and capped_workflows counts how many hit the cap. "
        "Almost all volume is automated yadage RECAST scans (a few users submit tens of thousands), so "
        "workflow counts reflect scan size, not effort. af_backup.workflow_stale_20261021 holds 58 "
        "workflows stuck in running/pending that were cleaned up on 2026-10-21; they are still in "
        "__reana.workflow and counted once. reana-dev not extracted. Of the unmapped accounts, three log in "
        "through Keycloak 'connect' realm users that have no unixname (no AF account), and they own most of "
        "the RECAST volume, so per-user totals cover only a minority of all 2026 workflows."
    )
    path = write_source(
        "reana",
        {
            "namespace": NS,
            "workload": "deployment/reana-db",
            "db": DB,
            "queries": [PER_USER_SQL.strip(), RETENTION_SQL.strip()],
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
