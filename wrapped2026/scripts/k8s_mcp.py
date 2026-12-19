#!/usr/bin/env python3
"""Per-user 2026 MCP gateway usage -> raw/k8s_mcp.json.

Two brokers write to separate databases on the same Crunchy cluster:
``usage`` (schema ``broker``, af-mcp-platform) and ``opsusage`` (schema
``broker-ops``, af-mcp-ops-platform). Events are keyed by ``subject``, which is
the Keycloak ``connect``-realm user id, so they join through the identity map.

  pixi run python wrapped2026/scripts/k8s_mcp.py
"""

from __future__ import annotations

from k8s_common import WINDOW_SQL, load_identity_map, psql_json, write_source

NS, POD, CTR = "mcp", "mcp-pgsql-base1-r6k9-0", "database"
BROKERS = {
    "platform": {
        "db": "usage",
        "schema": "broker",
        "workload": "af-mcp-platform-broker",
    },
    "ops": {
        "db": "opsusage",
        "schema": "broker-ops",
        "workload": "af-mcp-ops-platform-broker",
    },
}


def events_sql(schema: str) -> str:
    # One row per subject; tool = method, MCP server = service.
    return f"""
with e as (select * from "{schema}".af_mcp_usage_events where ts {WINDOW_SQL}),
tools as (
  select subject, method, count(*) n,
         row_number() over (partition by subject order by count(*) desc, method) rk
  from e group by 1, 2),
months as (select subject, to_char(ts at time zone 'UTC', 'YYYY-MM') m, count(*) n from e group by 1, 2),
days as (
  select subject, (ts at time zone 'UTC')::date d, count(*) n,
         row_number() over (partition by subject order by count(*) desc, (ts at time zone 'UTC')::date) rk
  from e group by 1, 2)
select coalesce(json_object_agg(s.subject, json_build_object(
  'tool_calls', s.calls,
  'failures', s.failures,
  'state_changing_calls', s.state_changes,
  'distinct_tools', s.tools,
  'distinct_mcp_servers', s.services,
  'mcp_servers', s.service_list,
  'first_call', s.first_call,
  'last_call', s.last_call,
  'total_duration_s', s.dur_s,
  'top_tools', (select json_agg(json_build_object('tool', method, 'calls', n) order by rk) from tools t where t.subject = s.subject and rk <= 5),
  'calls_per_month', (select json_object_agg(m, n order by m) from months mo where mo.subject = s.subject),
  'busiest_day', (select json_build_object('date', d, 'calls', n) from days dd where dd.subject = s.subject and rk = 1)
)), '{{}}')
from (
  select subject, count(*) calls,
         count(*) filter (where outcome <> 'success') failures,
         count(*) filter (where action_type = 'state_change') state_changes,
         count(distinct method) tools, count(distinct service) services,
         array_agg(distinct service order by service) service_list,
         min(ts) first_call, max(ts) last_call,
         round((sum(duration_ms) / 1000.0)::numeric, 1) dur_s
  from e group by subject) s
"""


def feedback_sql(schema: str) -> str:
    # created_at is epoch seconds (double precision).
    return f"""
select coalesce(json_object_agg(reporter_subject, n), '{{}}') from (
  select reporter_subject, count(*) n from "{schema}".af_mcp_feedback_reports
  where to_timestamp(created_at) {WINDOW_SQL} group by 1) t
"""


def retention_sql(schema: str) -> str:
    return f"select json_build_object('earliest', min(ts), 'latest', max(ts), 'rows', count(*)) from \"{schema}\".af_mcp_usage_events"


def main() -> None:
    by_id = load_identity_map()["lookups"]["keycloak_id"]
    users: dict[str, dict] = {}
    unmapped: set[str] = set()
    queries, notes = [], []
    for label, b in BROKERS.items():
        ev_sql, fb_sql = events_sql(b["schema"]), feedback_sql(b["schema"])
        queries += [f"-- {label} ({b['db']})\n{ev_sql.strip()}"]
        events = psql_json(NS, POD, CTR, b["db"], ev_sql)
        has_feedback = psql_json(
            NS,
            POD,
            CTR,
            b["db"],
            f"select json_build_object('x', to_regclass('\"{b['schema']}\".af_mcp_feedback_reports') is not null)",
        )["x"]
        feedback = psql_json(NS, POD, CTR, b["db"], fb_sql) if has_feedback else {}
        if has_feedback:
            queries.append(f"-- {label} feedback\n{fb_sql.strip()}")
        ret = psql_json(NS, POD, CTR, b["db"], retention_sql(b["schema"]))
        notes.append(
            f"{label}: db={b['db']} schema={b['schema']} events {ret['earliest']} .. {ret['latest']} ({ret['rows']} rows, all-time)"
        )
        for subject in set(events) | set(feedback):
            un = by_id.get(subject)
            if un is None:
                unmapped.add(subject)
                continue
            rec = events.get(subject, {"tool_calls": 0})
            rec["feedback_reports"] = feedback.get(subject, 0)
            users.setdefault(un, {})[label] = rec

    path = write_source(
        "mcp",
        {
            "namespace": NS,
            "workload": "mcp-pgsql (Crunchy) / "
            + ", ".join(b["workload"] for b in BROKERS.values()),
            "db": "usage, opsusage",
            "queries": queries,
            "notes": " | ".join(notes)
            + (
                " | users[<unix>] has one block per broker ('platform', 'ops'). subject = Keycloak connect-realm user id."
                " tool = method, MCP server = service. failures = outcome != 'success'."
                " Usage events start 2026-08-26 (gateway launch / first retained row), so Jan-Aug 2026 is absent, not zero."
                " af_mcp_usage_daily rollup tables are empty, so raw events are the only record."
                " Unmapped subjects (2026-12-18 run): 4 connect-realm users with no unixname attribute (no AF account)"
                " and 2 ids absent from Keycloak (deleted users); together 29 events."
            ),
        },
        users,
        sorted(unmapped),
    )
    print(path, len(users), "users,", len(unmapped), "unmapped")


if __name__ == "__main__":
    main()
