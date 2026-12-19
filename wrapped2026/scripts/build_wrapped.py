#!/usr/bin/env python3
"""Build the AF Wrapped per-user JSON from raw source dumps.

Inputs (all under wrapped2026/raw/, see DESIGN.md for how each is produced):
  es_af_condor_by_owner.json        ES af_condor*           per-Owner job aggregates
  es_af_condor_days.json            ES af_condor*           per-Owner jobs per day
  es_af_monitoring_presence.json    ES af_monitoring_2025_2 ssh/jupyter presence per user
  es_af_monitoring_ssh_days.json    ES af_monitoring_2025_2 ssh presence per user per day
  es_af_monitoring_jupyter_days.json ES af_monitoring_2025_2 jupyter presence per user per day
  es_af_condor_hardware.json        ES af_condor*           per-Owner jobs and core-seconds per worker node,
                                    joined to ../node_hardware.json (CPU class, GPU device)
  ../institution_geo.json           hand-checked: institution -> canonical name, country, region, time zone
  graphite_ipmi_power.json          Graphite ipmi.af.<node>.pwrconsumption, mean wall power per node
  k8s_jupyter_gpu.json              GPU product per notebook session (CLAUDE_CODE_PROMPT_gpu.md)
  graphite_disk_<kind>.json         Graphite af.diskusage.<kind>.<user>
  graphite_login_procs_<node>.json  Graphite stats.af.<node>.users.<user>.*
  users.json                        CI-Connect export (name, institution, join/last-use)
  k8s_<source>.json                 cluster-side extracts (see CLAUDE_CODE_PROMPT.md), each
                                    {"_source": {...}, "users": {"<unix_name>": {...}}}:
                                    aflab, jupyterhub, coffeacasa, servicex, reana, mcp, dask
  Not merged: k8s_keycloak (15-day retention, not a 2026 total), k8s_harbor
  (one human user), k8s_condor_after_1207 (complete for head04 while the ES
  ledger is not - merge only after af_condor is backfilled and re-fetched).

Output: wrapped2026/data/wrapped<year>.json
  {"_meta": {...}, "facility": {...}, "users": {"<unix_name>": {...}}}

Stdlib only (Python >= 3.9).
"""

import argparse
import datetime as dt
import glob
import json
import math
import pathlib
import re
import statistics
from collections import Counter, defaultdict
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Chicago")  # all hour/day bucketing is facility-local time
SNAP_MIN = 5  # af_monitoring snapshot cadence (minutes)
HALF_HOUR = 0.5  # graphite stats.af.* native step in the yearly archive

# Tunable constants behind the "fun" equivalences. These are presentation
# choices, not measurements - change them here, they are echoed into _meta.
CONSTANTS = {
    # approximate flying time Chicago <-> Geneva, both directions, one stop
    "roundtrip_flight_to_cern_hours": 22.0,
    "hours_per_year": 8766.0,
    # --- LHC / Higgs ---
    # SM prediction for sigma(pp->H) at 13.6 TeV, quoted in ATLAS arXiv:2306.11379
    "higgs_xsec_pb_13p6TeV": 59.9,
    # sustained (levelled) Run 3 luminosity, ATLAS Run 3 detector paper arXiv:2305.16623
    "lhc_lumi_cm2s": 2.0e34,
    # LHC Higgs WG branching ratios at m_H = 125 GeV (entered from memory: verify)
    "br_h_gamgam": 2.27e-3,
    "br_h_4l": 1.24e-4,
    "lhc_revolution_hz": 11245.0,
    "lhc_bunch_crossing_hz": 40.0e6,
    "neutron_lifetime_s": 878.4,  # PDG mean life (entered from memory: verify)
    # --- people ---
    "physics_phd_years": 6.0,  # AIP: median time to a US physics PhD
    "work_week_hours": 40.0,
    # --- energy ---
    # Only used when raw/graphite_ipmi_power.json is missing. Normally watts per
    # hardware thread are measured per CPU class from the servers' IPMI power
    # sensors (see class_power() below) and this value is ignored.
    "watts_per_core": 6.0,
    "kcal_per_kwh": 860.4,
    "milk_chocolate_kcal_per_g": 5.35,  # USDA: 535 kcal per 100 g
    "swiss_chocolate_bar_g": 100.0,  # the standard tablet
    "joules_per_kwh": 3.6e6,
    "c_m_per_s": 299792458.0,
    "joules_per_tev": 1.602176634e-7,
    "pp_collision_tev": 13.6,
    # --- datasets and papers ---
    "higgs_discovery_dataset_fb": 10.6,  # ATLAS 2012: 4.8 (7 TeV) + 5.8 (8 TeV) fb-1 (from memory: verify)
    "run2_dataset_fb": 140.0,  # ATLAS Run 2 physics dataset (from memory: verify)
    "hl_lhc_dataset_fb": 3000.0,
    "atlas_first_papers": 1000,  # 1000th collision paper submitted 18 June 2021 (atlas.cern)
    "atlas_scientific_authors": 3000,  # "almost 3000 scientific authors" (atlas.cern, 2021)
    "grad_student_kcal_per_day": 2000.0,
}
EXACT_RANK_CUTOFF = 20  # show "#7 of 331" at or above this, a percentile below
MIN_GROUP = 5  # smallest institution / cohort we rank within
MIN_JOBS_FOR_QUALITY = (
    100  # completed jobs needed to be ranked on exit rate / efficiency
)


def read_json(path):
    with open(path) as f:
        return json.load(f)


def load(raw, name):
    p = raw / name
    return read_json(p) if p.exists() else None


def iso(ms):
    if ms is None:
        return None
    return dt.datetime.fromtimestamp(ms / 1000, TZ).isoformat(timespec="seconds")


def streak(days):
    """Longest run of consecutive calendar days in an iterable of YYYY-MM-DD."""
    ds = sorted(dt.date.fromisoformat(d) for d in set(days))
    best = cur = 0
    prev = None
    for d in ds:
        cur = cur + 1 if prev and (d - prev).days == 1 else 1
        best = max(best, cur)
        prev = d
    return best


def hist(buckets, n, offset=0, scale=1.0):
    """ES terms buckets keyed '0'..'n-1' (or 1..n with offset=1) -> dense list."""
    out = [0] * n
    for b in buckets:
        k = int(b["key"]) - offset
        if 0 <= k < n:
            out[k] = round(b["doc_count"] * scale, 2)
    return out


def argmax(xs):
    return max(range(len(xs)), key=lambda i: xs[i]) if any(xs) else None


def day_stats(buckets):
    if not buckets:
        return {"active_days": 0, "longest_streak_days": 0, "busiest_day": None}
    top = max(buckets, key=lambda b: b["doc_count"])
    return {
        "active_days": len(buckets),
        "longest_streak_days": streak(b["key_as_string"] for b in buckets),
        "busiest_day": {"date": top["key_as_string"], "count": top["doc_count"]},
    }


