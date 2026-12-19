# AF Wrapped 2026 — design plan

"Your AF Year at a Glance": a logged-in user opens `af.uchicago.edu/wrapped2026`
and sees a short story of their own year on the UChicago Analysis Facility.

The approach is the one proposed in Slack: precompute one JSON keyed by
`unix_name`, document where every number comes from, and have the portal do
nothing but look up the logged-in user and render.

**Status (2026-12-19):** the pipeline exists; HTCondor numbers stop at
2026-11-30 (see gap 1). `data/wrapped2026.json` (4.3 MB) holds all 886 users
from `raw/users.json`; 544 have activity. The page is built (section 5).

```
wrapped2026/
  DESIGN.md                  this file
  CLAUDE_CODE_PROMPT.md      prompt for the kubectl-only sources (phase 2)
  scripts/fetch_es.py        the 5 Elasticsearch aggregations
  scripts/fetch_graphite.py  disk + login-node process metrics
  scripts/build_wrapped.py   raw/ + node_hardware.json -> data/wrapped2026.json
  node_hardware.json         worker node -> CPU class / GPU device
  raw/                       source dumps (gitignored, per-user data)
  data/wrapped2026.json      the output (gitignored, per-user data)
```

## 1. Facility headline numbers (build of 2026-12-19)

|                                                      |                                                         |
| ---------------------------------------------------- | ------------------------------------------------------- |
| Registered / active users                            | 886 / 544                                               |
| Users with HTCondor jobs / SSH / Jupyter             | 324 / 489 / 204                                         |
| New users in 2026                                    | 222                                                     |
| Institutions with an active user                     | 161                                                     |
| HTCondor payload jobs, Jan–Nov                       | 12.9 M (9.39 M exit 0, 1.22 M non-zero, 2.27 M removed) |
| HTCondor core-hours / GPU-hours, Jan–Nov             | 17.0 M / 8.6 k                                          |
| Busiest batch day                                    | 2026-07-31, 186,080 jobs                                |
| SSH logged-in hours                                  | 177 k                                                   |
| Jupyter launches / GPU-hours reserved                | 7,169 / 129 k                                           |
| ServiceX requests / REANA workflows / MCP tool calls | 29,397 / 37,189 / 40,065                                |
| `/data` in use                                       | 1.08 PB                                                 |

Median batch user: 3,330 jobs, 2,900 core-hours, 11% of completed jobs exiting
non-zero. The largest submitter ran 1.02 M jobs. All HTCondor figures are lower
bounds (gap 1).

## 2. Data sources

### Used

| Block in JSON        | Source                                                                                               | Coverage                                                                                    | Notes                                                                                                               |
| -------------------- | ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `condor`             | ES `af_condor*` (condor_adstash schedd history, one doc per job leaving the queue)                   | 2026-01-01 → **2026-11-30** (cut there on purpose: `fetch_es.py --condor-until 2026-12-01`) | 13.0 M records. Filter on `RecordTime` (epoch-second date; the range needs `"format": "epoch_second"`).             |
| `condor.hardware`    | ES `af_condor*` per-owner `StartdName` counts joined to `node_hardware.json`                         | same                                                                                        | Job ads carry no CPU model or GPU device (3 of 13 M jobs have one), so hardware comes from the node the job ran on. |
| `ssh`                | ES `af_monitoring_2025_2`, `kind=ssh`, `cluster=UC-AF`                                               | full year, 5-min snapshots                                                                  | One doc per login node per snapshot with the list of logged-in users. 504 users.                                    |
| `jupyter.jupyterlab` | same index, `kind=jupyter-ml`                                                                        | full year                                                                                   | 188 users, keyed by unix name.                                                                                      |
| `jupyter.binderhub`  | same index, `kind=jupyter-BinderHub`                                                                 | full year                                                                                   | 56 users, keyed by unix name.                                                                                       |
| `login_procs`        | Graphite `stats.af.login0N_af_uchicago_edu.users.<user>.{procs,cpu,rss_bytes,agent_procs,git_procs}` | **2026-09-26 →** now, 30-min step                                                           | login01–04 have data; login05/06 have none.                                                                         |
| `disk`               | Graphite `af.diskusage.{data,numfiles,maxquotabyte,lastmodified,cold,work}.<user>`                   | 2025-11-14 → now                                                                            | Value in first week of year and latest value. ~1,000 users.                                                         |
| `profile`            | `users.json` (CI-Connect export)                                                                     | —                                                                                           | name, institution, join date.                                                                                       |

