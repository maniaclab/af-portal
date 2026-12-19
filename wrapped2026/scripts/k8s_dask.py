#!/usr/bin/env python3
"""Per-user 2026 Dask usage -> raw/k8s_dask.json.

dask-gateway (namespace dask-gateway) runs the KubeBackend: cluster state lives
only in DaskCluster custom resources, which are deleted when a cluster stops,
so the cluster itself keeps no history. Its custom controller (configmap
gw-config, controller.py) launches every worker as an HTCondor job submitted as
the user, with ``JobBatchName = dask-<32-hex cluster id>-<worker index>``.
Per-user history therefore lives in the af_condor Elasticsearch index.

ES_QUERY below was sent through the UC_ES connector (the same route as
fetch_es.py) and its response saved to raw/es_af_condor_dask.json; this script
turns that response into the k8s_dask.json shape.

  pixi run python wrapped2026/scripts/k8s_dask.py [--print-query]
"""

from __future__ import annotations

import argparse
import json

import arrow
from k8s_common import RAW, load_users, write_source

T0, T1 = 1767225600, 1798761600  # 2026-01-01, 2027-01-01 (epoch s)

ES_QUERY = {
    "size": 0,
    "runtime_mappings": {
        # "dask-" + 32 hex chars + "-NNNNNN": characters 5..37 are the cluster id.
        "dask_cluster": {
            "type": "keyword",
            "script": "def b = doc['JobBatchName'].size()==0 ? '' : doc['JobBatchName'].value; if (b.length() > 38) emit(b.substring(5, 37));",
        },
        "cpu_wall": {
            "type": "double",
            "script": "if (doc['RemoteWallClockTime'].size()>0 && doc['CpusProvisioned'].size()>0) emit(doc['RemoteWallClockTime'].value * doc['CpusProvisioned'].value);",
        },
    },
    "query": {
        "bool": {
            "filter": [
                {
                    "range": {
                        "RecordTime": {
                            "gte": str(T0),
                            "lt": str(T1),
                            "format": "epoch_second",
                        }
                    }
                },
                {"prefix": {"JobBatchName": "dask-"}},
            ]
        }
    },
    "aggs": {
        "o": {
            "terms": {"field": "Owner", "size": 200},
            "aggs": {
                "clusters": {"cardinality": {"field": "dask_cluster"}},
                "core_s": {"sum": {"field": "cpu_wall"}},
                "wall": {"sum": {"field": "RemoteWallClockTime"}},
                "per_cluster": {
                    "terms": {
                        "field": "dask_cluster",
                        "size": 1,
                        "order": {"_count": "desc"},
                    }
                },
                "exit0": {"filter": {"term": {"ExitCode": 0}}},
                "first": {"min": {"field": "RecordTime"}},
                "last": {"max": {"field": "RecordTime"}},
            },
        }
    },
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print-query", action="store_true")
    if ap.parse_args().print_query:
        print(json.dumps({"index": "af_condor*", "body": ES_QUERY}, indent=1))
        return

    af_users = load_users()
    resp = json.loads((RAW / "es_af_condor_dask.json").read_text())
    users, unmapped = {}, []
    for b in resp["aggregations"]["o"]["buckets"]:
        if b["key"] not in af_users:
            unmapped.append(b["key"])
            continue
        users[b["key"]] = {
            "clusters_created": b["clusters"]["value"],
            "worker_jobs": b["doc_count"],
            "max_workers_in_one_cluster": b["per_cluster"]["buckets"][0]["doc_count"],
            "worker_hours": round(b["wall"]["value"] / 3600, 1),
            "worker_core_hours": round(b["core_s"]["value"] / 3600, 1),
            "worker_jobs_exit0": b["exit0"]["doc_count"],
            "first_worker_end": arrow.get(
                int(b["first"]["value_as_string"])
            ).isoformat(),
            "last_worker_end": arrow.get(int(b["last"]["value_as_string"])).isoformat(),
        }
    path = write_source(
        "dask",
        {
            "namespace": "dask-gateway (no DB) -> Elasticsearch af_condor*",
            "workload": "api-dask-gateway / controller-dask-gateway (KubeBackend + HTCondor worker controller)",
            "db": "none in-cluster; af_condor* ES index",
            "queries": [json.dumps(ES_QUERY)],
            "notes": (
                "dask-gateway keeps no history: KubeBackend state is DaskCluster CRs (none exist now), "
                "gateway/controller logs only go back to the 2026-12-07 pod restart and show no cluster creations since. "
                "dask-operator is scaled to 0 and namespace 'dask' is empty. Workers are HTCondor jobs "
                "(JobBatchName dask-<cluster>-<n>), so stats come from af_condor ES, keyed by HTCondor Owner = unix name. "
                "max_workers_in_one_cluster counts worker jobs launched by a cluster, not concurrent peak (no start-time "
                "overlap computed). Coverage ends 2026-12-07 when the af_condor feed stopped. "
                "Earliest dask worker record in 2026: 2026-03-18. exit0 is low because workers are condor_rm'd on shutdown."
            ),
        },
        users,
        unmapped,
    )
    print(path, len(users), "users,", len(unmapped), "unmapped")


if __name__ == "__main__":
    main()
