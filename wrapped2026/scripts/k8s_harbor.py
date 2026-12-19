#!/usr/bin/env python3
"""Per-user 2026 Harbor registry activity -> raw/k8s_harbor.json.

Harbor's ``core`` database (Crunchy cluster harbor-prod-1) keeps ``audit_log``
with a plain ``username``. Robot and anonymous accounts do almost all pulls, so
only pushes (create/artifact) and deletes by human accounts are per-user.

  pixi run python wrapped2026/scripts/k8s_harbor.py
"""

from __future__ import annotations

from k8s_common import WINDOW_SQL, load_users, psql_json, write_source

NS, POD, CTR, DB = "harbor", "harbor-prod-1-base1-thk9-0", "database", "core"

SQL = f"""
select coalesce(json_object_agg(username, json_build_object(
  'pushes', pushes, 'deletes', deletes, 'pulls', pulls,
  'distinct_repositories_pushed', repos, 'first_op', first_op, 'last_op', last_op)), '{{}}')
from (
  select username,
    count(*) filter (where operation = 'create' and resource_type = 'artifact') pushes,
    count(*) filter (where operation = 'delete' and resource_type = 'artifact') deletes,
    count(*) filter (where operation = 'pull') pulls,
    count(distinct split_part(resource, ':', 1)) filter (where operation = 'create' and resource_type = 'artifact') repos,
    min(op_time) first_op, max(op_time) last_op
  from audit_log
  where op_time {WINDOW_SQL} and username not like 'robot%' and username not in ('admin', 'anonymous')
  group by username) t
"""
RETENTION_SQL = "select json_build_object('earliest', min(op_time), 'rows', count(*)) from audit_log"


def main() -> None:
    af_users = load_users()
    rows = psql_json(NS, POD, CTR, DB, SQL)
    ret = psql_json(NS, POD, CTR, DB, RETENTION_SQL)
    users = {u: v for u, v in rows.items() if u in af_users}
    unmapped = [u for u in rows if u not in af_users]
    path = write_source(
        "harbor",
        {
            "namespace": NS,
            "workload": "harbor-core / harbor-prod-1 (Crunchy)",
            "db": DB,
            "queries": [SQL.strip()],
            "notes": (
                f"audit_log earliest row {ret['earliest']} ({ret['rows']} rows all-time); keyed by Harbor username "
                "(local accounts, not OIDC: oidc_user is empty). 2026 human activity is pushes by ivukotic and "
                "the 'maniaclab' CI account only; pulls are robot accounts and anonymous. admin/anonymous/robot$* excluded. "
                "Not a useful per-user 'wrapped' stat."
            ),
        },
        users,
        unmapped,
    )
    print(path, len(users), "users,", len(unmapped), "unmapped")


if __name__ == "__main__":
    main()
