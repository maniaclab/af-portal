# AF Wrapped 2026 — design plan

"Your AF Year at a Glance": a logged-in user opens `af.uchicago.edu/wrapped2026`
and sees a short story of their own year on the UChicago Analysis Facility.

The approach is the one proposed in Slack: precompute one JSON keyed by
`unix_name`, document where every number comes from, and have the portal do
nothing but look up the logged-in user and render.

**Status (2026-12-18):** the pipeline exists and has been run once.
`data/wrapped2026.json` (2.1 MB) holds all 886 users from `users.json`;
538 have activity. The page itself is not built yet.

```
wrapped2026/
  DESIGN.md                  this file
  CLAUDE_CODE_PROMPT.md      prompt for the kubectl-only sources (phase 2)
  scripts/fetch_es.py        the 5 Elasticsearch aggregations
  scripts/fetch_graphite.py  disk + login-node process metrics
  scripts/build_wrapped.py   raw/ + users.json -> data/wrapped2026.json
  raw/                       source dumps (gitignored, per-user data)
  data/wrapped2026.json      the output (gitignored, per-user data)
```

## 1. Facility headline numbers (first run)

| | |
|---|---|
| Registered / active users | 886 / 538 |
| Users with HTCondor jobs / SSH / Jupyter | 331 / 489 / 179 |
| New users in 2026 | 222 |
| Institutions with an active user | 160 |
| HTCondor payload jobs | 13.4 M (9.87 M exit 0, 1.24 M non-zero, 2.32 M removed) |
| HTCondor core-hours / GPU-hours | 17.5 M / 8.9 k |
| Busiest batch day | 2026-07-31, 186,080 jobs |
| SSH logged-in hours / Jupyter hours | 177 k / 96 k |
| `/data` in use | 1.08 PB |

Median batch user: 3,440 jobs, 2,800 core-hours, 11% of completed jobs exiting
non-zero. The largest submitter ran 1.15 M jobs.

## 2. Data sources

### Used

| Block in JSON | Source | Coverage | Notes |
|---|---|---|---|
| `condor` | ES `af_condor*` (condor_adstash schedd history, one doc per job leaving the queue) | 2026-01-01 → **2026-12-07** | 13.6 M records, 338 owners. Filter on `RecordTime` (epoch-second date; the range needs `"format": "epoch_second"`). |
| `ssh` | ES `af_monitoring_2025_2`, `kind=ssh`, `cluster=UC-AF` | full year, 5-min snapshots | One doc per login node per snapshot with the list of logged-in users. 504 users. |
| `jupyter.jupyterlab` | same index, `kind=jupyter-ml` | full year | 188 users, keyed by unix name. |
| `jupyter.binderhub` | same index, `kind=jupyter-BinderHub` | full year | 56 users, keyed by unix name. |
| `login_procs` | Graphite `stats.af.login0N_af_uchicago_edu.users.<user>.{procs,cpu,rss_bytes,agent_procs,git_procs}` | **2026-09-26 →** now, 30-min step | login01–04 have data; login05/06 have none. |
| `disk` | Graphite `af.diskusage.{data,numfiles,maxquotabyte,lastmodified,cold,work}.<user>` | 2025-11-14 → now | Value in first week of year and latest value. ~1,000 users. |
| `profile` | `users.json` (CI-Connect export) | — | name, institution, join date. |

### Definitions worth knowing

- **Payload jobs** exclude `Universe` in (Scheduler, Local), i.e. DAGMan
  processes. Those are counted separately as `dagman_runs`.
- **succeeded** = `Status=Completed` and `ExitCode=0`; **failed** = Completed
  with non-zero exit; **removed** = `Status=Removed` (`removed_by_user` is the
  subset whose `RemoveReason` starts with "via condor_rm").
  `failure_rate = failed / (succeeded + failed)`.
- **core_hours** = Σ `RemoteWallClockTime × CpusProvisioned`;
  **cpu_hours** = Σ (`RemoteUserCpu + RemoteSysCpu`);
  `cpu_efficiency` is their ratio (can exceed 1 for multithreaded jobs on a
  1-core request).
- **ssh.hours** = distinct 5-min slots the user appeared in × 5 min;
  `session_hours` counts a user on two login nodes twice.
