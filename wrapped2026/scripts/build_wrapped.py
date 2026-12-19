#!/usr/bin/env python3
"""Build the AF Wrapped per-user JSON from raw source dumps.

Inputs (all under wrapped2026/raw/, see DESIGN.md for how each is produced):
  es_af_condor_by_owner.json        ES af_condor*           per-Owner job aggregates
  es_af_condor_days.json            ES af_condor*           per-Owner jobs per day
  es_af_monitoring_presence.json    ES af_monitoring_2025_2 ssh/jupyter presence per user
  es_af_monitoring_ssh_days.json    ES af_monitoring_2025_2 ssh presence per user per day
  es_af_monitoring_jupyter_days.json ES af_monitoring_2025_2 jupyter presence per user per day
  graphite_disk_<kind>.json         Graphite af.diskusage.<kind>.<user>
  graphite_login_procs_<node>.json  Graphite stats.af.<node>.users.<user>.*
  ../users.json                     CI-Connect export (name, institution, join/last-use)

Output: wrapped2026/data/wrapped<year>.json
  {"_meta": {...}, "facility": {...}, "users": {"<unix_name>": {...}}}

Stdlib only (Python >= 3.9).
"""
import argparse
import datetime as dt
import glob
import json
import pathlib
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
}


def load(raw, name):
    p = raw / name
    return json.load(open(p)) if p.exists() else None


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
        return dt.datetime.strptime(s.replace(" UTC", ""), "%Y-%b-%d %H:%M:%S.%f").replace(
            tzinfo=dt.timezone.utc
        )
    except Exception:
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
        months[dt.datetime.fromtimestamp(m["key"] / 1000, TZ).month - 1] += m["doc_count"]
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
        "favorite_worker_node": {"name": node["key"].split(".")[0], "jobs": node["doc_count"]} if node else None,
        "submit_hosts": {s["key"].split(".")[0]: s["doc_count"] for s in j["schedd"]["buckets"]},
        "biggest_single_submit": int(j["biggest_submit"]["value"] or 0),
        "dask_worker_jobs": j["dask"]["doc_count"],
        "avg_queue_wait_minutes": round(j["wait_s"]["value"] / 60, 1) if j["wait_s"]["value"] is not None else None,
        "top_failure_exit_codes": [
            {"code": c["key"], "jobs": c["doc_count"]} for c in j["failcodes"]["codes"]["buckets"]
        ],
    }
    out.update(day_stats(days))
    return out


def presence_block(p, slots=None, days=None):
    """af_monitoring snapshot presence (one doc per 5 min the user was seen)."""
    snaps = p["doc_count"]
    by_hour = hist(p["hour"]["buckets"], 24, scale=SNAP_MIN / 60)
    by_dow = hist(p["dow"]["buckets"], 7, offset=1, scale=SNAP_MIN / 60)
    nodes = {n["key"].split(".")[0]: round(n["doc_count"] * SNAP_MIN / 60, 1) for n in p["node"]["buckets"]}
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
    per_node, days, cpu, rss, agent, git, start = {}, set(), 0.0, 0.0, 0.0, 0.0, None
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
        "agent_hours": round(agent * HALF_HOUR, 1),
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
    c, s, j, lp, d = (u.get(k) or {} for k in ("condor", "ssh", "jupyter", "login_procs", "disk"))
    r = u.get("ranks", {})
    b = []

    def top(metric, pct):
        return r.get(metric, {}).get("top_percent", 100) <= pct

    if c.get("core_hours", 0) > 0 and top("core_hours", 5):
        b.append(("batch-titan", "Batch Titan", "Top 5% of the facility by core-hours"))
    if c.get("gpu_hours", 0) >= 24:
        b.append(("gpu-whisperer", "GPU Whisperer", "A day or more of GPU time through HTCondor"))
    if c.get("dask_worker_jobs", 0) >= 100:
        b.append(("dask-wrangler", "Dask Wrangler", "Scaled out with Dask workers on the batch system"))
    if lp.get("agent_hours", 0) >= 10:
        b.append(("agent-operator", "Agent Operator", "Ran AI coding agents on the login nodes"))
    jh = sum(v.get("hours", 0) for v in j.values()) if j else 0
    if jh >= 50 and jh > s.get("hours", 0):
        b.append(("notebook-native", "Notebook Native", "More time in Jupyter than in a terminal"))
    if c.get("longest_job_hours", 0) >= 48:
        b.append(("marathoner", "Marathoner", "A single job ran for two days or more"))
    if c.get("jobs", 0) >= 1000 and (c.get("failure_rate") or 0) >= 0.5:
        b.append(("chaos-agent", "Chaos Agent", "More than half of completed jobs exited non-zero"))
    if c.get("jobs", 0) >= 1000 and (c.get("failure_rate") is not None) and c["failure_rate"] <= 0.01:
        b.append(("clean-sheet", "Clean Sheet", "99%+ of completed jobs exited cleanly"))
    ph = c.get("peak_hour") if c.get("jobs", 0) >= 100 else s.get("peak_hour")
    if ph is not None and (ph >= 22 or ph <= 4):
        b.append(("night-owl", "Night Owl", "Peak activity between 10pm and 5am Chicago time"))
    wf = c.get("weekend_fraction") if c.get("jobs", 0) >= 100 else s.get("weekend_fraction")
    if wf is not None and wf >= 0.35:
        b.append(("weekend-warrior", "Weekend Warrior", "Over a third of activity on weekends"))
    if max(c.get("longest_streak_days", 0), s.get("longest_streak_days", 0)) >= 30:
        b.append(("streaker", "On a Streak", "Active 30+ days in a row"))
    if d.get("data_bytes", 0) and top("data_bytes", 5):
        b.append(("data-hoarder", "Data Hoarder", "Top 5% by /data usage"))
    if s.get("hours", 0) >= 24 * 100:
        b.append(("always-on", "Always On", "Logged in for the equivalent of 100+ days"))
    if u["profile"].get("joined_this_year"):
        b.append(("class-of", "Class of the Year", "Joined the facility this year"))
    if not b and u["has_activity"]:
        b.append(("explorer", "Explorer", "Kicked the tires this year"))
    return [{"id": i, "title": t, "why": w} for i, t, w in b]