def parse_ci_date(s):
    try:
        return dt.datetime.strptime(
            s.replace(" UTC", ""), "%Y-%b-%d %H:%M:%S.%f"
        ).replace(tzinfo=dt.UTC)
    except (AttributeError, ValueError):  # missing or malformed date
        return None


# --------------------------------------------------------------------------
def condor_block(b, days):
    j = b["j"]
    n = j["doc_count"]
    if n == 0:
        return None
    ok = j["ok"]["doc_count"]
    completed = j["completed"]["doc_count"]
    removed = j["removed"]["doc_count"]
    failed = completed - ok
    core_h = j["core_s"]["value"] / 3600
    cpu_h = (j["ucpu_s"]["value"] + j["scpu_s"]["value"]) / 3600
    months = [0] * 12
    for m in j["months"]["buckets"]:
        months[dt.datetime.fromtimestamp(m["key"] / 1000, TZ).month - 1] += m[
            "doc_count"
        ]
    by_hour = hist(j["hour"]["buckets"], 24)
    by_dow = hist(j["dow"]["buckets"], 7, offset=1)  # Mon=0 .. Sun=6
    node = j["topnode"]["buckets"][0] if j["topnode"]["buckets"] else None
    out = {
        "jobs": n,
        "succeeded": ok,
        "failed": failed,  # completed with non-zero exit code
        "removed": removed,  # left the queue via condor_rm or policy
        "removed_by_user": j["removed"]["by_user"]["doc_count"],
        "failure_rate": round(failed / completed, 4) if completed else None,
        "dagman_runs": b["dags"]["doc_count"],
        "core_hours": round(core_h, 1),
        "wall_hours": round(j["wall_s"]["value"] / 3600, 1),
        "cpu_hours": round(cpu_h, 1),
        "cpu_efficiency": round(cpu_h / core_h, 3) if core_h else None,
        "gpu_jobs": j["gpu"]["doc_count"],
        "gpu_hours": round(j["gpu"]["gpu_s"]["value"] / 3600, 1),
        "max_memory_gb": round((j["max_mem_mb"]["value"] or 0) / 1024, 2),
        "longest_job_hours": round((j["longest_s"]["value"] or 0) / 3600, 1),
        "max_cpus_single_job": int(j["max_cpus"]["value"] or 0),
        "first_job": iso(j["first"]["value"]),
        "last_job": iso(j["last"]["value"]),
        "by_month": months,
        "by_hour": by_hour,
        "by_dow": by_dow,
        "peak_hour": argmax(by_hour),
        "peak_dow": argmax(by_dow),
        "weekend_fraction": round((by_dow[5] + by_dow[6]) / max(1, sum(by_dow)), 3),
        "distinct_worker_nodes": j["nodes"]["value"],
        "favorite_worker_node": {
            "name": node["key"].split(".")[0],
            "jobs": node["doc_count"],
        }
        if node
        else None,
        "submit_hosts": {
            s["key"].split(".")[0]: s["doc_count"] for s in j["schedd"]["buckets"]
        },
        "biggest_single_submit": int(j["biggest_submit"]["value"] or 0),
        "dask_worker_jobs": j["dask"]["doc_count"],
        "avg_queue_wait_minutes": round(j["wait_s"]["value"] / 60, 1)
        if j["wait_s"]["value"] is not None
        else None,
        "top_failure_exit_codes": [
            {"code": c["key"], "jobs": c["doc_count"]}
            for c in j["failcodes"]["codes"]["buckets"]
        ],
    }
    out.update(day_stats(days))
    return out


def presence_block(p, slots=None, days=None):
    """af_monitoring snapshot presence (one doc per 5 min the user was seen)."""
    snaps = p["doc_count"]
    by_hour = hist(p["hour"]["buckets"], 24, scale=SNAP_MIN / 60)
    by_dow = hist(p["dow"]["buckets"], 7, offset=1, scale=SNAP_MIN / 60)
    nodes = {
        n["key"].split(".")[0]: round(n["doc_count"] * SNAP_MIN / 60, 1)
        for n in p["node"]["buckets"]
    }
    out = {
        # for ssh a user on two login nodes at once is two docs -> session_hours
        "session_hours": round(snaps * SNAP_MIN / 60, 1),
        "hours": round((slots if slots is not None else snaps) * SNAP_MIN / 60, 1),
        "first_seen": p["first"]["value_as_string"],
        "last_seen": p["last"]["value_as_string"],
        "by_hour": by_hour,
        "by_dow": by_dow,
        "peak_hour": argmax(by_hour),
        "peak_dow": argmax(by_dow),
        "weekend_fraction": round((by_dow[5] + by_dow[6]) / max(1e-9, sum(by_dow)), 3),
    }
    if nodes:
        out["hours_by_login_node"] = nodes
        out["favorite_login_node"] = max(nodes, key=nodes.get)
    if days is not None:
        ds = day_stats(days)
        if ds["busiest_day"]:
            ds["busiest_day"] = {
                "date": ds["busiest_day"]["date"],
                "hours": round(ds["busiest_day"]["count"] * SNAP_MIN / 60, 1),
            }
        out.update(ds)
    return out


def login_procs_block(user, procs_by_node):
    per_node, days, cpu, rss, agent, git = {}, set(), 0.0, 0.0, 0.0, 0.0
    for node, users in procs_by_node.items():
        u = users.get(user)
        if not u:
            continue
        hh = sum(v for _, v in u.get("active_halfhours", []))
        per_node[node] = round(hh * HALF_HOUR, 1)
        days |= {t for t, _ in u.get("active_halfhours", [])}
        cpu += sum(v for _, v in u.get("cpu_sum", []))
        rss = max([rss] + [v for _, v in u.get("rss_max", [])])
        agent += sum(v for _, v in u.get("agent_halfhours", []))
        git += sum(v for _, v in u.get("git_halfhours", []))
    if not per_node:
        return None
    return {
        "node_hours_with_processes": round(sum(per_node.values()), 1),
        "days_with_processes": len(days),
        "hours_by_login_node": per_node,
        # cpu is the 30-min mean of summed ps %cpu -> percent-of-one-core
        "cpu_core_hours": round(cpu / 100 * HALF_HOUR, 1),
        "peak_rss_gb": round(rss / 1e9, 2),
        # agent_procs is not reported: on a login node it is mostly ssh-agent,
        # so it says nothing about AI agents.
        "git_hours": round(git * HALF_HOUR, 1),
    }