- **login_procs.node_hours_with_processes** counts half-hours where the user
  had any process on a node, so an idle tmux counts. `cpu_core_hours` assumes
  the `cpu` metric is summed `ps %cpu` (percent of one core).
- All hour-of-day and day bucketing is **America/Chicago**. The page can rotate
  the 24-bin histograms by the browser's offset from Chicago.

### Looked at and not used

| Source | Why not |
|---|---|
| ES `af_monitoring_2025_2` `kind=condorjob` | Snapshot of queue state, not a job ledger: 1.22 M "finished" docs for November against 2.12 M in `af_condor`. |
| Graphite `af.condor.byowner.*` | Sparse (25 points for a typical user); ES is the better ledger. |
| ES `jupyter-coffea` (same index) | 65 users keyed by encoded e-mail (`name-40cern-2ech`); `users.json` has no e-mail to join on. |
| ES `*_dcache_billing`, `*_dcache_access` | Being reloaded today (#mwt2-operations); per-user handle is the certificate name, all AF users map to one uid. Rob's AF-reads analysis (116 AF hosts, 377 k requests, 298 TB of file size, Nov 1 – Dec 18) is marked unverified. Revisit in the new year. |
| ES `servicex-*`, `servicey-*` | Component logs keyed by request id, no user field. Needs the ServiceX DB. |
| ES `xc-gstream-*` (XCache) | Per-file access records, no user. Usable for a facility-wide stat only. |
| ES `logs-system.auth-*` | Only es-head04 and uct2-misp, not the AF login nodes. |
| ES `rucio-nongrid-traces-*` | Last index is 2026-10-06, and Rucio accounts are not AF unix names. |
| Graphite `gpu.*`, `nfs.*.by-user` | GPU metrics are per device, NFS is keyed by numeric uid. |

### Known gaps to close before publishing

1. **`af_condor` stops on 2026-12-07.** Rob's note today says the same. Fix the
   adstash feed and backfill from schedd history, then rerun; otherwise
   December is undercounted for everyone.
2. **`agent_procs` semantics.** 133 users have ≥10 h of it and get an "Agent
   Operator" badge. That is only right if the collector matches AI coding
   agents and not ssh-agent/gpg-agent. Confirm against the collector.
3. **`max_memory_gb`** tops out at 715 GB (p95 119 GB). `MemoryUsage` may
   include page cache; sanity-check before showing it.
4. **Identity mismatches.** 7 condor owners and 15 ssh names are not in
   `users.json` (service accounts such as `atlas-coffea`, `root`, `vulnscan`,
   `_arosberg`; a few real-looking names such as `ctosciri`, `mdrnevich`,
   `qiaocwu`). Listed in `_meta.unmatched`; they get no page.
5. **Home directories.** `af.diskusage.home.*` has no 2026 points, so disk is
   `/data` only.
6. **Login-node process metrics** only exist from late September.

## 3. Pipeline

```
fetch_es.py ───────┐
fetch_graphite.py ─┼─> raw/*.json ──> build_wrapped.py ──> data/wrapped2026.json
users.json ────────┘
```

- `fetch_es.py` holds the five query bodies (all `size: 0` aggregations with a
  `terms` on the user field, so nothing per-job leaves ES). The 2026 dumps in
  `raw/` came from these bodies sent through the UC_ES connector;
  `fetch_es.py --print` shows them, and with `ES_URL`/`ES_API_KEY` it posts
  them directly (that path is untested).
- `fetch_graphite.py --part disk|procs|login01…` needs only HTTP access to
  `graphite.mwt2.org`. Wide globs are slow (about 3 min per part) and
  graphite-web returns intermittent 500s, hence the retries and parts.
- `build_wrapped.py` is stdlib-only and takes about a second. Badge rules and
  the fun-equivalence constants live at the top of it.

Final run: after the adstash backfill, in the first days of January, so the
year is complete. Rerunning is idempotent.

## 4. JSON shape

```jsonc
{
  "_meta":    { "year", "generated_at", "timezone", "constants", "coverage", "unmatched" },
  "facility": { "active_users", "condor_jobs", "condor_core_hours", "condor_jobs_by_month", ... },
  "users": {
    "<unix_name>": {
      "profile":     { "unix_name", "name", "institution", "join_date", "joined_this_year", "member_days" },
      "has_activity": true,
      "condor":      { "jobs", "succeeded", "failed", "removed", "removed_by_user", "failure_rate",
                       "dagman_runs", "core_hours", "wall_hours", "cpu_hours", "cpu_efficiency",
                       "gpu_jobs", "gpu_hours", "max_memory_gb", "longest_job_hours",
                       "max_cpus_single_job", "first_job", "last_job",
                       "by_month[12]", "by_hour[24]", "by_dow[7]", "peak_hour", "peak_dow",
                       "weekend_fraction", "active_days", "longest_streak_days",
                       "busiest_day{date,count}", "distinct_worker_nodes",
                       "favorite_worker_node{name,jobs}", "submit_hosts", "biggest_single_submit",
                       "dask_worker_jobs", "avg_queue_wait_minutes", "top_failure_exit_codes[]" },
      "ssh":         { "hours", "session_hours", "first_seen", "last_seen", "by_hour[24]", "by_dow[7]",
                       "peak_hour", "peak_dow", "weekend_fraction", "hours_by_login_node",
                       "favorite_login_node", "active_days", "longest_streak_days", "busiest_day{date,hours}" },
      "jupyter":     { "jupyterlab": { ...same presence fields... }, "binderhub": { ... } },
      "login_procs": { "node_hours_with_processes", "days_with_processes", "hours_by_login_node",
                       "cpu_core_hours", "peak_rss_gb", "agent_hours", "git_hours" },
      "disk":        { "data_bytes", "data_bytes_start_of_year", "data_growth_bytes", "num_files",
                       "num_files_growth", "quota_bytes", "quota_used_fraction", "last_modified" },
      "ranks":       { "core_hours|jobs|ssh_hours|jupyter_hours|data_bytes": { "rank", "of", "top_percent" } },
      "fun":         { "roundtrip_flights_to_cern", "single_core_years", "single_core_start_year" },
      "badges":      [ { "id", "title", "why" } ]     // first one is the headline archetype
    }
  }
}
```

Blocks are absent when a user has no data for them. `fun.roundtrip_flights_to_cern`
is core-hours divided by a 22-hour Chicago↔Geneva round trip (time, not carbon;
the constant is in `build_wrapped.py`).

Badges (rule-based, counts from the first run): Class of the Year 222, Agent
Operator 133, Explorer 110, Marathoner 103, Notebook Native 86, Night Owl 76,
Clean Sheet 43, Weekend Warrior 39, Data Hoarder 27, GPU Whisperer 25, Dask
Wrangler 25, On a Streak 20, Batch Titan 17, Always On 10, Chaos Agent 10.

## 5. The page

### Serving

```python
# portal/wrapped.py
_cache = {"mtime": 0, "data": None}

def load(path):
    m = os.path.getmtime(path)
    if m != _cache["mtime"]:
        with open(path) as f:
            _cache.update(mtime=m, data=json.load(f))
    return _cache["data"]

# portal/views.py
@app.route("/wrapped2026")
@decorators.members_only
def wrapped2026():
    data = wrapped.load(app.config["WRAPPED_2026_JSON"])
    me = data["users"].get(session["unix_name"])
    if me is None:
        return render_template("wrapped_empty.html", facility=data["facility"])
    return render_template("wrapped2026.html", me=me, facility=data["facility"], meta=data["_meta"])
```

- The user is taken from `session["unix_name"]` only. No username in the URL,
  so there is nothing to enumerate.
- The whole file never reaches the browser; the template gets one user's block
  plus `facility`.
- Ship the JSON as a Kubernetes Secret or a file on the portal's volume, with
  the path in `portal.conf` (`WRAPPED_2026_JSON`). It is per-user usage data
  and should stay out of git and out of the image.
- An `/admin/wrapped2026/<unix_name>` preview behind `@decorators.admins_only`
  is worth having for checking copy against real data.
- Add a nav entry next to "HTCondor usage" and a banner on the home page in
  January.

### Story

Full-screen cards, one idea each, tap/arrow/swipe to advance, progress ticks
along the top. A card is skipped when its block is missing, so a
Jupyter-only user gets a shorter story instead of zeros.

| # | Card | Uses | Example copy |
|---|---|---|---|
| 1 | Intro | `profile` | "Sam, here's your 2026 on the AF." Member since 2023. |
| 2 | The big number | `condor.jobs` | "You submitted **890,000** condor jobs. Holy smokes." |
| 3 | What that cost | `condor.core_hours`, `fun` | "That's **18 million** core-hours: a single core would have had to start in the year −27." / "…or 818,000 round trips to CERN." |
| 4 | How it went | `succeeded/failed/removed` | Three-segment bar. "About 70% of those failed." (only said this bluntly above ~50%; otherwise "89% exited cleanly") |
| 5 | Your busiest day | `busiest_day`, `by_month` | "June 23: 1,561 jobs in one day." Month sparkline. |
| 6 | When you work | `by_hour`, `by_dow` | 24-hour radial clock. "Peak hour: 2 pm. 0% weekends. Respect." |
| 7 | Where it ran | `favorite_worker_node`, `distinct_worker_nodes` | "Your jobs landed on 53 workers. c111 did the most." |
| 8 | Interactive | `ssh`, `jupyter` | "1,240 hours logged in, mostly on login03. Longest streak: 41 days." |
| 9 | Disk | `disk` | "/data grew by 934 GB to 2.6 TB, 5.2 M files. That's 47% of your quota." |
| 10 | Extremes | `longest_job_hours`, `max_memory_gb`, `gpu_hours`, `biggest_single_submit` | "Longest job: 9 days." |
| 11 | Where you stand | `ranks` | "Top 5% by core-hours among 316 batch users." Percentile only, never names. |
| 12 | Archetype | `badges[0]` + rest | Big title ("Batch Titan"), the reason, other badges as chips. |
| 13 | Facility | `facility` | "You were one of 538 people from 160 institutions who ran 13.4 M jobs." |
| 14 | Share | — | Summary card with a "save image" button; shows only totals and archetype. |

Users with `has_activity: false` (348 of them) get cards 1 and 13 and a
"quiet year — here's what's new on the AF" link to the docs.

### Look and build

- One Jinja template extending `base.html`, with the user's block embedded as
  JSON in a `<script type="application/json">` tag and a small vanilla JS
  controller for navigation and count-up animation. No new dependencies; charts
  are inline SVG (12 bars, a 24-segment ring, a 3-segment bar).
- Bold, saturated, one accent colour per card, huge numerals. Respect
  `prefers-reduced-motion`; every chart has its numbers in text so screen
  readers and captions get the same story.
- Number formatting in the template (`890,000`, `2.6 TB`, `18 M`), never in the
  JSON.

### Tone and privacy rules

- A user sees only their own numbers. Comparisons are percentiles.
- Failure and efficiency cards tease gently and link to the relevant docs
  (memory requests, `condor_q -hold`) so the card is useful, not only a roast.
- No leaderboard and no per-institution ranking unless an institution has at
  least 5 active users, and then only aggregate.
- Footer on every card: "Data from HTCondor history, login-node and Jupyter
  monitoring, and disk accounting. Batch data through Dec 7." with a link to a
  short "how this was computed" page generated from section 2.

### For the team's records

Judith's suggestion of an end-of-year wrap-up for our own records falls out of
the same file: `facility` plus a few sorted tables from `users` is an internal
annual report, and feeds the WBS 5 quarterly report.

## 6. Phase 2 sources (need cluster access)

Not reachable through ES or Graphite; `CLAUDE_CODE_PROMPT.md` asks for one
`raw/k8s_<source>.json` per source, keyed by unix name, which
`build_wrapped.py` can then merge:

- JupyterHub/BinderHub DB: launches, images, GPU sessions
- ServiceX DB: transforms, files, bytes per user
- REANA DB: workflows per user
- MCP platform DB: tool calls per user, top tools
- coffea-casa: sessions, plus the e-mail → unix name map for the 65 unmapped users
- Keycloak: login events
- HTCondor schedd history Dec 7 → now (or just fix adstash)

## 7. Open questions

1. Does `agent_procs` mean AI coding agents?
2. Is `cpu` in `stats.af.*.users.*` summed `ps %cpu`?
3. Opt-out: do we want one, and should inactive users see a page at all?
4. Should the flight equivalence stay time-based, or do we want an energy/CO2
   figure (needs W per core and a grid factor we'd have to stand behind)?
5. Can `users.json` carry e-mail so coffea-casa users can be joined?
