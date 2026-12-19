"""Read-only PromQL against the cluster's Thanos query, via the API-server service proxy.

No port-forward is needed: ``kubectl get --raw`` reaches
``thanos/thanos-query:9090`` through the API server.

The Thanos store gateway (everything older than the Prometheus sidecar's
~12 h head) intermittently drops out of the querier's store set with
"keepalive ping failed". While it is out, queries over historical data come
back as *successful but empty*. ``query`` therefore checks a sentinel
(``count(up)`` at the same time) before and after the real query and retries
until both see data, so an empty answer is a real empty answer.
"""

from __future__ import annotations

import json
import time
import urllib.parse

import arrow
from k8s_common import kubectl

PROXY = "/api/v1/namespaces/thanos/services/http:thanos-query:9090/proxy/api/v1"


def _get(path: str, params: dict) -> dict:
    # Data older than 30 d exists only as 5 m downsampled blocks; allow those.
    params = {"max_source_resolution": "5m", **params}
    body = json.loads(
        kubectl("get", "--raw", f"{PROXY}/{path}?{urllib.parse.urlencode(params)}")
    )
    if body.get("status") != "success":
        msg = f"PromQL failed: {body.get('error')}"
        raise RuntimeError(msg)
    return body["data"]


def _store_up(at: str) -> bool:
    return bool(
        _get("query", {"query": "count(up)", "time": at, "partial_response": "false"})[
            "result"
        ]
    )


def query(promql: str, at: str, retries: int = 30, wait: float = 10.0) -> list[dict]:
    """Instant query at ISO time ``at``; returns the result vector."""
    for _ in range(retries):
        if _store_up(at):
            result = _get(
                "query", {"query": promql, "time": at, "partial_response": "false"}
            )["result"]
            if _store_up(at):
                return result
        time.sleep(wait)
    msg = f"Thanos store gateway unavailable for t={at} after {retries} tries"
    raise RuntimeError(msg)


def chunks(start: str, end: str, days: int) -> list[tuple[str, str, str]]:
    """Split [start, end) into (chunk_start, chunk_end, range) windows of ``days`` days.

    Evaluating ``f(x[range])`` at chunk_end covers (chunk_start, chunk_end].
    The last chunk is clipped to ``now`` so no window reaches into the future.
    """
    t, stop = arrow.get(start), min(arrow.get(end), arrow.utcnow().floor("minute"))
    out = []
    while t < stop:
        nxt = min(t.shift(days=days), stop)
        out.append(
            (t.isoformat(), nxt.isoformat(), f"{int((nxt - t).total_seconds())}s")
        )
        t = nxt
    return out


def pod_sessions(selector: str, start: str, end: str, days: int = 7) -> dict[str, dict]:
    """Per-pod lifetimes for pods matching ``selector`` (a PromQL label matcher body).

    Pods are keyed by uid, so a pod name reused across sessions (coffea-casa's
    ``jupyter-<user>``) counts once per session. ``created`` comes from
    kube_pod_created; ``last_seen`` is the last 5-minute step at which
    kube_pod_info existed, so a lifetime is accurate to about 5 minutes (and
    can run up to 5 minutes long on downsampled data, which lacks staleness
    markers). ``gpus`` is the summed nvidia.com/gpu request of the pod's
    containers; ``images`` maps container -> image; ``node`` is the node the
    pod was scheduled on (None if it never was).
    """
    by = "namespace,pod,uid"
    pods: dict[str, dict] = {}

    def rec(m: dict) -> dict:
        return pods.setdefault(
            m["uid"],
            {
                "namespace": m["namespace"],
                "pod": m["pod"],
                "created": None,
                "last_seen": None,
                "labels": {},
                "gpus": 0.0,
                "images": {},
                "node": None,
            },
        )

    for _c0, c1, rng in chunks(start, end, days):
        # node="" while Pending; a pod is bound to at most one node in its life.
        for r in query(
            f"max by ({by},node) (max_over_time(timestamp(kube_pod_info{{{selector}}})[{rng}:5m]))",
            c1,
        ):
            p = rec(r["metric"])
            p["last_seen"] = max(p["last_seen"] or 0.0, float(r["value"][1]))
            if r["metric"].get("node"):
                p["node"] = r["metric"]["node"]
        for r in query(
            f"max by ({by}) (max_over_time(kube_pod_created{{{selector}}}[{rng}]))", c1
        ):
            rec(r["metric"])["created"] = float(r["value"][1])
        for r in query(
            f"max by ({by},label_owner,label_notebook,label_jhub_user) "
            f"(max_over_time(kube_pod_labels{{{selector}}}[{rng}]))",
            c1,
        ):
            m = r["metric"]
            rec(m)["labels"].update(
                {k[6:]: v for k, v in m.items() if k.startswith("label_") and v}
            )
        for r in query(
            f"sum by ({by}) (max by ({by},container) (max_over_time("
            f'kube_pod_container_resource_requests{{{selector},resource="nvidia_com_gpu"}}[{rng}])))',
            c1,
        ):
            p = rec(r["metric"])
            p["gpus"] = max(p["gpus"], float(r["value"][1]))
        for r in query(
            f"max by ({by},container,image) (max_over_time(kube_pod_container_info{{{selector}}}[{rng}]))",
            c1,
        ):
            m = r["metric"]
            rec(m)["images"][m["container"]] = m["image"]
    return pods


def clipped_hours(pod: dict, start: str, end: str) -> float:
    """Hours of the pod's lifetime that fall inside [start, end).

    A pod that lived less than one 5-minute subquery step has no ``last_seen``;
    it counts as a launch with zero hours.
    """
    last = pod["last_seen"] if pod["last_seen"] is not None else pod["created"]
    lo = max(pod["created"] or last, arrow.get(start).timestamp())
    hi = min(last, arrow.get(end).timestamp())
    return max(hi - lo, 0.0) / 3600.0


def summarize_pods(pods: list[dict], start: str, end: str, label_of=None) -> dict:
    """Per-user session stats from a list of pod_sessions() records for one user.

    ``label_of(pod)`` returns the thing to rank as "top" (an image or a repo);
    pods for which it returns None are not ranked.
    """
    hours = [clipped_hours(p, start, end) for p in pods]
    created = [p["created"] for p in pods if p["created"] is not None]
    gpu = [(p, h) for p, h in zip(pods, hours) if p["gpus"] > 0]
    out = {
        "sessions": len(pods),
        "hours": round(sum(hours), 2),
        "longest_hours": round(max(hours, default=0.0), 2),
        "gpu_sessions": len(gpu),
        "gpu_hours": round(sum(p["gpus"] * h for p, h in gpu), 2),
        "first_launch": arrow.get(min(created)).isoformat() if created else None,
        "last_launch": arrow.get(max(created)).isoformat() if created else None,
    }
    if label_of is not None:
        counts: dict[str, int] = {}
        for p in pods:
            if (lbl := label_of(p)) is not None:
                counts[lbl] = counts.get(lbl, 0) + 1
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        out["distinct"] = len(counts)
        out["top"] = [{"name": k, "sessions": v} for k, v in top[:3]]
    return out
