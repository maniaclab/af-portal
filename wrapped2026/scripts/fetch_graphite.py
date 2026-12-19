#!/usr/bin/env python3
"""Fetch per-user AF metrics from Graphite for AF Wrapped.

Runs anywhere that can reach graphite.mwt2.org (no auth). Stdlib only.
Writes raw/graphite_disk_<kind>.json and raw/graphite_login_procs_<node>.json.

Usage: fetch_graphite.py [--year 2026] [--out ../raw]
"""

import argparse
import concurrent.futures
import json
import pathlib
import time
import urllib.parse
import urllib.request

GRAPHITE = "http://graphite.mwt2.org"
LOGIN_NODES = [f"login{i:02d}_af_uchicago_edu" for i in range(1, 7)]


def render(target, start, until):
    q = urllib.parse.urlencode(
        {"target": target, "from": start, "until": until, "format": "json"}
    )
    for attempt in range(3):  # graphite-web 500s intermittently on wide globs
        try:
            with urllib.request.urlopen(f"{GRAPHITE}/render?{q}", timeout=170) as r:
                return json.load(r)
        except (OSError, ValueError) as e:  # HTTP errors, timeouts, bad JSON
            err = e
            time.sleep(2)
    raise err


DISK_KINDS = [
    "home",
    "data",
    "work",
    "cold",
    "numfiles",
    "lastmodified",
    "maxquotabyte",
]
PROC_TARGETS = {
    # Native step in this window is 30 min; a non-null point means the user
    # had processes on that node during that half hour.
    "active_halfhours": "summarize(isNonNull(stats.af.{n}.users.*.procs),'1d','sum')",
    "cpu_sum": "summarize(stats.af.{n}.users.*.cpu,'1d','sum')",
    "rss_max": "summarize(stats.af.{n}.users.*.rss_bytes,'1d','max')",
    "agent_halfhours": "summarize(isNonNull(stats.af.{n}.users.*.agent_procs),'1d','sum')",
    "git_halfhours": "summarize(isNonNull(stats.af.{n}.users.*.git_procs),'1d','sum')",
}


def fetch_disk(kind, start, until, out):
    """af.diskusage.<kind>.<user>: value at start of year and latest value.

    Only two 7-day windows are read; a year of 30-min points for ~1000
    series is too slow for graphite-web to serve in one request.
    """
    year = int(start[-8:-4])
    now = time.time()
    end = min(now, time.mktime((year + 1, 1, 1, 0, 0, 0, 0, 0, 0)))
    windows = {
        "first": (start, f"00:00_{year}0108"),
        "last": (str(int(end - 7 * 86400)), str(int(end))),
    }
    res = {}
    for label, (w0, w1) in windows.items():
        for s in render(f"af.diskusage.{kind}.*", w0, w1):
            user = s["target"].split(".")[-1]
            pts = [[t, v] for v, t in s["datapoints"] if v is not None]
            if pts:
                res.setdefault(user, {})[label] = (
                    pts[0] if label == "first" else pts[-1]
                )
    (out / f"graphite_disk_{kind}.json").write_text(json.dumps(res))
    print("disk", kind, len(res), flush=True)


def fetch_procs(node, start, until, out):
    """stats.af.<node>.users.<user>.<metric>, daily roll-ups."""
    res = {}
    for key, tmpl in PROC_TARGETS.items():
        try:
            series = render(tmpl.format(n=node), start, until)
        except (OSError, ValueError) as e:  # node may not have the metric
            print("skip", node, key, e, flush=True)
            continue
        for s in series:
            user = s["target"].split(".users.")[1].split(".")[0]
            pts = [[t, v] for v, t in s["datapoints"] if v]
            if pts:
                res.setdefault(user, {})[key] = pts
    (out / f"graphite_login_procs_{node.split('_')[0]}.json").write_text(
        json.dumps(res)
    )
    print("procs", node, len(res), flush=True)


def fetch_power(_arg, start, until, out):
    """ipmi.af.<node>.pwrconsumption: mean wall watts per node over the window."""
    res = {}
    for pat in ("c0*", "c1*", "g0*"):
        try:
            series = render(
                f"summarize(ipmi.af.{pat}.pwrconsumption,'7d','avg')", start, until
            )
        except (OSError, ValueError) as e:
            print("skip power", pat, e, flush=True)
            continue
        for s in series:
            node = s["target"].split("ipmi.af.")[1].split(".")[0]
            v = [x for x, _ in s["datapoints"] if x]
            if v:
                res[node] = {"avg_watts": round(sum(v) / len(v), 1), "weeks": len(v)}
    (out / "graphite_ipmi_power.json").write_text(json.dumps(res))
    print("power", len(res), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--out", default=str(pathlib.Path(__file__).parent.parent / "raw"))
    ap.add_argument(
        "--part",
        default="all",
        help="all | disk | procs | power | one disk kind | one login node (e.g. login01)",
    )
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    start, until = f"00:00_{a.year}0101", f"00:00_{a.year + 1}0101"

    jobs = []
    for kind in DISK_KINDS:
        if a.part in ("all", "disk", kind):
            jobs.append((fetch_disk, kind))
    for node in LOGIN_NODES:
        if a.part in ("all", "procs", node.split("_")[0]):
            jobs.append((fetch_procs, node))
    if a.part in ("all", "power"):
        jobs.append((fetch_power, None))
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        for f in [ex.submit(fn, arg, start, until, out) for fn, arg in jobs]:
            f.result()


if __name__ == "__main__":
    main()
