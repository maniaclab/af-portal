#!/usr/bin/env python3
"""Per-Owner HTCondor history for the stretch the af_condor ES feed missed.

condor_adstash stopped shipping to ES on 2026-12-07 (see DESIGN.md). This
reads history for jobs that left the queue after the last record ES holds
*for that schedd*, so it joins es_af_condor_by_owner.json with no overlap.
head04 comes from its htcondordb mirror (its history files rotate within
hours); the login schedds come from their history via head01. Aggregation runs
on those hosts and only per-owner sums come back over ssh.

  pixi run python wrapped2026/scripts/k8s_condor_tail.py

Requires ``ssh head01.af`` and ``ssh head04.af`` (~/.ssh/config: ProxyJump uct2-int).
"""

from __future__ import annotations

import json
import shlex
import subprocess

import arrow
from k8s_common import WINDOW_END, write_source

HOST = "head01.af"
# head04 runs the busiest schedd; its history files rotate within hours, so it is
# read from the htcondordb mirror on that host instead.
MIRROR_HOST = "head04.af"
MIRROR_SCHEDD = "head04.af.uchicago.edu"

# max(RecordTime) per ScheddName in ES af_condor* on 2026-12-18 (query below).
# A schedd absent from ES since Dec 1 falls back to the 2026-12-07T14:30Z cutoff.
ES_SEAM_QUERY = {
    "index": "af_condor*",
    "body": {
        "size": 0,
        "query": {
            "range": {"RecordTime": {"gte": 1796083200, "format": "epoch_second"}}
        },
        "aggs": {
            "by_schedd": {
                "terms": {"field": "ScheddName", "size": 20},
                "aggs": {"max_rt": {"max": {"field": "RecordTime"}}},
            }
        },
    },
}
DEFAULT_SEAM = 1796653800  # 2026-12-07T14:30:00Z
SEAMS = {
    "head04.af.uchicago.edu": 1796654068,
    "login03.af.uchicago.edu": 1796651176,
    "login01.af.uchicago.edu": 1796508558,
    "login04.af.uchicago.edu": 1796316045,
}

# Runs on HOST under /usr/bin/python3. RecordTime follows adstash: CompletionDate
# when set, else EnteredCurrentStatus. Universe 7 (Scheduler, i.e. DAGMan) and
# 12 (Local) are housekeeping, not payload, matching the ES extract.
REMOTE = r"""
import json, sys, collections, datetime, subprocess, zoneinfo
mode, seams, default_seam, t_end = sys.argv[1], json.loads(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
skip = set(json.loads(sys.argv[5]))
CHI = zoneinfo.ZoneInfo("America/Chicago")
RT = "(CompletionDate > 0 ? CompletionDate : EnteredCurrentStatus)"
PROJ = ["Owner", "JobStatus", "ExitCode", "CompletionDate", "EnteredCurrentStatus",
        "RemoteWallClockTime", "CpusProvisioned", "RemoteUserCpu", "RemoteSysCpu",
        "GpusProvisioned", "RequestGPUs"]


def num(v, default=0.0):
    # Values may be missing, None or "undefined" when the attribute is unset.
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def constraint(seam):
    return f"JobUniverse != 7 && JobUniverse != 12 && {RT} > {seam} && {RT} < {t_end}"


def mirror_ads(name, seam):
    # head04's htcondordb daemon mirrors its schedd history durably (since 2026-09-21),
    # unlike the schedd's own history files, which rotate within hours there.
    sql = f"SELECT {', '.join(PROJ)} FROM history WHERE {constraint(seam)}"
    out = subprocess.run(["htcondordb-cli", "-format", "json", "-e", sql],
                         capture_output=True, text=True, check=True).stdout
    # -format json prints one object per row (JSON lines), not an array.
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def schedd_ads(sad, seam):
    import htcondor2 as htcondor
    return htcondor.Schedd(sad).history(constraint=constraint(seam), projection=PROJ, match=-1)


def oldest_record(name):
    first = subprocess.run(["condor_history", "-name", name, "-forwards", "-limit", "1",
                            "-af", "CompletionDate", "EnteredCurrentStatus"],
                           capture_output=True, text=True).stdout.split()
    return next((int(x) for x in first if x.isdigit() and int(x) > 0), None)


if mode == "mirror":
    import socket
    sources = [(socket.getfqdn(), None)]
else:
    import htcondor2 as htcondor
    sources = [(s["Name"], s) for s in htcondor.Collector().locateAll(htcondor.DaemonTypes.Schedd)
               if s["Name"] not in skip]

out = {"schedds": {}, "owners": {}}
for name, sad in sources:
    seam = seams.get(name, default_seam)
    ads = mirror_ads(name, seam) if mode == "mirror" else schedd_ads(sad, seam)
    n = 0
    for ad in ads:
        n += 1
        o = out["owners"].setdefault(ad.get("Owner", "?"), {}).setdefault(name, collections.Counter())
        rt = int(num(ad.get("CompletionDate"))) or int(num(ad.get("EnteredCurrentStatus")))
        wall = num(ad.get("RemoteWallClockTime"))
        gpus = num(ad.get("GpusProvisioned"), num(ad.get("RequestGPUs")))
        st = int(num(ad.get("JobStatus"), -1))
        o["jobs"] += 1
        o["exit0_jobs"] += int(st == 4 and num(ad.get("ExitCode"), -1) == 0)
        o["completed_jobs"] += int(st == 4)
        o["removed_jobs"] += int(st == 3)
        o["core_s"] += wall * (num(ad.get("CpusProvisioned"), 1.0) or 1.0)
        o["wall_s"] += wall
        o["cpu_s"] += num(ad.get("RemoteUserCpu")) + num(ad.get("RemoteSysCpu"))
        o["gpu_s"] += wall * gpus
        o["gpu_jobs"] += int(gpus >= 1)
        o["max_wall_s"] = max(o["max_wall_s"], wall)
        o["first_rt"] = min(o.get("first_rt") or rt, rt)
        o["last_rt"] = max(o["last_rt"], rt)
        o["day:" + datetime.datetime.fromtimestamp(rt, CHI).strftime("%Y-%m-%d")] += 1
    out["schedds"][name] = {"seam": seam, "jobs": n, "oldest_schedd_history_record": oldest_record(name),
                            "source": "htcondordb mirror" if mode == "mirror" else "schedd history"}
json.dump(out, sys.stdout)
"""


