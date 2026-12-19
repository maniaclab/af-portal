# Prompt for Claude Code: per-user 2026 usage from cluster-side databases

Paste the block below into a Claude Code session that has `kubectl` access to
the UChicago AF cluster.

---

I'm building "AF Wrapped 2026": one JSON of per-user 2026 usage for the UChicago
ATLAS Analysis Facility. HTCondor, SSH/Jupyter presence and disk are already
done from Elasticsearch and Graphite (see `wrapped2026/DESIGN.md` in the
af-portal repo). I need the sources that only exist in databases inside the
cluster.

**Rules**

- Read-only. `kubectl get/describe/logs/exec` with `SELECT` queries only. No
  writes, no restarts, no schema changes, no port-forwards left running.
- Find each service first (`kubectl get ns`, then deployments/statefulsets/
  secrets in the likely namespace); don't assume names. If a database is
  external to the cluster, tell me where it is instead of guessing.
- Aggregate in SQL. Do not dump raw rows, tokens, notebook contents, prompts or
  request payloads. Never print secrets; use them only inside the `exec`.
- Window: `2026-01-01T00:00:00Z` ≤ t < `2027-01-01T00:00:00Z`.
- Key everything by AF unix name (the keys of `af-portal/users.json`). If a
  service keys users by e-mail, sub, or an encoded name, also write the mapping
  you used and list the identities you could not map.
- Write one file per source to `af-portal/wrapped2026/raw/k8s_<source>.json`
  shaped as:
  `{"_source": {"namespace", "workload", "db", "queries": [...], "extracted_at", "notes"}, "users": {"<unix_name>": {...}}, "unmapped": [...]}`
- If a source doesn't exist or has no per-user data, write the file anyway with
  an empty `users` and say why in `notes`.

**Sources and what I want per user**

1. **JupyterHub / BinderHub** (hub database, and KubeSpawner/BinderHub launch
   logs or events if the DB has no history): servers launched, total and
   longest session duration if recorded, distinct images or repos with the top
   3, GPU sessions, first and last launch.
2. **af-portal JupyterLab notebooks** (deprecated path; pods labelled by owner
   if any history survives, e.g. in events or Prometheus `kube_pod_labels`):
   notebooks created, total pod-hours, GPU pod-hours.
3. **ServiceX** (Postgres behind the ServiceX app; check each instance):
   transform requests, files processed, files failed, bytes, distinct datasets
   (DIDs), busiest day, first and last request.
4. **REANA** (reana-db Postgres): workflows by final status, total run time,
   workflow engine counts (serial / snakemake / yadage / cwl), busiest day.
5. **MCP platform** (the UChicago ATLAS AF MCP gateway DB): tool calls, distinct
   tools with the top 5, distinct MCP servers, failures, feedback reports
   filed, first and last call, calls per month.
6. **coffea-casa** (hub DB): sessions and, importantly, the mapping from its
   user keys (they look like `first-2elast-40cern-2ech`, an escaped e-mail) to
   AF unix names. Elasticsearch has 65 coffea-casa users I can't currently
   join.
7. **Keycloak** (event store, if login events are retained): logins per user,
   distinct clients with the top 3, first and last login.
8. **Dask** (dask-gateway or dask-kubernetes, if deployed): clusters created,
   peak workers, worker-hours.
9. **HTCondor history after 2026-12-07** (the `af_condor` feed in ES stopped
   that day): from each schedd (head01, head04, login01–04), per Owner for
   `CompletionDate`/`EnteredCurrentStatus` after `2026-12-07T14:30:00Z`: jobs,
   exit-0 jobs, removed jobs, Σ `RemoteWallClockTime*CpusProvisioned`,
   Σ `RemoteUserCpu+RemoteSysCpu`, GPU-seconds, max `RemoteWallClockTime`,
   excluding `JobUniverse` 7 and 12. If you can see why `condor_adstash`
   stopped shipping, tell me; fixing that feed is better than this extract.

**Also report**

- For each source: retention (earliest row you can see), how users are keyed,
  and anything that makes the numbers untrustworthy.
- Anything else in the cluster with per-user 2026 history that would make a
  good "wrapped" stat (Prometheus per-user pod CPU/GPU, Harbor pushes, Open
  WebUI / AF assistant usage, XCache per-user if it exists).

Finish with a short table: source, users found, users unmapped, earliest data,
file written.
