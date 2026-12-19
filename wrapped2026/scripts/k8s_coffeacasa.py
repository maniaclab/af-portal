#!/usr/bin/env python3
"""coffea-casa sessions per user, 2026, and the escaped-e-mail -> unix name map -> raw/k8s_coffeacasa.json.

coffea-casa's hubs authenticate with ``username_key: email``, so hub users are
e-mail addresses and pods/PVCs carry JupyterHub's escaped form
(``first-2elast-40cern-2ech``). Sources:

* Thanos (kube-state-metrics): every ``jupyter-<escaped e-mail>`` pod in the
  coffea-casa and coffea-casa-dev namespaces during 2026, keyed by pod uid
  (the pod name repeats across a user's sessions).
* The coffea-casa-dev hub SQLite DB (read-only, inside the running hub pod).
* The production coffea-casa hub is scaled to 0; its SQLite DB sits on an
  unmounted CephFS PVC that cannot be read without starting a pod, so only its
  PVC names (``claim-<escaped e-mail>``) are used, to widen the mapping.
* The 65 escaped keys in ES (raw/es_af_monitoring_presence.json) that the
  Wrapped build could not join.

coffea-casa-dev pods carry ``owner=<unix name>`` (set at spawn by the
authenticator) next to ``jhub_user=<escaped e-mail>``; that label is the
primary join. Other e-mails are mapped through the Keycloak identity map
(exact e-mail). Failing both, a ``first.last@`` local part that matches exactly one
users.json full name is recorded separately as an unverified name match.

  pixi run python wrapped2026/scripts/k8s_coffeacasa.py
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

import arrow
from k8s_common import (
    RAW,
    WINDOW_END,
    WINDOW_START,
    kubectl,
    load_identity_map,
    load_users,
    match_name,
    name_lookup,
    unescape_jhub,
    write_source,
)
from k8s_prom import pod_sessions, summarize_pods

SELECTOR = 'namespace=~"coffea-casa|coffea-casa-dev",pod=~"jupyter-.+"'
DEV_NS = "coffea-casa-dev"

DEV_HUB_SQL = """
select json_group_object(lower(name), json_object('hub_created', created, 'hub_last_activity', last_activity))
from users
"""
HUB_PY = (
    "import sqlite3,sys;"
    "c=sqlite3.connect('file:/srv/jupyterhub/jupyterhub.sqlite?mode=ro',uri=True);"
    "print(c.execute(sys.stdin.read()).fetchone()[0])"
)


def es_keys() -> set[str]:
    """Escaped coffea-casa keys present in the ES presence dump."""
    text = (RAW / "es_af_monitoring_presence.json").read_text()
    return set(re.findall(r'"([a-z0-9-]+-40[a-z0-9-]+)"', text))


def prod_pvc_keys() -> set[str]:
    names = kubectl(
        "get", "pvc", "-n", "coffea-casa", "-o", "jsonpath={.items[*].metadata.name}"
    ).split()
    return {n.removeprefix("claim-") for n in names if n.startswith("claim-")}


def main() -> None:
    users, idmap = load_users(), load_identity_map()
    by_email, by_name = idmap["lookups"]["email"], name_lookup()
    start = arrow.get(WINDOW_START).timestamp()

    pods = pod_sessions(SELECTOR, WINDOW_START, WINDOW_END)
    sessions: dict[str, list] = defaultdict(list)
    for p in pods.values():
        if p["created"] is not None and p["created"] >= start:
            sessions[unescape_jhub(p["pod"].removeprefix("jupyter-")).lower()].append(p)

    dev_hub = json.loads(
        kubectl(
            "exec",
            "-i",
            "-n",
            DEV_NS,
            "deploy/hub",
            "-c",
            "hub",
            "--",
            "python3",
            "-c",
            HUB_PY,
            stdin=DEV_HUB_SQL,
        )
    )
    escaped_seen = es_keys() | prod_pvc_keys()
    emails = (
        set(sessions) | set(dev_hub) | {unescape_jhub(k).lower() for k in escaped_seen}
    )

    # The owner label is the unix name coffea-casa itself resolved at spawn.
    owner_of: dict[str, str] = {}
    for email, ps in sessions.items():
        for p in ps:
            if (o := p["labels"].get("owner")) in users:
                owner_of[email] = o
    disagree = sorted(
        e for e, o in owner_of.items() if by_email.get(e) not in (None, o)
    )

    mapping, how, name_matches, unmapped = {}, {}, {}, []
    for email in sorted(emails):
        if un := owner_of.get(email):
            mapping[email], how[email] = un, "pod_owner_label"
            continue
        if un := by_email.get(email):
            mapping[email], how[email] = un, "keycloak_email"
            continue
        local = email.split("@", 1)[0]
        if "." in local and (un := match_name(by_name, local.replace(".", " "))):
            name_matches[email] = un
            how[email] = "name_match_unverified"
        else:
            unmapped.append(email)

    def active(email: str) -> bool:
        return (
            email in sessions
            or (dev_hub.get(email, {}).get("hub_last_activity") or "") >= "2026"
        )

    out: dict[str, dict] = {}
    for email in sorted(emails):
        un = mapping.get(email) or name_matches.get(email)
        if un is None or not active(email):
            continue
        rec = out.setdefault(un, {"coffea_identities": []})
        rec["coffea_identities"].append({"email": email, "how": how[email]})
        if email in sessions:
            s = summarize_pods(
                sessions[email],
                WINDOW_START,
                WINDOW_END,
                label_of=lambda p: (
                    next(iter(p["images"].values()))
                    .rsplit(":", 1)[0]
                    .rsplit("/", 1)[-1]
                    if p["images"]
                    else None
                ),
            )
            prev = rec.get("sessions_by_namespace", {})
            for p in sessions[email]:
                prev[p["namespace"]] = prev.get(p["namespace"], 0) + 1
            rec.update(
                {
                    "sessions": rec.get("sessions", 0) + s["sessions"],
                    "session_hours": round(rec.get("session_hours", 0) + s["hours"], 2),
                    "longest_session_hours": max(
                        rec.get("longest_session_hours", 0), s["longest_hours"]
                    ),
                    "gpu_sessions": rec.get("gpu_sessions", 0) + s["gpu_sessions"],
                    "first_launch": min(
                        filter(None, [rec.get("first_launch"), s["first_launch"]])
                    ),
                    "last_launch": max(
                        filter(None, [rec.get("last_launch"), s["last_launch"]])
                    ),
                    "top_images": s["top"],
                    "sessions_by_namespace": prev,
                }
            )
        if email in dev_hub:
            rec.update(dev_hub[email])

    # Escaped key -> unix name, the join the ES build is missing.
    escaped_map = {}
    for k in sorted(
        escaped_seen
        | {
            f"{p['pod'].removeprefix('jupyter-')}"
            for ps in sessions.values()
            for p in ps
        }
    ):
        e = unescape_jhub(k).lower()
        if un := mapping.get(e) or name_matches.get(e):
            escaped_map[k] = {"unix_name": un, "how": how[e]}
    es = es_keys()
    created = [p["created"] for ps in sessions.values() for p in ps]
    by_ns = defaultdict(int)
    for ps in sessions.values():
        for p in ps:
            by_ns[p["namespace"]] += 1

    path = write_source(
        "coffeacasa",
        {
            "namespace": "coffea-casa, coffea-casa-dev",
            "workload": "deploy/hub (coffea-casa-dev, running; coffea-casa prod scaled to 0) + jupyter-* pods via thanos",
            "db": "coffea-casa-dev /srv/jupyterhub/jupyterhub.sqlite (mode=ro); prod hub-db-dir (CephFS PVC) not readable",
            "queries": [
                DEV_HUB_SQL.strip(),
                f"pod_sessions({SELECTOR!r}) in k8s_prom.py, 7-day chunks, 5m subquery step",
            ],
            "earliest_launch": arrow.get(min(created)).isoformat() if created else None,
            "latest_launch": arrow.get(max(created)).isoformat() if created else None,
            "sessions_by_namespace": dict(by_ns),
            "escaped_key_map": escaped_map,
            "es_keys_mapped": sum(k in escaped_map for k in es),
            "es_keys_total": len(es),
            "es_keys_unmapped": sorted(
                unescape_jhub(k).lower() for k in es if k not in escaped_map
            ),
            "owner_label_vs_keycloak_email_disagreements": disagree,
            "unmapped_inactive_in_2026": sorted(e for e in unmapped if not active(e)),
            "notes": (
                "Users keyed by e-mail (hub username_key: email). Mapped via the pod owner label (unix name set at "
                "spawn), then exact Keycloak e-mail; otherwise a "
                "first.last local part matching exactly one users.json name is kept but flagged "
                "name_match_unverified in coffea_identities and escaped_key_map. All 2026 sessions ran on "
                "coffea-casa-dev: the production hub had no user pods in 2026 and is scaled to 0; its SQLite DB "
                "is on an unmounted CephFS PVC that would need a pod started to read, so it was not read. "
                "Session stats are single-user pod lifetimes in Thanos (5 m resolution, wall time incl. Pending). "
                "hub_* fields come from the coffea-casa-dev hub DB (users since 2025-07-28). users lists only "
                "identities with a 2026 session or 2026 hub activity; escaped_key_map covers every key seen "
                "(ES, pods, prod PVC names); unmapped lists active-in-2026 identities only."
            ),
        },
        out,
        [e for e in unmapped if active(e)],
    )
    print(
        path,
        len(out),
        "users;",
        len(unmapped),
        "unmapped;",
        f"ES keys mapped {sum(k in escaped_map for k in es)}/{len(es)}",
    )


if __name__ == "__main__":
    main()
