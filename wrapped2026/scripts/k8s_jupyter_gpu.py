#!/usr/bin/env python3
"""GPU product per user for 2026 GPU notebook sessions -> raw/k8s_jupyter_gpu.json.

Covers af-portal JupyterLab (af-jupyter), BinderHub and coffea-casa pods, with
the same pod lifetimes and user mapping as k8s_aflab.py, k8s_jupyterhub.py and
k8s_coffeacasa.py (the last via the ``coffea_identities`` it wrote).

The device plugin runs MIG in ``single`` strategy, so every pod requests plain
``nvidia.com/gpu`` and the product (including the MIG slice) is a property of
the node. kube-state-metrics does not export ``nvidia.com/gpu.product``, so
there is no per-node label history. Products come from:

* ``current_label``: today's ``nvidia.com/gpu.product`` on the node, used for
  nodes whose ``nvidia.com/gpu`` capacity stayed constant all year in Thanos
  and whose product and count also appear all year in ES ``af_monitoring``.
* ``history``: nodes whose hardware changed. ``kube_node_status_capacity``
  per node (Thanos) is matched against the UC-AF product timeline in ES
  ``af_monitoring`` (which has product and count but no host). Each product's
  count there matches exactly one node, see NODE_HISTORY.
* ``unknown``: any node not covered above; never guessed.

  pixi run python wrapped2026/scripts/k8s_jupyter_gpu.py
"""

from __future__ import annotations

import json
from collections import defaultdict

import arrow
from k8s_aflab import SELECTOR as AFLAB_SELECTOR
from k8s_coffeacasa import SELECTOR as COFFEA_SELECTOR
from k8s_common import (
    RAW,
    WINDOW_END,
    WINDOW_START,
    kubectl,
    load_identity_map,
    load_users,
    map_identity,
    unescape_jhub,
    write_source,
)
from k8s_jupyterhub import SELECTOR as BINDER_SELECTOR
from k8s_jupyterhub import pod_user as binder_pod_user
from k8s_prom import clipped_hours, pod_sessions

# One Thanos scan for all three services; pods are split by namespace below.
SELECTOR = 'namespace=~"af-jupyter|binderhub|coffea-casa|coffea-casa-dev"'

# Nodes whose GPU hardware changed in 2026. Boundaries are the first time the
# new state was seen: g008 nvidia.com/gpu capacity (Thanos, daily) went
# 2 -> 14 on 2026-02-24, 14 -> 2 on 2026-11-11 and 2 -> 14 on 2026-12-08; in
# af_monitoring (UC-AF) H200-NVL has count 2, H200-NVL-MIG-1g.16gb count 14
# until 2026-07-20T16:40Z and H200-NVL-MIG-1g.18gb count 14 from
# 2026-07-20T16:45Z. g004 had 8 GPUs until 2026-08-27 and is gone; the only
# UC-AF product with count 8 is GeForce-GTX-1080-Ti, last seen 2026-08-26.
H200_MIG_SWITCH = "2026-07-20T16:45:00Z"
NODE_HISTORY = {
    "g004.af.uchicago.edu": lambda t, cap: "GeForce-GTX-1080-Ti",
    "g008.af.uchicago.edu": lambda t, cap: (
        "H200-NVL"
        if cap == 2
        else "H200-NVL-MIG-1g.16gb"
        if t < arrow.get(H200_MIG_SWITCH).timestamp()
        else "H200-NVL-MIG-1g.18gb"
    ),
}
NODE_HISTORY_EVIDENCE = {
    "g004.af.uchicago.edu": "Thanos capacity 8 until 2026-08-27, node gone since; af_monitoring GeForce-GTX-1080-Ti count 8, last 2026-08-26.",
    "g008.af.uchicago.edu": (
        "Thanos capacity 2 (2026-01-21), 14 (2026-02-24), 2 (2026-11-11), 14 (2026-12-08); "
        "af_monitoring H200-NVL count 2, MIG-1g.16gb count 14 until 2026-07-20T16:40Z, MIG-1g.18gb count 14 after."
    ),
}


def es_spelling(label: str) -> str:
    """af_monitoring drops the vendor prefix the node label carries."""
    return label.removeprefix("NVIDIA-")


def current_labels() -> dict[str, str]:
    nodes = json.loads(kubectl("get", "nodes", "-o", "json"))["items"]
    return {
        n["metadata"]["name"]: es_spelling(p)
        for n in nodes
        if (p := n["metadata"]["labels"].get("nvidia.com/gpu.product"))
    }


def service_of(p: dict) -> str | None:
    """Which service a pod belongs to, mirroring each service script's selector."""
    ns, name = p["namespace"], p["pod"]
    if ns == "af-jupyter":
        return "jupyterlab"
    if ns == "binderhub" and name.startswith("jupyter-"):
        return "binderhub"
    if ns in ("coffea-casa", "coffea-casa-dev") and name.startswith("jupyter-"):
        return "coffea_casa"
    return None


def g008_capacity(t: float) -> int:
    """g008 nvidia.com/gpu capacity at time t, from the boundaries in NODE_HISTORY."""
    for since, cap in reversed(
        [("2026-01-01", 2), ("2026-02-24", 14), ("2026-11-11", 2), ("2026-12-08", 14)]
    ):
        if t >= arrow.get(since).timestamp():
            return cap
    return 2