### Cluster-side sources (merged 2026-12-19)

Extracted by a Claude Code session with `kubectl` (prompt in
`CLAUDE_CODE_PROMPT.md`, scripts `scripts/k8s_*.py`), one
`raw/k8s_<source>.json` each.

| Block in JSON                         | File                  | Coverage                                           | Users     | Notes                                                                                                                            |
| ------------------------------------- | --------------------- | -------------------------------------------------- | --------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `jupyter.jupyterlab` (launches, GPU)  | `k8s_aflab.json`      | 2026-01-01 → 2026-10-23 (path deprecated)          | 168       | Pod lifetimes from Thanos. Hours stay from the ES snapshots; pods add `launches`, `longest_session_hours`, `gpu_hours_reserved`. |
| `jupyter.binderhub` (launches, repos) | `k8s_jupyterhub.json` | full year from Thanos; hub DB only from 2026-10-26 | 87        | `top_repos_or_images` is decoded from image names, so it covers the year.                                                        |
| `jupyter.coffea_casa`                 | `k8s_coffeacasa.json` | 2026-01-02 →                                       | 65 merged | Hours are pod lifetimes. Identities joined on full name only are skipped.                                                        |
| `servicex`                            | `k8s_servicex.json`   | **2026-07-10 →** (older requests purged)           | 26        | 29,397 requests, 11.5 billion events.                                                                                            |
| `reana`                               | `k8s_reana.json`      | **2026-03-27 →**                                   | 5         | 37,189 workflows, almost all one user. Final status is overwritten by cleanup, so only "ran" is reported.                        |
| `mcp`                                 | `k8s_mcp.json`        | **2026-08-26 →** (gateway launch)                  | 52        | 40,065 tool calls.                                                                                                               |
| `dask`                                | `k8s_dask.json`       | 2026-03-18 → 2026-12-07                            | 4         | Derived from `af_condor` (worker jobs named `dask-<cluster>-<n>`).                                                               |

Extracted but not merged:

- `k8s_keycloak.json`: Keycloak keeps 15 days of events, so it is not a 2026
  total.
- `k8s_harbor.json`: one human user.
- `k8s_identity_map.json`: Keycloak e-mail/sub → unix name lookups used by the
  other extracts.
- `k8s_condor_after_1207.json`: 865,034 jobs and 667 k core-hours after the ES
  feed stopped. Not added, because it is complete for head04 while ES is not
  (see gap 1). Once `af_condor` is backfilled, re-run `fetch_es.py` and drop it.

Things to keep straight when presenting these:

- **GPU-hours reserved, not used.** `gpu_hours_reserved` is GPUs requested × pod
  wall time (129 k facility-wide). There is no GPU utilisation data. Never add
  it to, or rank it against, the 8.9 k HTCondor GPU-hours.
- **Two measures of notebook hours.** For the typical user the ES snapshot hours
  and the pod lifetimes agree (median ratio 0.99 over 144 JupyterLab users), but
  the totals do not: 83 k vs 153 k hours for JupyterLab and 10.7 k vs 19 k for
  BinderHub. A few heavy users have far more pod time than snapshot time.
  `hours` is the ES figure wherever ES has the user; find out which is right for
  the heavy users before quoting a facility total.
- **Partial-year services.** ServiceX, REANA and MCP cards must say "since July
  / March / August", not "this year".
- **Two definitions of Dask.** The Dask Wrangler badge (25 users) counts condor
  jobs carrying a `daskworkername` attribute; the `dask` block (4 users) counts
  `dask-*` batch names. Pick one.

### Hardware ("your favorite CPU was…")