def disk_block(user, disk):
    d = {k: v.get(user) for k, v in disk.items()}
    if not d.get("data"):
        return None
    first, last = d["data"].get("first"), d["data"].get("last")
    out = {"data_bytes": last[1] if last else None}
    if first and last:
        out["data_bytes_start_of_year"] = first[1]
        out["data_growth_bytes"] = last[1] - first[1]
    nf = d.get("numfiles") or {}
    if nf.get("last"):
        out["num_files"] = int(nf["last"][1])
        if nf.get("first"):
            out["num_files_growth"] = int(nf["last"][1] - nf["first"][1])
    q = (d.get("maxquotabyte") or {}).get("last")
    if q and q[1]:
        out["quota_bytes"] = q[1]
        if out["data_bytes"] is not None:
            out["quota_used_fraction"] = round(out["data_bytes"] / q[1], 3)
    lm = (d.get("lastmodified") or {}).get("last")
    if lm and lm[1]:
        out["last_modified"] = iso(lm[1] * 1000)
    for k in ("cold", "work"):
        v = (d.get(k) or {}).get("last")
        if v:
            out[f"{k}_bytes"] = v[1]
    return out


def badges(u):
    """Rule-based badges; first one is the headline 'archetype'."""
    c, s, j, d = (u.get(k) or {} for k in ("condor", "ssh", "jupyter", "disk"))
    r = u.get("ranks", {})
    b = []

    def top(metric, pct):
        return r.get(metric, {}).get("top_percent", 100) <= pct

    if c.get("core_hours", 0) > 0 and top("core_hours", 5):
        b.append(("batch-titan", "Batch Titan", "Top 5% of the facility by core-hours"))
    if c.get("gpu_hours", 0) >= 24:
        b.append(
            (
                "gpu-whisperer",
                "GPU Whisperer",
                "A day or more of GPU time through HTCondor",
            )
        )
    if c.get("dask_worker_jobs", 0) >= 100:
        b.append(
            (
                "dask-wrangler",
                "Dask Wrangler",
                "Scaled out with Dask workers on the batch system",
            )
        )
    jh = sum(v.get("hours", 0) for v in j.values()) if j else 0
    if jh >= 50 and jh > s.get("hours", 0):
        b.append(
            (
                "notebook-native",
                "Notebook Native",
                "More time in Jupyter than in a terminal",
            )
        )
    if c.get("longest_job_hours", 0) >= 48:
        b.append(("marathoner", "Marathoner", "A single job ran for two days or more"))
    if c.get("jobs", 0) >= 1000 and (c.get("failure_rate") or 0) >= 0.5:
        b.append(
            (
                "chaos-agent",
                "Chaos Agent",
                "More than half of completed jobs exited non-zero",
            )
        )
    if (
        c.get("jobs", 0) >= 1000
        and (c.get("failure_rate") is not None)
        and c["failure_rate"] <= 0.01
    ):
        b.append(
            ("clean-sheet", "Clean Sheet", "99%+ of completed jobs exited cleanly")
        )
    ph = c.get("peak_hour") if c.get("jobs", 0) >= 100 else s.get("peak_hour")
    if ph is not None and (ph >= 22 or ph <= 4):
        b.append(
            (
                "night-owl",
                "Night Owl",
                "Peak activity between 10pm and 5am Chicago time",
            )
        )
    wf = (
        c.get("weekend_fraction")
        if c.get("jobs", 0) >= 100
        else s.get("weekend_fraction")
    )
    if wf is not None and wf >= 0.35:
        b.append(
            (
                "weekend-warrior",
                "Weekend Warrior",
                "Over a third of activity on weekends",
            )
        )
    if max(c.get("longest_streak_days", 0), s.get("longest_streak_days", 0)) >= 30:
        b.append(("streaker", "On a Streak", "Active 30+ days in a row"))
    if d.get("data_bytes", 0) and top("data_bytes", 5):
        b.append(("data-hoarder", "Data Hoarder", "Top 5% by /data usage"))
    if s.get("hours", 0) >= 24 * 100:
        b.append(
            ("always-on", "Always On", "Logged in for the equivalent of 100+ days")
        )
    if u["profile"].get("joined_this_year"):
        b.append(("class-of", "Class of the Year", "Joined the facility this year"))
    if (u.get("servicex") or {}).get("requests", 0) >= 100:
        b.append(("columnar", "Columnar Connoisseur", "100+ ServiceX transforms"))
    if (u.get("reana") or {}).get("workflows", 0) >= 100:
        b.append(("reproducible", "Reproducible", "100+ REANA workflows"))
    if (u.get("mcp") or {}).get("tool_calls", 0) >= 500:
        b.append(
            ("tool-caller", "Tool Caller", "500+ calls through the AF MCP gateway")
        )
    if not b and u["has_activity"]:
        b.append(("explorer", "Explorer", "Kicked the tires this year"))
    return [{"id": i, "title": t, "why": w} for i, t, w in b]


def expand_nodes(spec):
    """'c001-c019' or 'g003,g006' -> set of short host names."""
    out = set()
    for part in spec.split(","):
        m = re.fullmatch(r"([a-z]+)(\d+)-[a-z]+(\d+)", part.strip())
        if m:
            out |= {f"{m[1]}{i:0{len(m[2])}d}" for i in range(int(m[2]), int(m[3]) + 1)}
        else:
            out.add(part.strip())
    return out


def class_power(hw, power):
    """Measured wall watts per hardware thread for each CPU class.

    power: {node: {"avg_watts": mean IPMI pwrconsumption over the year}}.
    Classes with no reporting node get the mean of the measured classes.
    Wall power of the whole server divided by its threads: it includes idle
    draw, memory, disks and fans, but not cooling or power distribution.
    """
    out = {}
    for cid, c in hw["cpu_classes"].items():
        ws = [power[n]["avg_watts"] for n in expand_nodes(c["nodes"]) if n in power]
        if ws:
            out[cid] = {
                "watts_per_thread": round(sum(ws) / len(ws) / c["threads_per_node"], 2),
                "watts_per_node": round(sum(ws) / len(ws)),
                "nodes_measured": len(ws),
                "basis": "measured",
            }
    mean = sum(v["watts_per_thread"] for v in out.values()) / len(out) if out else None
    for cid in hw["cpu_classes"]:
        if cid not in out and mean:
            out[cid] = {
                "watts_per_thread": round(mean, 2),
                "nodes_measured": 0,
                "basis": "mean of measured classes",
            }
    return out


