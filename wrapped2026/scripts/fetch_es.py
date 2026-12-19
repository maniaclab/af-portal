#!/usr/bin/env python3
"""Re-run the Elasticsearch aggregations behind AF Wrapped.

The 2026 dumps in raw/ were produced by sending exactly these query bodies
through the UC_ES connector. This runner posts the same bodies straight to the
cluster so the build can be repeated without the connector. It has not been
exercised against the cluster directly - check auth/URL before relying on it.

  ES_URL=https://<es-host>:9200 ES_API_KEY=... ./fetch_es.py [--year 2026]

All queries are size:0 aggregations; the heaviest (af_condor by owner) took
about 70 s for 13.6M records.
"""

import argparse
import datetime as dt
import json
import os
import pathlib
import ssl
import urllib.request

TZ = "America/Chicago"
CHI = f"withZoneSameInstant(ZoneId.of('{TZ}'))"
CORE_S = (
    "doc['RemoteWallClockTime'].size()==0?0:doc['RemoteWallClockTime'].value*"
    "(doc['CpusProvisioned'].size()==0?1:doc['CpusProvisioned'].value)"
)
GPU_S = "doc['RemoteWallClockTime'].size()==0?0:doc['RemoteWallClockTime'].value*doc['GpusProvisioned'].value"
WAIT_S = (
    "(doc['JobCurrentStartDate'].size()==0||doc['QDate'].size()==0)?null:"
    "(doc['JobCurrentStartDate'].value.toEpochSecond()-doc['QDate'].value.toEpochSecond())"
)
NOT_DAGMAN = {
    "terms": {"Universe": ["Scheduler", "Local"]}
}  # DAGMan/local housekeeping, not payload jobs


def hour(field):
    return {
        "terms": {
            "script": {
                "source": f"doc['{field}'].size()==0?-1:doc['{field}'].value.{CHI}.getHour()"
            },
            "size": 25,
        }
    }


def dow(field):
    return {
        "terms": {
            "script": {
                "source": f"doc['{field}'].size()==0?-1:doc['{field}'].value.{CHI}.getDayOfWeek().getValue()"
            },
            "size": 8,
        }
    }


def days(field):
    return {
        "date_histogram": {
            "field": field,
            "calendar_interval": "day",
            "time_zone": TZ,
            "min_doc_count": 1,
            "format": "yyyy-MM-dd",
        }
    }