`node_hardware.json` maps worker nodes to five CPU classes and the GPU nodes to
a device. It was built from `condor_status` machine ads (CPU family/model,
thread count, `GPUs_DeviceName`) and NetBox device types on 2026-12-19; each
entry says what it rests on. Share of 2026 core-hours by class:

| Class                                              | Nodes            | Threads/node | In service | Core-hours | Favorite of |
| -------------------------------------------------- | ---------------- | ------------ | ---------- | ---------- | ----------- |
| Intel Xeon E5 v4 "Broadwell" (Dell R630)           | c036–c110        | 40           | 2016       | 43%        | 189 users   |
| AMD EPYC "Bergamo", Zen 4c (Gigabyte R283-Z96)     | c111–c115        | 512          | 2024       | 27%        | 76 users    |
| AMD EPYC "Rome", Zen 2 (Dell R7525)                | c001–c019        | 96           | 2021       | 22%        | 20 users    |
| Intel Xeon "Ice Lake" (Dell R750)                  | c020–c035        | 112          | 2021       | 8%         | 24 users    |
| Intel Xeon "Skylake" GPU nodes (Supermicro 4029GP) | g003, g006, g007 | 48           | 2019       | 0.2%       | 12 users    |

Per user, `condor.hardware` has `favorite_cpu`, `cpu_mix` (jobs, core-hours and
share per class), `cpu_generations_used`, `avg_cpu_vintage` (core-hour weighted
in-service year), `jobs_on_mwt2_workers`, and for GPU jobs `favorite_gpu` /
`gpu_mix` with the favorite GPU node. Example copy: "Your favorite CPU was a
2016 Broadwell Xeon: 40% of your core-hours. Your jobs' average hardware vintage
was 2019.6." / "76 of you preferred the 512-thread Bergamo boxes."

Limits:

- CPU codenames come from family/model numbers, not from the machines' model
  strings. Someone who knows the purchases should check the labels.
- Every HTCondor GPU job in 2026 ran on g003, g006 or g007, and all three are 8×
  RTX 2080 Ti (g006 from its machine ad; g003/g007 from the shared chassis and
  the 24 RTX 2080 Ti in `af_monitoring`). So "favorite GPU" has one possible
  answer for batch; the card is better as "favorite GPU node".
- The interesting GPU variety (A100, A100 MIG slices, H200, V100, 1080 Ti) is
  all in Jupyter, where it is not yet attributed per user. That needs a Thanos
  query joining each notebook pod to its node's `nvidia.com/gpu.product` label.
- c111, c112 and c115 were not in the pool when the map was built.

### Definitions worth knowing

- **Payload jobs** exclude `Universe` in (Scheduler, Local), i.e. DAGMan
  processes. Those are counted separately as `dagman_runs`.
- **succeeded** = `Status=Completed` and `ExitCode=0`; **failed** = Completed
  with non-zero exit; **removed** = `Status=Removed` (`removed_by_user` is the
  subset whose `RemoveReason` starts with "via condor_rm").
  `failure_rate = failed / (succeeded + failed)`.
- **core_hours** = Σ `RemoteWallClockTime × CpusProvisioned`; **cpu_hours** = Σ
  (`RemoteUserCpu + RemoteSysCpu`); `cpu_efficiency` is their ratio (can exceed
  1 for multithreaded jobs on a 1-core request).
- **ssh.hours** = distinct 5-min slots the user appeared in × 5 min;
  `session_hours` counts a user on two login nodes twice.
- **login_procs.node_hours_with_processes** counts half-hours where the user had
  any process on a node, so an idle tmux counts. `cpu_core_hours` assumes the
  `cpu` metric is summed `ps %cpu` (percent of one core).
- All hour-of-day and day bucketing is **America/Chicago**. The page can rotate
  the 24-bin histograms by the browser's offset from Chicago.

### Looked at and not used