def hardware_block(b, hw):
    """Which CPU generations and GPUs one owner's jobs ran on."""
    node_class = {
        n: cid for cid, c in hw["cpu_classes"].items() for n in expand_nodes(c["nodes"])
    }
    acc = defaultdict(lambda: {"jobs": 0, "core_hours": 0.0})
    for n in b["nodes"]["buckets"]:
        short = n["key"].split(".")[0]
        cid = node_class.get(short) or (
            "mwt2" if n["key"].endswith(".mwt2.org") else "unknown"
        )
        acc[cid]["jobs"] += n["doc_count"]
        acc[cid]["core_hours"] += n["core_s"]["value"] / 3600
    known = {
        k: v for k, v in acc.items() if k in hw["cpu_classes"] and v["core_hours"] > 0
    }
    if not known:
        return None
    tot = sum(v["core_hours"] for v in known.values())
    mix = sorted(
        (
            {
                "id": k,
                "label": hw["cpu_classes"][k]["label"],
                "server": hw["cpu_classes"][k]["server"],
                "cpu_model": hw["cpu_classes"][k].get("cpu_model"),
                "threads_per_node": hw["cpu_classes"][k]["threads_per_node"],
                "in_service": hw["cpu_classes"][k]["in_service"],
                "jobs": v["jobs"],
                "core_hours": round(v["core_hours"], 1),
                "share": round(v["core_hours"] / tot, 3),
            }
            for k, v in known.items()
        ),
        key=lambda x: -x["core_hours"],
    )
    real = [n for n in b["nodes"]["buckets"] if n["key"].split(".")[0] in node_class]
    out = {
        # most-used worker by job count ("UNKNOWN" and off-site names excluded)
        "favorite_node": max(real, key=lambda n: n["doc_count"])["key"].split(".")[0]
        if real
        else None,
        "favorite_cpu": mix[0],
        "cpu_mix": mix,
        "cpu_generations_used": len(mix),
        # core-hour-weighted year the hardware went into service
        "avg_cpu_vintage": round(
            sum(
                hw["cpu_classes"][k]["in_service"] * v["core_hours"]
                for k, v in known.items()
            )
            / tot,
            1,
        ),
        "jobs_on_mwt2_workers": acc["mwt2"]["jobs"] if "mwt2" in acc else 0,
    }
    gp = defaultdict(lambda: {"jobs": 0, "gpu_hours": 0.0, "nodes": {}})
    for n in b["gpu"]["nodes"]["buckets"]:
        short = n["key"].split(".")[0]
        dev = (hw["gpu_nodes"].get(short) or {}).get("device", "unknown GPU")
        gp[dev]["jobs"] += n["doc_count"]
        gp[dev]["gpu_hours"] += n["gpu_s"]["value"] / 3600
        gp[dev]["nodes"][short] = n["doc_count"]
    if gp:
        gmix = sorted(
            (
                {
                    "device": d,
                    "jobs": v["jobs"],
                    "gpu_hours": round(v["gpu_hours"], 1),
                    "favorite_node": max(v["nodes"], key=v["nodes"].get),
                }
                for d, v in gp.items()
            ),
            key=lambda x: -x["gpu_hours"],
        )
        out["favorite_gpu"] = gmix[0]
        out["gpu_mix"] = gmix
    return out


def merge_k8s(u, unix, kx):
    """Fold the cluster-side extracts into one user's record."""
    jup = u.get("jupyter") or {}

    # af-portal JupyterLab: hours stay from the ES snapshots, launches from pods
    a = kx["aflab"].get(unix)
    if a:
        b = jup.setdefault(
            "jupyterlab",
            {"hours": round(a["pod_hours"], 1), "hours_source": "pod lifetime"},
        )
        b.update(
            launches=a["notebooks_created"],
            longest_session_hours=a["longest_pod_hours"],
            gpu_sessions=a["gpu_pods"],
            gpu_hours_reserved=round(a["gpu_pod_hours"], 1),
            first_launch=a["first_launch"],
            last_launch=a["last_launch"],
        )
    h = kx["jupyterhub"].get(unix)
    if h and h.get("servers_launched"):
        b = jup.setdefault(
            "binderhub",
            {"hours": round(h["session_hours"], 1), "hours_source": "pod lifetime"},
        )
        b.update(
            launches=h["servers_launched"],
            longest_session_hours=h["longest_session_hours"],
            gpu_sessions=h.get("gpu_sessions", 0),
            gpu_hours_reserved=round(h.get("gpu_hours", 0), 1),
            top_repos_or_images=h.get("top_repos_or_images", [])[:3],
            first_launch=h["first_launch"],
            last_launch=h["last_launch"],
        )
    c = kx["coffeacasa"].get(unix)
    if c and c.get("sessions"):
        hows = {i.get("how") for i in c.get("coffea_identities", [])}
        if hows - {"name_match_unverified"}:  # skip identities joined on full name only
            jup["coffea_casa"] = {
                "hours": round(c["session_hours"], 1),
                "hours_source": "pod lifetime",
                "launches": c["sessions"],
                "longest_session_hours": c["longest_session_hours"],
                "gpu_sessions": c.get("gpu_sessions", 0),
                "top_images": c.get("top_images", [])[:3],
                "first_launch": c["first_launch"],
                "last_launch": c["last_launch"],
            }
    if jup:
        u["jupyter"] = jup

    x = kx["servicex"].get(unix)
    if x and x.get("requests"):
        u["servicex"] = {
            k: x.get(k)
            for k in (
                "requests",
                "requests_complete",
                "requests_canceled",
                "requests_bad_dataset",
                "files_processed",
                "files_failed",
                "events",
                "input_bytes",
                "output_bytes",
                "distinct_dids",
                "distinct_codegens",
                "first_request",
                "last_request",
            )
        }
        u["servicex"]["busiest_day"] = {
            "date": x.get("busiest_day"),
            "requests": x.get("busiest_day_requests"),
        }
    r = kx["reana"].get(unix)
    if r and r.get("workflows"):
        u["reana"] = {
            "workflows": r["workflows"],
            "ran": r["ran"],
            "by_engine": r.get("by_engine", {}),
            "run_hours": round(r.get("cpu_seconds", 0) / 3600, 1),
            "longest_run_hours": round(r.get("longest_cpu_seconds", 0) / 3600, 1),
            "busiest_day": {
                "date": r.get("busiest_day"),
                "workflows": r.get("busiest_day_workflows"),
            },
            "first_workflow": r.get("first_workflow"),
            "last_workflow": r.get("last_workflow"),
        }
    m = (kx["mcp"].get(unix) or {}).get("platform")
    if m and m.get("tool_calls"):
        u["mcp"] = {
            k: m.get(k)
            for k in (
                "tool_calls",
                "distinct_tools",
                "distinct_mcp_servers",
                "failures",
                "state_changing_calls",
                "feedback_reports",
                "top_tools",
                "calls_per_month",
                "busiest_day",
                "first_call",
                "last_call",
            )
        }
        u["mcp"]["top_tools"] = (u["mcp"]["top_tools"] or [])[:5]
    d = kx["dask"].get(unix)
    if d and d.get("clusters_created"):
        u["dask"] = {
            k: d.get(k)
            for k in (
                "clusters_created",
                "worker_jobs",
                "worker_hours",
                "worker_core_hours",
                "max_workers_in_one_cluster",
            )
        }


