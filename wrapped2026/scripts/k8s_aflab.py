#!/usr/bin/env python3
"""af-portal JupyterLab notebooks (deprecated path) per user, 2026 -> raw/k8s_aflab.json.

af-portal creates one pod per notebook launch in namespace af-jupyter, labelled
``owner=<unix name>`` and ``notebook=<name>``. The portal keeps no launch
history, so this reads kube-state-metrics series retained in Thanos.

  pixi run python wrapped2026/scripts/k8s_aflab.py
"""

from __future__ import annotations

from collections import defaultdict

import arrow
from k8s_common import WINDOW_END, WINDOW_START, load_users, write_source
from k8s_prom import pod_sessions, summarize_pods

SELECTOR = 'namespace="af-jupyter"'


def main() -> None:
    users = load_users()
    start = arrow.get(WINDOW_START).timestamp()
    pods = pod_sessions(SELECTOR, WINDOW_START, WINDOW_END)
    by_owner: dict[str, list] = defaultdict(list)
    unlabelled = 0
    for p in pods.values():
        owner = p["labels"].get("owner")
        if not owner:
            unlabelled += 1
            continue
        # A launch belongs to 2026 if the pod was created in 2026.
        if p["created"] is not None and p["created"] >= start:
            by_owner[owner].append(p)

    out = {}
    for owner, ps in by_owner.items():
        s = summarize_pods(
            ps, WINDOW_START, WINDOW_END, label_of=lambda p: p["labels"].get("notebook")
        )
        out[owner] = {
            "notebooks_created": s["sessions"],
            "distinct_notebook_names": s["distinct"],
            "pod_hours": s["hours"],
            "longest_pod_hours": s["longest_hours"],
            "gpu_pods": s["gpu_sessions"],
            "gpu_pod_hours": s["gpu_hours"],
            "first_launch": s["first_launch"],
            "last_launch": s["last_launch"],
        }
    mapped = {k: v for k, v in out.items() if k in users}
    unmapped = sorted(set(out) - set(mapped))
    created = [p["created"] for ps in by_owner.values() for p in ps]
    path = write_source(
        "aflab",
        {
            "namespace": "af-jupyter",
            "workload": "af-portal notebook pods (kube-state-metrics via thanos/thanos-query)",
            "db": "Thanos (Prometheus kube_pod_info / kube_pod_created / kube_pod_labels / kube_pod_container_resource_requests)",
            "queries": [
                f"pod_sessions({SELECTOR!r}) in k8s_prom.py, 7-day chunks, 5m subquery step"
            ],
            "earliest_launch": arrow.get(min(created)).isoformat() if created else None,
            "latest_launch": arrow.get(max(created)).isoformat() if created else None,
            "notes": (
                "One af-jupyter pod per notebook launch; owner label is the unix name. Thanos keeps raw data 30 d "
                "and 5 m downsamples 365 d, so lifetimes are accurate to ~5 min. pod_hours is wall time from pod "
                "creation (includes Pending/image pull) to the last 5 m step it existed, clipped to 2026; pods that "
                "lived <5 min count as launches with 0 h. gpu_pod_hours = nvidia.com/gpu request x hours. "
                f"Launches created before 2026-01-01 are excluded. {unlabelled} pods had no owner label."
            ),
        },
        mapped,
        unmapped,
    )
    print(path, len(mapped), "users;", len(unmapped), "unmapped")


if __name__ == "__main__":
    main()