def main() -> None:
    users, idmap = load_users(), load_identity_map()
    start = arrow.get(WINDOW_START).timestamp()
    coffea = json.loads((RAW / "k8s_coffeacasa.json").read_text())["users"]
    coffea_un = {
        ident["email"]: un
        for un, rec in coffea.items()
        for ident in rec.get("coffea_identities", [])
    }
    labels = current_labels()

    pods = pod_sessions(SELECTOR, WINDOW_START, WINDOW_END)
    # A session belongs to 2026 if the pod was created in 2026 (as in the service scripts).
    gpu_pods = [
        p
        for p in pods.values()
        if p["gpus"] > 0
        and p["created"] is not None
        and p["created"] >= start
        and service_of(p)
    ]

    nodes: dict[str, dict] = {}

    def product(p: dict) -> str:
        node = p["node"]
        if node is None:
            return "unknown"
        if node in NODE_HISTORY:
            cap = g008_capacity(p["created"]) if node.startswith("g008") else None
            nodes[node] = {"basis": "history", "evidence": NODE_HISTORY_EVIDENCE[node]}
            return NODE_HISTORY[node](p["created"], cap)
        if node in labels:
            nodes[node] = {"product": labels[node], "basis": "current_label"}
            return labels[node]
        nodes[node] = {"product": "unknown", "basis": "unknown"}
        return "unknown"

    per_user: dict[str, list] = defaultdict(list)
    unmapped: set[str] = set()
    for p in gpu_pods:
        svc = service_of(p)
        if svc == "jupyterlab":
            key = p["labels"].get("owner")
            un = key if key in users else None
        elif svc == "binderhub":
            key = binder_pod_user(p)
            un = map_identity(key, users, idmap)
        else:
            key = unescape_jhub(p["pod"].removeprefix("jupyter-")).lower()
            un = coffea_un.get(key)
        if un is None:
            unmapped.add(f"{svc}:{key}")
            continue
        h = clipped_hours(p, WINDOW_START, WINDOW_END)
        per_user[un].append((svc, product(p), p["node"], p["gpus"] * h))

    out = {}
    for un, rows in per_user.items():
        by_prod: dict[str, dict] = {}
        by_node: dict[str, float] = defaultdict(float)
        for svc, prod, node, gh in rows:
            b = by_prod.setdefault(
                prod,
                {
                    "product": prod,
                    "sessions": 0,
                    "gpu_hours_reserved": 0.0,
                    "by_service": {
                        "jupyterlab": 0.0,
                        "binderhub": 0.0,
                        "coffea_casa": 0.0,
                    },
                },
            )
            b["sessions"] += 1
            b["gpu_hours_reserved"] += gh
            b["by_service"][svc] += gh
            by_node[node or "unscheduled"] += gh
        for b in by_prod.values():
            b["gpu_hours_reserved"] = round(b["gpu_hours_reserved"], 2)
            b["by_service"] = {k: round(v, 2) for k, v in b["by_service"].items()}
        out[un] = {
            "by_product": sorted(
                by_prod.values(), key=lambda b: (-b["gpu_hours_reserved"], b["product"])
            ),
            # Ties (all-zero-hour sessions) fall back to the node name for determinism.
            "favorite_node": max(by_node.items(), key=lambda kv: (kv[1], kv[0]))[0],
            "sessions": len(rows),
            "gpu_hours_reserved": round(sum(r[3] for r in rows), 2),
        }

    for node, rec in nodes.items():
        if rec["basis"] == "history":
            seen = sorted(
                {
                    prod
                    for rows in per_user.values()
                    for _, prod, n, _ in rows
                    if n == node
                }
            )
            rec["product"] = " / ".join(seen)

    path = write_source(
        "jupyter_gpu",
        {
            "namespace": "af-jupyter, binderhub, coffea-casa, coffea-casa-dev",
            "workload": "single-user notebook pods (kube-state-metrics via thanos/thanos-query)",
            "db": "Thanos (kube_pod_info node, kube_pod_container_resource_requests nvidia_com_gpu, kube_node_status_capacity); ES af_monitoring_2025_2 kind=gpu-metrics; kubectl get nodes",
            "queries": [
                f"pod_sessions({SELECTOR!r}) in k8s_prom.py, 7-day chunks, 5m subquery step",
                'max_over_time(kube_node_status_capacity{resource="nvidia_com_gpu"}[1d]) per node, daily over 2026',
                "count by (label_nvidia_com_gpu_product) (kube_node_labels)  -> empty: label not exported",
                "ES af_monitoring_2025_2: kind=gpu-metrics, @timestamp>=2026-01-01, terms cluster > product, min/max @timestamp, max count",
                "kubectl get nodes -o json: metadata.labels['nvidia.com/gpu.product']",
            ],
            "nodes": nodes,
            "selectors_mirrored": {
                "jupyterlab": AFLAB_SELECTOR,
                "binderhub": BINDER_SELECTOR,
                "coffea_casa": COFFEA_SELECTOR,
            },
            "notes": (
                "gpu_hours_reserved = nvidia.com/gpu request x pod wall time (creation to last 5 m step, clipped to "
                "2026), same as the service files; reserved, not used. No pod requested a nvidia.com/mig-* resource: "
                "MIG runs in single strategy, so a MIG slice shows up only through the node's product. Products use "
                "af_monitoring spelling (node labels' 'NVIDIA-' prefix dropped). 'history' nodes: product chosen per "
                "pod from its creation time, see nodes[].evidence. g008 was absent from Thanos 2026-10-27..2026-11-10. "
                "coffea-casa users mapped via coffea_identities in k8s_coffeacasa.json (includes its "
                "name_match_unverified identities). favorite_node is the node with the most GPU-hours reserved."
            ),
        },
        out,
        sorted(unmapped),
    )
    print(
        path, len(out), "users;", len(unmapped), "unmapped;", len(gpu_pods), "GPU pods"
    )


if __name__ == "__main__":
    main()