# --------------------------------------------------------------------------
def main():
    here = pathlib.Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--raw", default=str(here / "raw"))
    ap.add_argument("--users", default=str(here / "raw" / "users.json"))
    ap.add_argument("--out", default=None)
    ap.add_argument(
        "--condor-through",
        default="2026-11-30",
        help="last day covered by the HTCondor dumps (matches fetch_es.py --condor-until minus a day)",
    )
    a = ap.parse_args()
    raw = pathlib.Path(a.raw)
    out_path = pathlib.Path(a.out or here / "data" / f"wrapped{a.year}.json")

    directory = read_json(a.users)
    cond = load(raw, "es_af_condor_by_owner.json")
    cond_days = load(raw, "es_af_condor_days.json")
    presence = load(raw, "es_af_monitoring_presence.json")
    ssh_days = load(raw, "es_af_monitoring_ssh_days.json")
    jup_days = load(raw, "es_af_monitoring_jupyter_days.json")

    owners = {b["key"]: b for b in cond["aggregations"]["owners"]["buckets"]}
    owner_days = {
        b["key"]: b["days"]["buckets"]
        for b in cond_days["aggregations"]["owners"]["buckets"]
    }
    kinds = {
        k["key"]: {u["key"]: u for u in k["users"]["buckets"]}
        for k in presence["aggregations"]["kind"]["buckets"]
    }
    ssh_d = {u["key"]: u for u in ssh_days["aggregations"]["users"]["buckets"]}
    jup_d = {
        k["key"]: {u["key"]: u["days"]["buckets"] for u in k["users"]["buckets"]}
        for k in jup_days["aggregations"]["kind"]["buckets"]
    }
    disk = {
        pathlib.Path(p).stem.replace("graphite_disk_", ""): read_json(p)
        for p in glob.glob(str(raw / "graphite_disk_*.json"))
    }
    procs = {
        pathlib.Path(p).stem.replace("graphite_login_procs_", ""): read_json(p)
        for p in glob.glob(str(raw / "graphite_login_procs_*.json"))
    }
    JUP = {"jupyter-ml": "jupyterlab", "jupyter-BinderHub": "binderhub"}
    geo_path = here / "institution_geo.json"
    geo = read_json(geo_path)["institutions"] if geo_path.exists() else {}
    hw_path = here / "node_hardware.json"
    hw = read_json(hw_path) if hw_path.exists() else None
    power = class_power(hw, load(raw, "graphite_ipmi_power.json") or {}) if hw else {}
    jgpu = (load(raw, "k8s_jupyter_gpu.json") or {}).get("users", {})
    hw_raw = load(raw, "es_af_condor_hardware.json")
    hw_owners = (
        {b["key"]: b for b in hw_raw["aggregations"]["owners"]["buckets"]}
        if hw_raw
        else {}
    )
    k8s = {
        n: (load(raw, f"k8s_{n}.json") or {})
        for n in (
            "aflab",
            "jupyterhub",
            "coffeacasa",
            "servicex",
            "reana",
            "mcp",
            "dask",
        )
    }
    kx = {n: d.get("users", {}) for n, d in k8s.items()}

    users = {}
    for unix, prof in directory.items():
        joined = parse_ci_date(prof.get("join_date", ""))
        g = geo.get(prof.get("institution")) or {}
        offset = None
        if g.get("timezone"):
            # standard-time UTC offset, so US Eastern and Toronto are one group
            offset = (
                dt.datetime(a.year, 1, 15, tzinfo=ZoneInfo(g["timezone"]))
                .utcoffset()
                .total_seconds()
                / 3600
            )
        u = {
            "profile": {
                "unix_name": unix,
                "name": prof.get("name"),
                "institution": g.get("canonical") or prof.get("institution"),
                "institution_as_entered": prof.get("institution"),
                "country": g.get("country"),
                "region": g.get("region"),  # US state or Canadian province
                "timezone": g.get("timezone"),
                "utc_offset": offset,
                "join_date": joined.date().isoformat() if joined else None,
                "joined_this_year": bool(joined and joined.year == a.year),
                "member_days": (
                    dt.datetime(a.year, 12, 31, tzinfo=dt.UTC) - joined
                ).days
                if joined
                else None,
            }
        }
        if unix in owners:
            c = condor_block(owners[unix], owner_days.get(unix, []))
            if c:
                u["condor"] = c
                if hw and unix in hw_owners:
                    h = hardware_block(hw_owners[unix], hw)
                    if h:
                        c["hardware"] = h
        if unix in kinds.get("ssh", {}):
            sd = ssh_d.get(unix, {})
            u["ssh"] = presence_block(
                kinds["ssh"][unix],
                slots=sd.get("slots", {}).get("value"),
                days=sd.get("days", {}).get("buckets"),
            )
        jup = {}
        for kind, label in JUP.items():
            if unix in kinds.get(kind, {}):
                jup[label] = presence_block(
                    kinds[kind][unix], days=jup_d.get(kind, {}).get(unix)
                )
        if jup:
            u["jupyter"] = jup
        lp = login_procs_block(unix, procs)
        if lp:
            u["login_procs"] = lp
        dk = disk_block(unix, disk)
        if dk:
            u["disk"] = dk
        merge_k8s(u, unix, kx)
        g = jgpu.get(unix)
        if g and g.get("by_product") and "jupyter" in u:
            prods = [
                {
                    "product": x["product"],
                    "sessions": x["sessions"],
                    "gpu_hours_reserved": round(x["gpu_hours_reserved"], 1),
                }
                for x in g["by_product"]
                if x["product"] != "unknown" and x["gpu_hours_reserved"] > 0
            ]
            if prods:
                u["jupyter_gpu"] = {
                    "favorite": prods[0],
                    "by_product": prods,
                    "products_used": len(prods),
                    "gpu_hours_reserved": round(
                        sum(x["gpu_hours_reserved"] for x in prods), 1
                    ),
                }
        u["has_activity"] = any(
            k in u
            for k in (
                "condor",
                "ssh",
                "jupyter",
                "login_procs",
                "servicex",
                "reana",
                "mcp",
                "dask",
            )
        )
        users[unix] = u

    # ---- ranks ----------------------------------------------------------
    def C(u, k, d=0):
        return (u.get("condor") or {}).get(k) or d

    def S(u, k, d=0):
        return (u.get("ssh") or {}).get(k) or d

    def D(u, k, d=0):
        return (u.get("disk") or {}).get(k) or d

    def quality(u, k):
        c = u.get("condor") or {}
        if c.get("succeeded", 0) + c.get("failed", 0) < MIN_JOBS_FOR_QUALITY:
            return 0
        if k == "clean_exit_rate":
            return 1 - c["failure_rate"] if c.get("failure_rate") is not None else 0
        return c.get(k) or 0

    metrics = {
        # volume
        "core_hours": lambda u: C(u, "core_hours"),
        "jobs": lambda u: C(u, "jobs"),
        "gpu_hours": lambda u: C(u, "gpu_hours"),
        "ssh_hours": lambda u: S(u, "hours"),
        "jupyter_hours": lambda u: sum(
            v["hours"] for v in (u.get("jupyter") or {}).values()
        ),
        "jupyter_launches": lambda u: sum(
            v.get("launches", 0) for v in (u.get("jupyter") or {}).values()
        ),
        "servicex_requests": lambda u: (u.get("servicex") or {}).get("requests") or 0,
        "servicex_events": lambda u: (u.get("servicex") or {}).get("events") or 0,
        "reana_workflows": lambda u: (u.get("reana") or {}).get("workflows") or 0,
        "mcp_tool_calls": lambda u: (u.get("mcp") or {}).get("tool_calls") or 0,
        "data_bytes": lambda u: D(u, "data_bytes"),
        "num_files": lambda u: D(u, "num_files"),
        "data_growth_bytes": lambda u: max(0, D(u, "data_growth_bytes")),
        # extremes
        "longest_job_hours": lambda u: C(u, "longest_job_hours"),
        "biggest_single_submit": lambda u: C(u, "biggest_single_submit"),
        "busiest_day_jobs": lambda u: (C(u, "busiest_day", {}) or {}).get("count", 0),
        "distinct_worker_nodes": lambda u: C(u, "distinct_worker_nodes"),
        "batch_active_days": lambda u: C(u, "active_days"),
        "batch_streak_days": lambda u: C(u, "longest_streak_days"),
        "ssh_active_days": lambda u: S(u, "active_days"),
        "ssh_streak_days": lambda u: S(u, "longest_streak_days"),
        # quality (flattering direction only; needs MIN_JOBS_FOR_QUALITY)
        "clean_exit_rate": lambda u: quality(u, "clean_exit_rate"),
        "cpu_efficiency": lambda u: quality(u, "cpu_efficiency"),
    }

    def rank_entry(i, n):
        e = {"rank": i + 1, "of": n, "top_percent": max(1, round(100 * (i + 1) / n))}
        e["show"] = "rank" if i + 1 <= EXACT_RANK_CUTOFF else "percent"
        return e

    def rank_all(pairs):
        """pairs: [(value, key)] with value > 0 -> {key: entry}; ties share the better rank."""
        vals = sorted(pairs, reverse=True)
        out, n, prev, pos = {}, len(vals), None, 0
        for i, (v, k) in enumerate(vals):
            if v != prev:
                pos, prev = i, v
            out[k] = rank_entry(pos, n)
        return out

    medians = {}
    for m, f in metrics.items():
        pairs = [(f(u), k) for k, u in users.items() if f(u) > 0]
        for k, e in rank_all(pairs).items():
            users[k].setdefault("ranks", {})[m] = e
        vs = sorted(v for v, _ in pairs)
        medians[m] = vs[len(vs) // 2] if vs else None

    # time slices: where does each user rank highest? (batch jobs by submit
    # hour / weekday / month, ssh hours by hour of day)
    DOW = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    MON = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]
    slices = [
        ("batch_hour", "condor", "by_hour", 24, lambda i: f"{i:02d}:00"),
        ("batch_weekday", "condor", "by_dow", 7, lambda i: DOW[i]),
        ("batch_month", "condor", "by_month", 12, lambda i: MON[i]),
        ("ssh_hour", "ssh", "by_hour", 24, lambda i: f"{i:02d}:00"),
    ]
    for name, block, field, n, label in slices:
        best = {}
        for i in range(n):
            pairs = [
                (u[block][field][i], k)
                for k, u in users.items()
                if block in u and u[block][field][i] > 0
            ]
            for k, e in rank_all(pairs).items():
                cand = dict(e, slot=i, label=label(i), value=users[k][block][field][i])
                cur = best.get(k)
                if cur is None or (cand["rank"], -cand["value"]) < (
                    cur["rank"],
                    -cur["value"],
                ):
                    best[k] = cand
        for k, e in best.items():
            users[k].setdefault("best_slice_ranks", {})[name] = e

    # cohorts: same join year, same institution (only groups >= MIN_GROUP)
    def group_ranks(label, keyfn):
        groups = defaultdict(list)
        for k, u in users.items():
            g = keyfn(u)
            if g and u["has_activity"]:
                groups[g].append(k)
        for g, members in groups.items():
            if len(members) < MIN_GROUP:
                continue
            for m in ("core_hours", "jobs", "ssh_hours", "data_bytes"):
                pairs = [
                    (metrics[m](users[k]), k)
                    for k in members
                    if metrics[m](users[k]) > 0
                ]
                if len(pairs) < MIN_GROUP:
                    continue
                for k, e in rank_all(pairs).items():
                    e.pop("show")
                    users[k].setdefault("group_ranks", {}).setdefault(
                        label, {"group": g, "active_members": len(members)}
                    )[m] = e

    group_ranks("join_year", lambda u: (u["profile"]["join_date"] or "")[:4])
    group_ranks("institution", lambda u: u["profile"]["institution"])
    group_ranks("region", lambda u: u["profile"].get("region"))
    group_ranks("country", lambda u: u["profile"].get("country"))

    def tz_label(u):
        off = u["profile"].get("utc_offset")
        if off is None:
            return None
        sign = "+" if off >= 0 else "−"
        hours = abs(off)
        return f"UTC{sign}{int(hours)}" + (
            f":{round((hours % 1) * 60):02d}" if hours % 1 else ""
        )

    group_ranks("timezone", tz_label)

    # ---- comparisons -----------------------------------------------------
    K = CONSTANTS
    facility_wpc = (
        (sum(v["watts_per_thread"] for v in power.values()) / len(power))
        if power
        else K["watts_per_core"]
    )
    condor_days = (
        dt.date.fromisoformat(a.condor_through) - dt.date(a.year, 1, 1)
    ).days + 1
    tot_core = sum(metrics["core_hours"](u) for u in users.values())
    jobs_desc = sorted(
        (metrics["jobs"](u) for u in users.values() if metrics["jobs"](u) > 0),
        reverse=True,
    )
    higgs_per_s = K["higgs_xsec_pb_13p6TeV"] * 1e-36 * K["lhc_lumi_cm2s"]
    normal_dist = statistics.NormalDist()

    def works_like(by_hour):
        """Circular-mean hour of activity (Chicago) -> the place where that is ~13:30."""
        tot = sum(by_hour)
        if not tot:
            return None
        x = sum(
            v * math.cos(2 * math.pi * (h + 0.5) / 24) for h, v in enumerate(by_hour)
        )
        y = sum(
            v * math.sin(2 * math.pi * (h + 0.5) / 24) for h, v in enumerate(by_hour)
        )
        if math.hypot(x, y) / tot < 0.25:  # activity spread round the clock: no call
            return None
        mean = (math.atan2(y, x) * 24 / (2 * math.pi)) % 24
        off = round(13.5 - mean)  # hours ahead of Chicago
        off = (off + 12) % 24 - 12
        places = {
            -2: "the West Coast",
            -1: "the Mountain West",
            0: "Chicago",
            1: "the East Coast",
            6: "the UK",
            7: "CERN",
            8: "CERN, after dinner",
            -10: "Tokyo",
            -11: "Beijing",
            -9: "Sydney",
            11: "India",
            12: "India",
        }
        return {
            "center_hour_chicago": round(mean, 1),
            "hours_ahead_of_chicago": off,
            "place": places.get(off),
        }

    for u in users.values():
        c, sh, dk = u.get("condor"), u.get("ssh"), u.get("disk")
        fun = {}
        if c and c["core_hours"] > 0:
            ch, secs = c["core_hours"], c["core_hours"] * 3600
            mix = (c.get("hardware") or {}).get("cpu_mix")
            if mix and power:
                # measured watts per thread, weighted by where this user's jobs ran
                wpc = sum(
                    m["core_hours"] * power[m["id"]]["watts_per_thread"] for m in mix
                ) / sum(m["core_hours"] for m in mix)
            else:
                wpc = facility_wpc
            kwh = ch * wpc / 1000
            choc_g = kwh * K["kcal_per_kwh"] / K["milk_chocolate_kcal_per_g"]
            n_h = secs * higgs_per_s
            fb = secs * K["lhc_lumi_cm2s"] * 1e-39  # 1 fb^-1 = 1e39 cm^-2
            avg_job_s = c["wall_hours"] * 3600 / c["jobs"]
            fun.update(
                {
                    # time
                    "roundtrip_flights_to_cern": round(
                        ch / K["roundtrip_flight_to_cern_hours"]
                    ),
                    # averaged over the HTCondor window (Jan 1 .. --condor-through), not 365 days
                    "cores_running_nonstop": round(ch / (condor_days * 24), 2),
                    "single_core_years": round(ch / K["hours_per_year"], 1),
                    "single_core_start_year": round(a.year - ch / K["hours_per_year"]),
                    "physics_phds_back_to_back": round(
                        ch / (K["physics_phd_years"] * K["hours_per_year"]), 2
                    ),
                    # share / scale
                    "facility_share_percent": round(100 * ch / tot_core, 3)
                    if tot_core
                    else None,
                    "seconds_between_jobs": round(condor_days * 86400 / c["jobs"], 1),
                    "queue_wait_total_days": round(
                        (c["avg_queue_wait_minutes"] or 0) * c["jobs"] / 1440, 1
                    ),
                    # LHC
                    "higgs_bosons_if_lhc_ran_that_long": round(n_h),
                    "of_which_h_to_gamgam": round(n_h * K["br_h_gamgam"]),
                    "of_which_h_to_4l": round(n_h * K["br_h_4l"]),
                    "integrated_luminosity_fb": round(fb, 1),
                    "higgs_discovery_datasets": round(
                        fb / K["higgs_discovery_dataset_fb"], 2
                    ),
                    "run2_datasets": round(fb / K["run2_dataset_fb"], 2),
                    "hl_lhc_datasets": round(fb / K["hl_lhc_dataset_fb"], 3),
                    "jobs_per_early_atlas_paper": round(
                        c["jobs"] / K["atlas_first_papers"], 1
                    ),
                    "core_hours_per_atlas_author": round(
                        ch / K["atlas_scientific_authors"], 2
                    ),
                    "bunch_crossings_ms": round(
                        1000 * c["jobs"] / K["lhc_bunch_crossing_hz"], 3
                    ),
                    "avg_job_minutes": round(avg_job_s / 60, 1),
                    "avg_job_in_neutron_lifetimes": round(
                        avg_job_s / K["neutron_lifetime_s"], 2
                    ),
                    "proton_lhc_laps_per_avg_job": round(
                        avg_job_s * K["lhc_revolution_hz"]
                    ),
                    # energy (depends on watts_per_core)
                    "watts_per_core": round(wpc, 2),
                    "energy_kwh": round(kwh, 1),
                    "milk_chocolate_kg": round(choc_g / 1000, 2),
                    "swiss_chocolate_bars": round(choc_g / K["swiss_chocolate_bar_g"]),
                    "mass_equivalent_micrograms": round(
                        kwh * K["joules_per_kwh"] / K["c_m_per_s"] ** 2 * 1e9, 3
                    ),
                    "pp_collisions_of_energy": float(
                        f"{kwh * K['joules_per_kwh'] / (K['pp_collision_tev'] * K['joules_per_tev']):.3g}"
                    ),
                    "grad_student_years_on_chocolate": round(
                        kwh
                        * K["kcal_per_kwh"]
                        / K["grad_student_kcal_per_day"]
                        / 365.25,
                        2,
                    ),
                }
            )
            done = c["succeeded"] + c["failed"]
            if done >= MIN_JOBS_FOR_QUALITY:
                # success rate as a two-sided Gaussian significance; cap where one
                # more clean job could not move it (p < 1/done)
                p = max(c["failed"], 0.5) / done
                fun["success_significance_sigma"] = round(
                    normal_dist.inv_cdf(1 - p / 2), 2
                )
                fun["jobs_needed_clean_for_5_sigma"] = 1744278  # 1 / 5.733e-7
            if c["failed"]:
                # where the failed jobs alone would sit in the jobs ranking
                fun["failed_jobs_would_rank"] = {
                    "rank": 1 + sum(1 for j in jobs_desc if j > c["failed"]),
                    "of": len(jobs_desc),
                }
        if sh:
            fun["ssh_work_weeks"] = round(sh["hours"] / K["work_week_hours"], 1)
            fun["ssh_percent_of_year"] = round(
                100 * sh["hours"] / K["hours_per_year"], 1
            )
            fun["ssh_fraction_of_a_phd"] = round(
                sh["hours"] / (K["physics_phd_years"] * K["hours_per_year"]), 3
            )
        src = (sh or {}).get("by_hour") or (c or {}).get("by_hour")
        if src:
            w = works_like(src)
            if (
                w and w["place"]
            ):  # a toy: only shown when the offset maps to a named place
                fun["works_like"] = w
        if dk and dk.get("data_bytes") and dk.get("num_files"):
            fun["avg_file_mb"] = round(dk["data_bytes"] / dk["num_files"] / 1e6, 2)
            if dk.get("data_growth_bytes") is not None:
                fun["data_growth_gb_per_day"] = round(
                    dk["data_growth_bytes"] / 1e9 / 365, 2
                )
            if c and c["jobs"]:
                fun["files_per_job"] = round(dk["num_files"] / c["jobs"], 2)
        sx, mc, rn = u.get("servicex"), u.get("mcp"), u.get("reana")
        if sx and sx.get("events"):
            # events delivered, as seconds of LHC bunch crossings at 40 MHz
            fun["servicex_events_as_seconds_of_lhc"] = round(
                sx["events"] / K["lhc_bunch_crossing_hz"], 2
            )
            if sx.get("input_bytes") and sx.get("output_bytes"):
                fun["servicex_skim_factor"] = round(
                    sx["input_bytes"] / sx["output_bytes"], 1
                )
        if mc and mc.get("tool_calls") and (c or {}).get("jobs"):
            fun["condor_jobs_per_mcp_call"] = round(c["jobs"] / mc["tool_calls"], 1)
        if rn and rn.get("run_hours"):
            fun["reana_phds_back_to_back"] = round(
                rn["run_hours"] / (K["physics_phd_years"] * K["hours_per_year"]), 2
            )
        xm = {
            m: round(metrics[m](u) / medians[m], 1)
            for m in ("core_hours", "jobs", "ssh_hours", "jupyter_hours", "data_bytes")
            if medians.get(m) and metrics[m](u) > 0
        }
        if xm:
            fun["times_the_median_user"] = xm
        if fun:
            u["fun"] = fun
        u["badges"] = badges(u)

    # ---- facility roll-up -------------------------------------------------
    active = [u for u in users.values() if u["has_activity"]]
    inst = Counter(
        u["profile"]["institution"] for u in active if u["profile"]["institution"]
    )
    day_tot = defaultdict(int)
    for k, ds in owner_days.items():
        for b in ds:
            day_tot[b["key_as_string"]] += b["doc_count"]
    busiest = max(day_tot.items(), key=lambda kv: kv[1]) if day_tot else None
    by_month = [
        sum(
            (u.get("condor") or {}).get("by_month", [0] * 12)[m] for u in users.values()
        )
        for m in range(12)
    ]
    facility = {
        "registered_users": len(users),
        "active_users": len(active),
        "users_with_condor_jobs": sum(1 for u in users.values() if "condor" in u),
        "users_with_ssh": sum(1 for u in users.values() if "ssh" in u),
        "users_with_jupyter": sum(1 for u in users.values() if "jupyter" in u),
        "new_users_this_year": sum(
            1 for u in users.values() if u["profile"]["joined_this_year"]
        ),
        "active_institutions": len(inst),
        "condor_jobs": sum(metrics["jobs"](u) for u in users.values()),
        "condor_core_hours": round(
            sum(metrics["core_hours"](u) for u in users.values())
        ),
        "condor_gpu_hours": round(
            sum((u.get("condor") or {}).get("gpu_hours", 0) for u in users.values())
        ),
        "condor_jobs_by_month": by_month,
        "busiest_condor_day": {"date": busiest[0], "jobs": busiest[1]}
        if busiest
        else None,
        "ssh_hours": round(sum(metrics["ssh_hours"](u) for u in users.values())),
        "jupyter_launches": sum(metrics["jupyter_launches"](u) for u in users.values()),
        "jupyter_gpu_hours_reserved": round(
            sum(
                v.get("gpu_hours_reserved", 0)
                for u in users.values()
                for v in (u.get("jupyter") or {}).values()
            )
        ),
        "users_with_servicex": sum(1 for u in users.values() if "servicex" in u),
        "servicex_requests": sum(
            metrics["servicex_requests"](u) for u in users.values()
        ),
        "servicex_events": sum(metrics["servicex_events"](u) for u in users.values()),
        "users_with_reana": sum(1 for u in users.values() if "reana" in u),
        "reana_workflows": sum(metrics["reana_workflows"](u) for u in users.values()),
        "users_with_mcp": sum(1 for u in users.values() if "mcp" in u),
        "mcp_tool_calls": sum(metrics["mcp_tool_calls"](u) for u in users.values()),
        "users_with_dask": sum(1 for u in users.values() if "dask" in u),
        "jupyter_hours": round(
            sum(metrics["jupyter_hours"](u) for u in users.values())
        ),
        "data_bytes": sum(metrics["data_bytes"](u) for u in users.values()),
    }

    known = set(users)
    meta = {
        "year": a.year,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "timezone": "America/Chicago",
        "constants": CONSTANTS,
        "power": {
            "per_class": power,
            "fallback_watts_per_core": round(facility_wpc, 2),
            "source": "IPMI pwrconsumption, mean over the HTCondor window"
            if power
            else "assumed",
        },
        "medians_among_active": medians,
        "rank_rules": {
            "exact_rank_cutoff": EXACT_RANK_CUTOFF,
            "min_group": MIN_GROUP,
            "min_jobs_for_quality": MIN_JOBS_FOR_QUALITY,
        },
        "coverage": {
            "condor": {
                "source": "ES af_condor* (condor_adstash schedd history)",
                "through": a.condor_through,
                "window_days": condor_days,
                "first_record": iso(
                    min(
                        b["j"]["first"]["value"]
                        for b in owners.values()
                        if b["j"]["first"]["value"]
                    )
                ),
                "last_record": iso(
                    max(
                        b["j"]["last"]["value"]
                        for b in owners.values()
                        if b["j"]["last"]["value"]
                    )
                ),
            },
            "ssh_jupyter": {
                "source": "ES af_monitoring_2025_2 (5-minute snapshots, cluster=UC-AF)",
                "snapshots": {
                    k["key"]: k["doc_count"]
                    for k in presence["aggregations"]["kind"]["buckets"]
                },
            },
            "login_procs": {
                "source": "Graphite stats.af.<login>.users.*",
                "nodes": sorted(procs),
            },
            "disk": {"source": "Graphite af.diskusage.*", "kinds": sorted(disk)},
            "k8s": {
                n: {
                    "users": len(kx[n]),
                    "unmapped": len(d.get("unmapped") or []),
                    "extracted_at": (d.get("_source") or {}).get("extracted_at"),
                    "notes": (d.get("_source") or {}).get("notes"),
                }
                for n, d in k8s.items()
                if d
            },
        },
        # identities seen in the data that are not in users.json (service
        # accounts, departed users, differently-keyed names) - not published
        "unmatched": {
            "condor_owners": sorted(set(owners) - known),
            "ssh_users": sorted(set(kinds.get("ssh", {})) - known),
            "jupyterlab_users": sorted(set(kinds.get("jupyter-ml", {})) - known),
            "binderhub_users": sorted(set(kinds.get("jupyter-BinderHub", {})) - known),
            "coffea_casa_users_merged": sum(
                1 for u in users.values() if "coffea_casa" in (u.get("jupyter") or {})
            ),
        },
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"_meta": meta, "facility": facility, "users": users}, indent=1)
    )
    print(f"wrote {out_path} ({out_path.stat().st_size / 1e6:.1f} MB)")
    print(json.dumps(facility, indent=1))
    print(
        {
            k: (len(v) if isinstance(v, list) else v)
            for k, v in meta["unmatched"].items()
        }
    )


if __name__ == "__main__":
    main()