def queries(year, condor_until=None):
    """condor_until: YYYY-MM-DD (exclusive, America/Chicago midnight) to stop the
    HTCondor ledger early, e.g. when the af_condor feed is known to be broken."""
    t0 = int(dt.datetime(year, 1, 1, tzinfo=dt.UTC).timestamp())
    t1 = int(dt.datetime(year + 1, 1, 1, tzinfo=dt.UTC).timestamp())
    if condor_until:
        from zoneinfo import ZoneInfo

        t1 = int(
            dt.datetime.fromisoformat(condor_until)
            .replace(tzinfo=ZoneInfo(TZ))
            .timestamp()
        )
    # RecordTime is mapped as a date in epoch seconds: the format is required
    in_year = {
        "range": {
            "RecordTime": {"gte": str(t0), "lt": str(t1), "format": "epoch_second"}
        }
    }
    completed = {"term": {"Status": "Completed"}}
    mon = lambda kinds: {
        "bool": {
            "filter": [
                {
                    "range": {
                        "@timestamp": {
                            "gte": f"{year}-01-01T06:00:00Z",
                            "lt": f"{year + 1}-01-01T06:00:00Z",
                        }
                    }
                },
                {"term": {"cluster": "UC-AF"}},
                {"terms": {"kind": kinds}},
            ]
        }
    }
    slot = {
        "cardinality": {
            "script": {"source": "doc['@timestamp'].value.toEpochSecond()/300"},
            "precision_threshold": 40000,
        }
    }

    by_owner = {
        "size": 0,
        "track_total_hits": True,
        "query": {"bool": {"filter": [in_year]}},
        "aggs": {
            "owners": {
                "terms": {"field": "Owner", "size": 2000},
                "aggs": {
                    "dags": {"filter": NOT_DAGMAN},
                    "j": {
                        "filter": {"bool": {"must_not": [NOT_DAGMAN]}},
                        "aggs": {
                            "ok": {
                                "filter": {
                                    "bool": {
                                        "filter": [completed, {"term": {"ExitCode": 0}}]
                                    }
                                }
                            },
                            "completed": {"filter": completed},
                            "removed": {
                                "filter": {"term": {"Status": "Removed"}},
                                "aggs": {
                                    "by_user": {
                                        "filter": {
                                            "prefix": {"RemoveReason": "via condor_rm"}
                                        }
                                    }
                                },
                            },
                            "failcodes": {
                                "filter": {
                                    "bool": {
                                        "filter": [completed],
                                        "must_not": [{"term": {"ExitCode": 0}}],
                                    }
                                },
                                "aggs": {
                                    "codes": {"terms": {"field": "ExitCode", "size": 3}}
                                },
                            },
                            "core_s": {"sum": {"script": {"source": CORE_S}}},
                            "wall_s": {"sum": {"field": "RemoteWallClockTime"}},
                            "ucpu_s": {"sum": {"field": "RemoteUserCpu"}},
                            "scpu_s": {"sum": {"field": "RemoteSysCpu"}},
                            "gpu": {
                                "filter": {"range": {"GpusProvisioned": {"gte": 1}}},
                                "aggs": {
                                    "gpu_s": {"sum": {"script": {"source": GPU_S}}}
                                },
                            },
                            "max_mem_mb": {"max": {"field": "MemoryUsage"}},
                            "sum_mem_used": {"sum": {"field": "MemoryUsage"}},
                            "sum_mem_req": {"sum": {"field": "RequestMemory"}},
                            "longest_s": {"max": {"field": "RemoteWallClockTime"}},
                            "max_cpus": {"max": {"field": "CpusProvisioned"}},
                            "first": {"min": {"field": "QDate"}},
                            "last": {"max": {"field": "QDate"}},
                            "months": {
                                "date_histogram": {
                                    "field": "QDate",
                                    "calendar_interval": "month",
                                    "time_zone": TZ,
                                    "min_doc_count": 1,
                                }
                            },
                            "hour": hour("QDate"),
                            "dow": dow("QDate"),
                            "nodes": {"cardinality": {"field": "StartdName"}},
                            "topnode": {"terms": {"field": "StartdName", "size": 1}},
                            "schedd": {"terms": {"field": "ScheddName", "size": 2}},
                            "biggest_submit": {"max": {"field": "TotalSubmitProcs"}},
                            "dask": {"filter": {"exists": {"field": "daskworkername"}}},
                            "wait_s": {"avg": {"script": {"source": WAIT_S}}},
                        },
                    },
                },
            },
            "all_core_s": {"sum": {"script": {"source": CORE_S}}},
        },
    }
    return {
        "es_af_condor_by_owner.json": ("af_condor*", by_owner),
        "es_af_condor_days.json": (
            "af_condor*",
            {
                "size": 0,
                "query": {"bool": {"filter": [in_year], "must_not": [NOT_DAGMAN]}},
                "aggs": {
                    "owners": {
                        "terms": {"field": "Owner", "size": 2000},
                        "aggs": {"days": days("QDate")},
                    }
                },
            },
        ),
        # which worker nodes (and, for GPU jobs, which GPUs) each owner ran on;
        # joined to raw/node_hardware.json in build_wrapped.py. Job ads do not
        # record the CPU model or GPU device themselves.
        "es_af_condor_hardware.json": (
            "af_condor*",
            {
                "size": 0,
                "query": {"bool": {"filter": [in_year], "must_not": [NOT_DAGMAN]}},
                "aggs": {
                    "owners": {
                        "terms": {"field": "Owner", "size": 2000},
                        "aggs": {
                            "nodes": {
                                "terms": {"field": "StartdName", "size": 150},
                                "aggs": {
                                    "core_s": {"sum": {"script": {"source": CORE_S}}}
                                },
                            },
                            "gpu": {
                                "filter": {"range": {"GpusProvisioned": {"gte": 1}}},
                                "aggs": {
                                    "nodes": {
                                        "terms": {"field": "StartdName", "size": 20},
                                        "aggs": {
                                            "gpu_s": {
                                                "sum": {"script": {"source": GPU_S}}
                                            }
                                        },
                                    }
                                },
                            },
                        },
                    }
                },
            },
        ),
        "es_af_monitoring_presence.json": (
            "af_monitoring_2025_2",
            {
                "size": 0,
                "query": mon(
                    ["ssh", "jupyter-ml", "jupyter-BinderHub", "jupyter-coffea"]
                ),
                "aggs": {
                    "kind": {
                        "terms": {"field": "kind", "size": 5},
                        "aggs": {
                            "snaps": {
                                "cardinality": {
                                    "field": "@timestamp",
                                    "precision_threshold": 40000,
                                }
                            },
                            "users": {
                                "terms": {"field": "users", "size": 2000},
                                "aggs": {
                                    "node": {
                                        "terms": {"field": "login_node", "size": 8}
                                    },
                                    "hour": hour("@timestamp"),
                                    "dow": dow("@timestamp"),
                                    "first": {"min": {"field": "@timestamp"}},
                                    "last": {"max": {"field": "@timestamp"}},
                                },
                            },
                        },
                    }
                },
            },
        ),
        "es_af_monitoring_ssh_days.json": (
            "af_monitoring_2025_2",
            {
                "size": 0,
                "query": mon(["ssh"]),
                "aggs": {
                    "snaps": slot,
                    "users": {
                        "terms": {"field": "users", "size": 2000},
                        "aggs": {"slots": slot, "days": days("@timestamp")},
                    },
                },
            },
        ),
        "es_af_monitoring_jupyter_days.json": (
            "af_monitoring_2025_2",
            {
                "size": 0,
                "query": mon(["jupyter-ml", "jupyter-BinderHub", "jupyter-coffea"]),
                "aggs": {
                    "kind": {
                        "terms": {"field": "kind", "size": 5},
                        "aggs": {
                            "first": {"min": {"field": "@timestamp"}},
                            "users": {
                                "terms": {"field": "users", "size": 2000},
                                "aggs": {"days": days("@timestamp")},
                            },
                        },
                    }
                },
            },
        ),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--out", default=str(pathlib.Path(__file__).parent.parent / "raw"))
    ap.add_argument("--print", action="store_true", help="print query bodies and exit")
    ap.add_argument(
        "--condor-until",
        default=None,
        help="stop the HTCondor queries at this date (YYYY-MM-DD, exclusive, Chicago time)",
    )
    a = ap.parse_args()
    qs = queries(a.year, a.condor_until)
    if a.print:
        print(
            json.dumps(
                {k: {"index": i, "body": b} for k, (i, b) in qs.items()}, indent=1
            )
        )
        return
    url, key = os.environ["ES_URL"].rstrip("/"), os.environ["ES_API_KEY"]
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, (index, body) in qs.items():
        req = urllib.request.Request(
            f"{url}/{index}/_search",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"ApiKey {key}",
            },
        )
        with urllib.request.urlopen(
            req, timeout=600, context=ssl.create_default_context()
        ) as r:
            (out / name).write_bytes(r.read())
        print("wrote", name)


if __name__ == "__main__":
    main()