def main() -> None:
    t_end = int(arrow.get(WINDOW_END).timestamp())
    raw = {"schedds": {}, "owners": {}}
    for host, mode in ((MIRROR_HOST, "mirror"), (HOST, "schedd")):
        proc = subprocess.run(
            # ssh hands its arguments to the remote shell, so quote them as one command.
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                host,
                shlex.join(
                    [
                        "/usr/bin/python3",
                        "-",
                        mode,
                        json.dumps(SEAMS),
                        str(DEFAULT_SEAM),
                        str(t_end),
                        json.dumps([MIRROR_SCHEDD]),
                    ]
                ),
            ],
            input=REMOTE,
            capture_output=True,
            text=True,
            check=True,
        )
        part = json.loads(proc.stdout)
        raw["schedds"].update(part["schedds"])
        for owner, per_schedd in part["owners"].items():
            raw["owners"].setdefault(owner, {}).update(per_schedd)

    users = {}
    for owner, per_schedd in raw["owners"].items():
        tot: dict = {"by_schedd": {}, "by_day": {}}
        for schedd, c in per_schedd.items():
            days = {k[4:]: v for k, v in c.items() if k.startswith("day:")}
            stats = {k: v for k, v in c.items() if not k.startswith("day:")}
            tot["by_schedd"][schedd] = stats
            for d, v in days.items():
                tot["by_day"][d] = tot["by_day"].get(d, 0) + v
        s = tot["by_schedd"].values()
        for k in (
            "jobs",
            "exit0_jobs",
            "completed_jobs",
            "removed_jobs",
            "core_s",
            "wall_s",
            "cpu_s",
            "gpu_s",
            "gpu_jobs",
        ):
            tot[k] = sum(x.get(k, 0) for x in s)
        tot["max_wall_s"] = max(x.get("max_wall_s", 0) for x in s)
        tot["first_rt"] = min(x["first_rt"] for x in s)
        tot["last_rt"] = max(x["last_rt"] for x in s)
        users[owner] = tot

    source = {
        "namespace": None,
        "workload": f"{MIRROR_SCHEDD} via htcondordb-cli on {MIRROR_HOST}; other schedds via collector from {HOST}",
        "db": "htcondordb history table (head04) and schedd history files (login01-04)",
        "queries": [
            {"es_seam": ES_SEAM_QUERY, "seams": SEAMS, "default_seam": DEFAULT_SEAM},
            {
                "htcondordb_sql": "SELECT Owner, JobStatus, ExitCode, CompletionDate, EnteredCurrentStatus, "
                "RemoteWallClockTime, CpusProvisioned, RemoteUserCpu, RemoteSysCpu, GpusProvisioned, RequestGPUs "
                "FROM history WHERE <same constraint as below>"
            },
            {
                "condor_history_constraint": "JobUniverse != 7 && JobUniverse != 12 && "
                "(CompletionDate > 0 ? CompletionDate : EnteredCurrentStatus) > <seam> && ... < 2027-01-01T00:00Z",
                "projection": "Owner JobStatus ExitCode CompletionDate EnteredCurrentStatus RemoteWallClockTime "
                "CpusProvisioned RemoteUserCpu RemoteSysCpu GpusProvisioned RequestGPUs",
            },
        ],
        "schedds": raw["schedds"],
        "notes": (
            "Owner is the AF unix name. Window starts after the last af_condor ES record per schedd, so it adds to "
            "es_af_condor_by_owner.json without overlap. core_s = RemoteWallClockTime*CpusProvisioned (1 if unset); "
            "gpu_s = RemoteWallClockTime*GpusProvisioned (RequestGPUs if unset); by_day in America/Chicago, keyed by "
            "RecordTime (job leaving the queue), not QDate as in es_af_condor_days.json."
        ),
    }
    path = write_source("condor_after_1207", source, users, [])
    print(path, len(users), "owners", {k: v["jobs"] for k, v in raw["schedds"].items()})


if __name__ == "__main__":
    main()