| Source                                     | Why not                                                                                                                                                                                                                                                   |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ES `af_monitoring_2025_2` `kind=condorjob` | Snapshot of queue state, not a job ledger: 1.22 M "finished" docs for November against 2.12 M in `af_condor`.                                                                                                                                             |
| Graphite `af.condor.byowner.*`             | Sparse (25 points for a typical user); ES is the better ledger.                                                                                                                                                                                           |
| ES `jupyter-coffea` (same index)           | Keyed by encoded e-mail. Superseded by `k8s_coffeacasa.json`, which maps 64 of the 65 keys.                                                                                                                                                               |
| ES `*_dcache_billing`, `*_dcache_access`   | Being reloaded today (#mwt2-operations); per-user handle is the certificate name, all AF users map to one uid. Rob's AF-reads analysis (116 AF hosts, 377 k requests, 298 TB of file size, Nov 1 – Dec 18) is marked unverified. Revisit in the new year. |
| ES `servicex-*`, `servicey-*`              | Component logs keyed by request id, no user field. Needs the ServiceX DB.                                                                                                                                                                                 |
| ES `xc-gstream-*` (XCache)                 | Per-file access records, no user. Usable for a facility-wide stat only.                                                                                                                                                                                   |
| ES `logs-system.auth-*`                    | Only es-head04 and uct2-misp, not the AF login nodes.                                                                                                                                                                                                     |
| ES `rucio-nongrid-traces-*`                | Last index is 2026-10-06, and Rucio accounts are not AF unix names.                                                                                                                                                                                       |
| Graphite `gpu.*`, `nfs.*.by-user`          | GPU metrics are per device, NFS is keyed by numeric uid.                                                                                                                                                                                                  |

### Known gaps to close before publishing

1. **`af_condor` is incomplete, and not only after 2026-12-07.** The feed
   stopped on Dec 7 (condor 26.0.1 RPM against older bindings in the adstash
   venv, then an elasticsearch-py 9 client adstash does not support). Worse,
   head04 has probably been undercounted all along: on Dec 6 the htcondordb copy
   of head04's history has 87,471 jobs against 46,192 in `af_condor`, with gaps
   up to 4× in busy 20-minute windows. The suspected cause is
   `ADSTASH_SCHEDD_HISTORY_MAX_ADS=10000` dropping bursts (unconfirmed), and
   htcondordb only reaches back to 2026-09-21, so the size of the hole before
   then is unknown. Every batch number and rank in this file is a lower bound
   for head04 users until that is fixed and backfilled. Because a backfill is
   not possible yet, the HTCondor blocks are cut at **2026-11-30** and every
   batch card should say "January to November". "Cores running nonstop" and
   "seconds between jobs" are averaged over those 334 days. The agent's
   `k8s_dask.json` still runs to Dec 7.
2. **`agent_procs` semantics.** Resolved: it is mostly ssh-agent, so the badge
   built on it was removed and the field is no longer written.
3. **`max_memory_gb`** tops out at 715 GB (p95 119 GB). `MemoryUsage` may
   include page cache; sanity-check before showing it.
4. **Identity mismatches.** 7 condor owners and 15 ssh names are not in
   `users.json` (service accounts such as `atlas-coffea`, `root` and `vulnscan`,
   plus a few that look like real people). Listed in `_meta.unmatched`; they get
   no page.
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
  `fetch_es.py --print` shows them, and with `ES_URL`/`ES_API_KEY` it posts them
  directly (that path is untested).
- `fetch_graphite.py --part disk|procs|login01…` needs only HTTP access to
  `graphite.mwt2.org`. Wide globs are slow (about 3 min per part) and
  graphite-web returns intermittent 500s, hence the retries and parts.
- `build_wrapped.py` is stdlib-only and takes about a second. Badge rules and
  the fun-equivalence constants live at the top of it.

Final run: after the adstash backfill, in the first days of January, so the year
is complete. Rerunning is idempotent.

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
      "ranks":       { "<metric>": { "rank", "of", "top_percent", "show" } },
      "best_slice_ranks": { "batch_hour|batch_weekday|batch_month|ssh_hour": { "label", "rank", "of", "value" } },
      "group_ranks": { "join_year|institution": { "group", "active_members", "<metric>": { "rank", "of" } } },
      "fun":         { ...see "Comparisons" below... },
      "badges":      [ { "id", "title", "why" } ]     // first one is the headline archetype
    }
  }
}
```

Blocks are absent when a user has no data for them.

### Ranks

Three kinds, all computed in `build_wrapped.py` from data already in `raw/`:

- `ranks.<metric>`: rank among everyone with a non-zero value. Volume
  (`core_hours`, `jobs`, `gpu_hours`, `ssh_hours`, `jupyter_hours`,
  `data_bytes`, `num_files`, `data_growth_bytes`), extremes
  (`longest_job_hours`, `biggest_single_submit`, `busiest_day_jobs`,
  `distinct_worker_nodes`, `batch_active_days`, `batch_streak_days`,
  `ssh_active_days`, `ssh_streak_days`) and quality (`clean_exit_rate`,
  `cpu_efficiency`, only for users with 100+ completed jobs). Each entry has
  `rank`, `of`, `top_percent` and `show`: `"rank"` for the top 20, `"percent"`
  below that. The page should honour `show`; "#212 of 331" is not a prize.
- `best_slice_ranks`: the hour of day, weekday and month in which the user ranks
  highest for batch submissions, and the hour of day for SSH. 15 users are #1 in
  some slice and 77 are top-10 in one.
- `group_ranks.join_year` / `.institution`: rank within the same join-year
  cohort or institution, only for groups with 5+ active members and 5+ ranked
  values (515 users get a cohort rank, 329 an institution rank).

There are deliberately no ranks on failure rate, removed jobs or queue wait.

### Comparisons (`fun`)

| Field                                                                                      | How it is computed                                                   | Example copy                                                                                                       |
| ------------------------------------------------------------------------------------------ | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `cores_running_nonstop`                                                                    | core-hours / hours in the HTCondor window (334 days)                 | "324 cores running nonstop, January through November."                                                             |
| `single_core_start_year`                                                                   | year − core-hours / 8,766                                            | "One core would have had to start in 1713."                                                                        |
| `roundtrip_flights_to_cern`                                                                | core-hours / 22 h                                                    | "124,783 round trips to CERN."                                                                                     |
| `physics_phds_back_to_back`                                                                | core-hours / (6 y median PhD)                                        | "52 physics PhDs, back to back. Yours is still in progress."                                                       |
| `facility_share_percent`                                                                   | core-hours / facility total                                          | "15.7% of everything the AF computed."                                                                             |
| `times_the_median_user`                                                                    | value / median of active users                                       | "876× the typical batch user."                                                                                     |
| `seconds_between_jobs`                                                                     | seconds in the HTCondor window / jobs                                | "One job every 39 seconds, January through November."                                                              |
| `queue_wait_total_days`                                                                    | avg wait × jobs                                                      | "Your jobs spent a combined 261 years in line."                                                                    |
| `higgs_bosons_if_lhc_ran_that_long`                                                        | core-seconds × 59.9 pb × 2×10³⁴ cm⁻²s⁻¹ (≈1.2 Higgs/s)               | "Run the LHC for that long and ATLAS gets 11.8 billion Higgs bosons…"                                              |
| `of_which_h_to_4l`, `of_which_h_to_gamgam`                                                 | × BR                                                                 | "…of which 1.5 million decay to four leptons. You'd still have to find them."                                      |
| `bunch_crossings_ms`                                                                       | jobs / 40 MHz                                                        | "At one job per bunch crossing, your year lasted 19 ms."                                                           |
| `avg_job_in_neutron_lifetimes`                                                             | mean job wall time / 878 s                                           | "Your average job outlived 8 free neutrons."                                                                       |
| `proton_lhc_laps_per_avg_job`                                                              | mean job wall time × 11,245 Hz                                       | "A proton lapped the LHC 79 million times while it ran."                                                           |
| `success_significance_sigma`                                                               | two-sided Gaussian z of the failure fraction (100+ completed jobs)   | "Your jobs succeed at 1.8σ. Evidence, not discovery."                                                              |
| `failed_jobs_would_rank`                                                                   | position of failed-job count in the jobs ranking                     | "Your failed jobs alone would be the #83 user."                                                                    |
| `energy_kwh`, `milk_chocolate_kg`                                                          | core-hours × 10 W; kWh × 860 kcal / 5.35 kcal per g                  | "That's the energy in 4.4 tonnes of milk chocolate…"                                                               |
| `swiss_chocolate_bars`                                                                     | chocolate mass / 100 g tablet                                        | "44,149 bars of Swiss milk chocolate. CERN's kiosk would like a word."                                             |
| `mass_equivalent_micrograms`                                                               | energy / c²                                                          | "By E = mc², your year weighed 1.1 mg."                                                                            |
| `pp_collisions_of_energy`                                                                  | energy / 13.6 TeV                                                    | "The same energy as 4.5×10¹⁶ proton collisions at 13.6 TeV."                                                       |
| `integrated_luminosity_fb`, `higgs_discovery_datasets`, `run2_datasets`, `hl_lhc_datasets` | core-seconds × 2×10³⁴; / 10.6, 140, 3000 fb⁻¹                        | "Enough beam time for 197,000 fb⁻¹: the whole HL-LHC programme 66 times over."                                     |
| `jobs_per_early_atlas_paper`                                                               | jobs / 1,000                                                         | "757 jobs for each of ATLAS's first thousand papers."                                                              |
| `core_hours_per_atlas_author`                                                              | core-hours / 3,000                                                   | "915 core-hours for every name on the author list."                                                                |
| `grad_student_years_on_chocolate`                                                          | kcal / 2,000 per day                                                 | "…enough to run a grad student for 32 years."                                                                      |
| `ssh_work_weeks`, `ssh_percent_of_year`, `ssh_fraction_of_a_phd`                           | SSH hours / 40 h, / 8,766 h, / 6 y                                   | "Logged in for 46% of the year."                                                                                   |
| `works_like`                                                                               | circular mean of the activity histogram, shifted so it sits at 13:30 | "You keep CERN hours." A toy: only emitted when the offset maps to a named place, and long-lived sessions skew it. |
| `avg_file_mb`, `files_per_job`, `data_growth_gb_per_day`                                   | disk arithmetic                                                      | "8.8 files on /data for every job you ran."                                                                        |

Sourced constants: σ(pp→H) = 59.9 pb at 13.6 TeV (SM value quoted in ATLAS
arXiv:2306.11379), sustained Run 3 luminosity 2×10³⁴ (ATLAS arXiv:2305.16623),
6-year median physics PhD (AIP), 535 kcal per 100 g milk chocolate (USDA),
HL-LHC 3,000 fb⁻¹, ATLAS's 1,000th collision paper (June 2021) and "almost 3000
scientific authors" (atlas.cern). From memory and to be checked: BR(H→γγ)
2.27×10⁻³, BR(H→4ℓ) 1.24×10⁻⁴, neutron lifetime 878.4 s, Higgs discovery dataset
10.6 fb⁻¹, Run 2 140 fb⁻¹. **Guess: 10 W per core**; everything in the energy
rows scales with it, so replace it with a measured facility number (node power /
cores, times PUE) before showing chocolate to anyone.

The Higgs figure is bosons _produced_ at one interaction point at levelled
luminosity for that long, not bosons anyone could select.

Badges (rule-based, counts from the first run): Class of the Year 222, Agent
Operator 133, Explorer 110, Marathoner 103, Notebook Native 86, Night Owl 76,
Clean Sheet 43, Weekend Warrior 39, Data Hoarder 27, GPU Whisperer 25, Dask
Wrangler 25, On a Streak 20, Batch Titan 17, Always On 10, Chaos Agent 10.

## 5. The page

### What is built (2026-12-19)

- `portal/wrapped.py`: loads the JSON (re-read when the file changes) and turns
  one user's record into a list of cards, with the charts as inline SVG. No
  Flask imports, so it is unit-tested in `tests/test_wrapped.py`.
- `portal/views.py`: `/wrapped2026` (`members_only`, user from the session) and
  `/admin/wrapped2026/<unix_name>` (`admins_only` preview). The data path is
  `WRAPPED_2026_JSON` in `portal.conf`, defaulting to
  `wrapped2026/data/wrapped2026.json`.
- `portal/templates/wrapped2026.html`, `wrapped_stage.html`,
  `static/css/wrapped.css`, `static/js/wrapped.js`, and an entry in the Services
  menu (service key `wrapped2026`, so `FLASK_DISABLED_SERVICES` can switch it
  off).
- `wrapped2026/scripts/preview_page.py <unix_name>` renders the same cards to a
  standalone HTML file without running the portal.

Each card is drawn like a ROOT canvas: black frame, Helvetica, an "AF Wrapped
Internal" label, a stats box, histograms with error bars, a you/median ratio
panel, and an event display of the user's year on the first card. Without
JavaScript the cards stack and print.

Added on the second pass:

- Every card has a plain-words **source line** and an **(i)** that lists the
  assumptions behind anything computed. Neither names internal systems (there is
  a test for that).
- **Sharing:** each card carries its own text and a self-contained 1200×630 SVG;
  "Copy text", "Copy image" and "Save image" work in the browser with no server
  round trip. Mattermost has no share link, so the route there is paste.
- **Figures** on the text-only cards (flight arc, collision, chip, terminal,
  quota gauge, chocolate bar), and CSS/JS animation of figures and numbers each
  time a card is shown. No animation library; reduced-motion is honoured.
- **Energy is measured, not assumed.** Mean wall power per server over the year
  from the servers' own power sensors (`raw/graphite_ipmi_power.json`,
  `fetch_graphite.py --part power`), divided by hardware threads: Rome 5.4 W,
  Ice Lake 6.5 W, Broadwell 5.7 W per thread. Bergamo and the GPU nodes report
  no usable sensor and take the mean of those (5.85 W). Each user's figure is
  weighted by where their jobs ran. Cooling is not included.
- **Notebook GPU types** per user from `raw/k8s_jupyter_gpu.json` (`jupyter_gpu`
  block): 109 users, 77 of whom mostly used A100 MIG slices.
- **"Agent Operator" badge removed.** It was built on the login-node
  `agent_procs` metric, which on a login node is mostly ssh-agent. AI-agent use
  is now only reported from the MCP gateway ("Tool Caller").
- The files-on-/data line is gone; the count was not trustworthy.

Still open: the routes have been exercised through Flask's test client with the
portal's external dependencies stubbed, but not in a deployed portal; dCache
reads per user are possible but only from 2026-11-01 (see below).

### Location ranks

`institution_geo.json` (tracked, a draft to correct) maps each institution name
as entered to a canonical name, country, US state or Canadian province, and time
zone. The build uses it to merge spelling variants (219 names become 145
institutions) and to rank within state or province, country, and standard-time
UTC offset, for groups of five or more. The ambiguous entries were reviewed on
2026-12-19; "IRIS-HEP Fellow 2026" is placed at Princeton.

### dCache reads (not included)

The billing records in Elasticsearch start on 2026-11-01 (258 M records) and
were still being reloaded on 2026-12-18. Transfer records carry the file, its
size, bytes moved, the pool and the client address, but no user; the user is a
certificate name on the matching door request. A per-user "you read N TB" card
would need: joining transfers to door requests, filtering to AF client
addresses, and mapping certificate names to unix names through the identity map.
That is a seven-week window at best, so it would be a "since November" card, and
it should wait until the reload has been checked.

### Serving (original sketch)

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
    return render_template(
        "wrapped2026.html", me=me, facility=data["facility"], meta=data["_meta"]
    )
```

