#!/usr/bin/env python3
"""BinderHub / JupyterHub launches per user, 2026 -> raw/k8s_jupyterhub.json.

Two sources:

* Thanos (kube-state-metrics) for every single-user pod the BinderHub hub ran
  in namespace binderhub during 2026: pods are named
  ``jupyter-<user>--<server>`` and labelled ``owner=<user>``; the hub uses the
  Connect authenticator, so ``<user>`` is the AF unix name.
* The hub's own SQLite DB (read-only, inside the hub pod) for what it still
  records: account creation, last activity and the repos users asked for.
  The DB was re-created on 2026-10-26, so it has no earlier history.

  pixi run python wrapped2026/scripts/k8s_jupyterhub.py
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

import arrow
from k8s_common import (
    WINDOW_END,
    WINDOW_START,
    kubectl,
    load_identity_map,
    load_users,
    map_identity,
    unescape_jhub,
    write_source,
)
from k8s_prom import pod_sessions, summarize_pods

NS = "binderhub"
SELECTOR = f'namespace="{NS}",pod=~"jupyter-.+"'

# Aggregate in SQL inside the hub pod; repo_url is the public repository a
# Binder launch was built from. Tokens and other user_options keys are never read.
HUB_SQL = """
select json_group_object(name, json_object(
  'hub_created', created, 'hub_last_activity', last_activity,
  'hub_spawners', (select count(*) from spawners s where s.user_id = u.id and s.name != ''),
  'hub_repos', (select json_group_array(distinct json_extract(s.user_options, '$.repo_url'))
                from spawners s where s.user_id = u.id and json_valid(s.user_options)
                and json_extract(s.user_options, '$.repo_url') is not null)))
from users u
"""
HUB_PY = (
    "import sqlite3,sys;"
    "c=sqlite3.connect('file:/srv/jupyterhub/jupyterhub.sqlite?mode=ro',uri=True);"
    "print(c.execute(sys.stdin.read()).fetchone()[0])"
)


def binder_repo(image: str) -> str:
    """Repository a Binder image was built from, or the image name for profile images.

    BinderHub tags builds ``<registry>/binderhub/<escaped repo>-<6 hex>:<ref>``.
    """
    name = image.rsplit(":", 1)[0]
    if m := re.search(r"/binderhub/(.+)-[0-9a-f]{6}$", name):
        return unescape_jhub(m.group(1))
    return name.rsplit("/", 1)[-1]


def pod_user(p: dict) -> str:
    if owner := p["labels"].get("owner"):
        return owner
    return unescape_jhub(p["pod"].removeprefix("jupyter-").split("--", 1)[0])


def main() -> None:
    users, idmap = load_users(), load_identity_map()
    start = arrow.get(WINDOW_START).timestamp()

    pods = pod_sessions(SELECTOR, WINDOW_START, WINDOW_END)
    by_key: dict[str, list] = defaultdict(list)
    for p in pods.values():
        if p["created"] is not None and p["created"] >= start:
            by_key[pod_user(p)].append(p)

    hub = json.loads(
        kubectl(
            "exec",
            "-i",
            "-n",
            NS,
            "deploy/hub",
            "-c",
            "hub",
            "--",
            "python3",
            "-c",
            HUB_PY,
            stdin=HUB_SQL,
        )
    )

    out: dict[str, dict] = {}
    unmapped = []
    for key in set(by_key) | set(hub):
        un = map_identity(key, users, idmap)
        if un is None:
            unmapped.append(key)
            continue
        rec = out.setdefault(un, {})
        if key in by_key:
            s = summarize_pods(
                by_key[key],
                WINDOW_START,
                WINDOW_END,
                label_of=lambda p: (
                    binder_repo(p["images"]["notebook"])
                    if "notebook" in p["images"]
                    else None
                ),
            )
            rec.update(
                {
                    "servers_launched": s["sessions"],
                    "session_hours": s["hours"],
                    "longest_session_hours": s["longest_hours"],
                    "gpu_sessions": s["gpu_sessions"],
                    "gpu_hours": s["gpu_hours"],
                    "distinct_repos_or_images": s["distinct"],
                    "top_repos_or_images": s["top"],
                    "first_launch": s["first_launch"],
                    "last_launch": s["last_launch"],
                }
            )
        if key in hub:
            # SQLite's json_object nests the sub-select's array as a string.
            h = {
                k: json.loads(v) if isinstance(v, str) and v.startswith("[") else v
                for k, v in hub[key].items()
            }
            rec.update(h)

    created = [p["created"] for ps in by_key.values() for p in ps]
    path = write_source(
        "jupyterhub",
        {
            "namespace": NS,
            "workload": "deploy/hub (BinderHub JupyterHub) + single-user pods via thanos/thanos-query",
            "db": "/srv/jupyterhub/jupyterhub.sqlite (hub-db-dir PVC, opened mode=ro) and Thanos kube-state-metrics",
            "queries": [
                HUB_SQL.strip(),
                f"pod_sessions({SELECTOR!r}) in k8s_prom.py, 7-day chunks, 5m subquery step",
            ],
            "earliest_launch": arrow.get(min(created)).isoformat() if created else None,
            "latest_launch": arrow.get(max(created)).isoformat() if created else None,
            "notes": (
                "Launch stats come from single-user pod lifetimes in Thanos (raw 30 d, 5 m downsampled 365 d), "
                "accurate to ~5 min; session_hours is pod wall time (creation to last 5 m step, includes Pending). "
                "Pods created before 2026-01-01 excluded. Top repos are decoded from BinderHub image names "
                "(binderhub/<escaped repo>-<hash>); non-Binder profile launches show the image name. "
                "hub_* fields come from the hub DB, which was re-created 2026-10-26 (backup of 2026-11-02 holds "
                "2 users; 2025-02-14 copy is empty), so hub_* describe only late 2026. Hub logs cover only the "
                "current pod (since 2026-12-10). binderhub-dev and coffea-casa hubs are not included here."
            ),
        },
        out,
        unmapped,
    )
    print(path, len(out), "users;", len(unmapped), "unmapped")


if __name__ == "__main__":
    main()