# --------------------------------------------------------------------------
def main():
    here = pathlib.Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--raw", default=str(here / "raw"))
    ap.add_argument("--users", default=str(here.parent / "users.json"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    raw = pathlib.Path(a.raw)
    out_path = pathlib.Path(a.out or here / "data" / f"wrapped{a.year}.json")

    directory = json.load(open(a.users))
    cond = load(raw, "es_af_condor_by_owner.json")
    cond_days = load(raw, "es_af_condor_days.json")
    pres = load(raw, "es_af_monitoring_presence.json")
    ssh_days = load(raw, "es_af_monitoring_ssh_days.json")
    jup_days = load(raw, "es_af_monitoring_jupyter_days.json")

    owners = {b["key"]: b for b in cond["aggregations"]["owners"]["buckets"]}
    owner_days = {b["key"]: b["days"]["buckets"] for b in cond_days["aggregations"]["owners"]["buckets"]}
    kinds = {k["key"]: {u["key"]: u for u in k["users"]["buckets"]} for k in pres["aggregations"]["kind"]["buckets"]}
    ssh_d = {u["key"]: u for u in ssh_days["aggregations"]["users"]["buckets"]}
    jup_d = {
        k["key"]: {u["key"]: u["days"]["buckets"] for u in k["users"]["buckets"]}
        for k in jup_days["aggregations"]["kind"]["buckets"]
    }
    disk = {
        pathlib.Path(p).stem.replace("graphite_disk_", ""): json.load(open(p))
        for p in glob.glob(str(raw / "graphite_disk_*.json"))
    }
    procs = {
        pathlib.Path(p).stem.replace("graphite_login_procs_", ""): json.load(open(p))
        for p in glob.glob(str(raw / "graphite_login_procs_*.json"))
    }
    JUP = {"jupyter-ml": "jupyterlab", "jupyter-BinderHub": "binderhub"}

    users = {}
    for unix, prof in directory.items():
        joined = parse_ci_date(prof.get("join_date", ""))
        u = {
            "profile": {
                "unix_name": unix,
                "name": prof.get("name"),
                "institution": prof.get("institution"),
                "join_date": joined.date().isoformat() if joined else None,
                "joined_this_year": bool(joined and joined.year == a.year),
                "member_days": (dt.datetime(a.year, 12, 31, tzinfo=dt.timezone.utc) - joined).days if joined else None,
            }
        }
        if unix in owners:
            c = condor_block(owners[unix], owner_days.get(unix, []))
            if c:
                u["condor"] = c
        if unix in kinds.get("ssh", {}):
            sd = ssh_d.get(unix, {})
            u["ssh"] = presence_block(
                kinds["ssh"][unix], slots=sd.get("slots", {}).get("value"), days=sd.get("days", {}).get("buckets")
            )
        jup = {}
        for kind, label in JUP.items():
            if unix in kinds.get(kind, {}):
                jup[label] = presence_block(kinds[kind][unix], days=jup_d.get(kind, {}).get(unix))
        if jup:
            u["jupyter"] = jup
        lp = login_procs_block(unix, procs)
        if lp:
            u["login_procs"] = lp
        dk = disk_block(unix, disk)
        if dk:
            u["disk"] = dk
        u["has_activity"] = any(k in u for k in ("condor", "ssh", "jupyter", "login_procs"))
        users[unix] = u

    # ---- ranks among users with a non-zero value --------------------------
    metrics = {
        "core_hours": lambda u: (u.get("condor") or {}).get("core_hours", 0),
        "jobs": lambda u: (u.get("condor") or {}).get("jobs", 0),
        "ssh_hours": lambda u: (u.get("ssh") or {}).get("hours", 0),
        "jupyter_hours": lambda u: sum(v["hours"] for v in (u.get("jupyter") or {}).values()),
        "data_bytes": lambda u: (u.get("disk") or {}).get("data_bytes") or 0,
    }
    for m, f in metrics.items():
        vals = sorted((f(u), k) for k, u in users.items() if f(u) > 0)
        n = len(vals)
        for i, (v, k) in enumerate(reversed(vals)):
            users[k].setdefault("ranks", {})[m] = {
                "rank": i + 1,
                "of": n,
                "top_percent": max(1, round(100 * (i + 1) / n)),
            }

    # ---- fun equivalences + badges ---------------------------------------
    for u in users.values():
        c = u.get("condor")
        if c and c["core_hours"] > 0:
            u["fun"] = {
                "roundtrip_flights_to_cern": round(c["core_hours"] / CONSTANTS["roundtrip_flight_to_cern_hours"]),
                "single_core_years": round(c["core_hours"] / CONSTANTS["hours_per_year"], 1),
                "single_core_start_year": round(a.year - c["core_hours"] / CONSTANTS["hours_per_year"]),
            }
        u["badges"] = badges(u)

    # ---- facility roll-up -------------------------------------------------
    active = [u for u in users.values() if u["has_activity"]]
    inst = Counter(u["profile"]["institution"] for u in active if u["profile"]["institution"])
    day_tot = defaultdict(int)
    for k, ds in owner_days.items():
        for b in ds:
            day_tot[b["key_as_string"]] += b["doc_count"]
    busiest = max(day_tot.items(), key=lambda kv: kv[1]) if day_tot else None
    by_month = [sum((u.get("condor") or {}).get("by_month", [0] * 12)[m] for u in users.values()) for m in range(12)]
    facility = {
        "registered_users": len(users),
        "active_users": len(active),
        "users_with_condor_jobs": sum(1 for u in users.values() if "condor" in u),
        "users_with_ssh": sum(1 for u in users.values() if "ssh" in u),
        "users_with_jupyter": sum(1 for u in users.values() if "jupyter" in u),
        "new_users_this_year": sum(1 for u in users.values() if u["profile"]["joined_this_year"]),
        "active_institutions": len(inst),
        "condor_jobs": sum(metrics["jobs"](u) for u in users.values()),
        "condor_core_hours": round(sum(metrics["core_hours"](u) for u in users.values())),
        "condor_gpu_hours": round(sum((u.get("condor") or {}).get("gpu_hours", 0) for u in users.values())),
        "condor_jobs_by_month": by_month,
        "busiest_condor_day": {"date": busiest[0], "jobs": busiest[1]} if busiest else None,
        "ssh_hours": round(sum(metrics["ssh_hours"](u) for u in users.values())),
        "jupyter_hours": round(sum(metrics["jupyter_hours"](u) for u in users.values())),
        "data_bytes": sum(metrics["data_bytes"](u) for u in users.values()),
    }

    known = set(users)
    meta = {
        "year": a.year,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "timezone": "America/Chicago",
        "constants": CONSTANTS,
        "coverage": {
            "condor": {
                "source": "ES af_condor* (condor_adstash schedd history)",
                "first_record": iso(min(b["j"]["first"]["value"] for b in owners.values() if b["j"]["first"]["value"])),
                "last_record": iso(max(b["j"]["last"]["value"] for b in owners.values() if b["j"]["last"]["value"])),
            },
            "ssh_jupyter": {
                "source": "ES af_monitoring_2025_2 (5-minute snapshots, cluster=UC-AF)",
                "snapshots": {k["key"]: k["doc_count"] for k in pres["aggregations"]["kind"]["buckets"]},
            },
            "login_procs": {"source": "Graphite stats.af.<login>.users.*", "nodes": sorted(procs)},
            "disk": {"source": "Graphite af.diskusage.*", "kinds": sorted(disk)},
        },
        # identities seen in the data that are not in users.json (service
        # accounts, departed users, differently-keyed names) - not published
        "unmatched": {
            "condor_owners": sorted(set(owners) - known),
            "ssh_users": sorted(set(kinds.get("ssh", {})) - known),
            "jupyterlab_users": sorted(set(kinds.get("jupyter-ml", {})) - known),
            "binderhub_users": sorted(set(kinds.get("jupyter-BinderHub", {})) - known),
            "coffea_casa_users_unmapped": len(kinds.get("jupyter-coffea", {})),
        },
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"_meta": meta, "facility": facility, "users": users}, indent=1))
    print(f"wrote {out_path} ({out_path.stat().st_size / 1e6:.1f} MB)")
    print(json.dumps(facility, indent=1))
    print({k: (len(v) if isinstance(v, list) else v) for k, v in meta["unmatched"].items()})


if __name__ == "__main__":
    main()