- The user is taken from `session["unix_name"]` only. No username in the URL, so
  there is nothing to enumerate.
- The whole file never reaches the browser; the template gets one user's block
  plus `facility`.
- Ship the JSON as a Kubernetes Secret or a file on the portal's volume, with
  the path in `portal.conf` (`WRAPPED_2026_JSON`). It is per-user usage data and
  should stay out of git and out of the image.
- An `/admin/wrapped2026/<unix_name>` preview behind `@decorators.admins_only`
  is worth having for checking copy against real data.
- Add a nav entry next to "HTCondor usage" and a banner on the home page in
  January.

### Story

Full-screen cards, one idea each, tap/arrow/swipe to advance, progress ticks
along the top. A card is skipped when its block is missing, so a Jupyter-only
user gets a shorter story instead of zeros.

| #   | Card             | Uses                                                                       | Example copy                                                                                                                    |
| --- | ---------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Intro            | `profile`                                                                  | "Sam, here's your 2026 on the AF." Member since 2023.                                                                           |
| 2   | The big number   | `condor.jobs`                                                              | "You submitted **890,000** condor jobs. Holy smokes."                                                                           |
| 3   | What that cost   | `condor.core_hours`, `fun`                                                 | "That's **18 million** core-hours: a single core would have had to start in the year −27." / "…or 818,000 round trips to CERN." |
| 4   | How it went      | `succeeded/failed/removed`                                                 | Three-segment bar. "About 70% of those failed." (only said this bluntly above ~50%; otherwise "89% exited cleanly")             |
| 5   | Your busiest day | `busiest_day`, `by_month`                                                  | "June 23: 1,561 jobs in one day." Month sparkline.                                                                              |
| 6   | When you work    | `by_hour`, `by_dow`                                                        | 24-hour radial clock. "Peak hour: 2 pm. 0% weekends. Respect."                                                                  |
| 7   | Where it ran     | `favorite_worker_node`, `distinct_worker_nodes`                            | "Your jobs landed on 53 workers. c111 did the most."                                                                            |
| 8   | Interactive      | `ssh`, `jupyter`                                                           | "1,240 hours logged in, mostly on login03. Longest streak: 41 days."                                                            |
| 9   | Disk             | `disk`                                                                     | "/data grew by 934 GB to 2.6 TB, 5.2 M files. That's 47% of your quota."                                                        |
| 10  | Extremes         | `longest_job_hours`, `max_memory_gb`, `gpu_hours`, `biggest_single_submit` | "Longest job: 9 days."                                                                                                          |
| 11  | Where you stand  | `ranks`                                                                    | "Top 5% by core-hours among 316 batch users." Percentile only, never names.                                                     |
| 12  | Archetype        | `badges[0]` + rest                                                         | Big title ("Batch Titan"), the reason, other badges as chips.                                                                   |
| 13  | Facility         | `facility`                                                                 | "You were one of 544 people from 161 institutions who ran 12.9 M jobs."                                                         |
| 14  | Share            | —                                                                          | Summary card with a "save image" button; shows only totals and archetype.                                                       |

Users with `has_activity: false` (348 of them) get cards 1 and 13 and a "quiet
year — here's what's new on the AF" link to the docs.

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
  monitoring, and disk accounting. Batch data through Nov 30." with a link to a
  short "how this was computed" page generated from section 2.

### For the team's records

Judith's suggestion of an end-of-year wrap-up for our own records falls out of
the same file: `facility` plus a few sorted tables from `users` is an internal
annual report, and feeds the WBS 5 quarterly report.

## 6. Cluster-side sources: what was asked for

Done; see "Cluster-side sources" in section 2 for what came back. The original
wish list:

Not reachable through ES or Graphite; `CLAUDE_CODE_PROMPT.md` asks for one
`raw/k8s_<source>.json` per source, keyed by unix name, which `build_wrapped.py`
can then merge:

- JupyterHub/BinderHub DB: launches, images, GPU sessions
- ServiceX DB: transforms, files, bytes per user
- REANA DB: workflows per user
- MCP platform DB: tool calls per user, top tools
- coffea-casa: sessions, plus the e-mail → unix name map for the 65 unmapped
  users
- Keycloak: login events
- HTCondor schedd history Dec 7 → now (or just fix adstash)

## 7. Open questions

1. Does `agent_procs` mean AI coding agents?
2. Is `cpu` in `stats.af.*.users.*` summed `ps %cpu`?
3. Opt-out: do we want one, and should inactive users see a page at all?
4. Should the flight equivalence stay time-based, or do we want an energy/CO2
   figure (needs W per core and a grid factor we'd have to stand behind)?
5. Can `users.json` carry e-mail so coffea-casa users can be joined?
