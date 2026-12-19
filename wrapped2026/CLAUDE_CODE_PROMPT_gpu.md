# Prompt for Claude Code: per-user Jupyter GPU types, and a hardware check

Paste the block below into a Claude Code session with `kubectl` access to the
UChicago AF cluster, on the branch that already has
`wrapped2026/scripts/k8s_*.py`.

---

Follow-up to the AF Wrapped 2026 extraction (`wrapped2026/DESIGN.md`,
`wrapped2026/CLAUDE_CODE_PROMPT.md`). Two small jobs, same rules as before:
read-only, aggregate only, never print secrets, window `2026-01-01T00:00:00Z` ≤
t < `2027-01-01T00:00:00Z`, key by AF unix name, commit the script you write.

## 1. Which GPU types each user's notebooks ran on

`raw/k8s_aflab.json`, `raw/k8s_jupyterhub.json` and `raw/k8s_coffeacasa.json`
already have GPU-hours reserved per user (GPUs requested × pod wall time), but
not _which_ GPU. I want "your top GPU types were…" per user.

Reuse the pod-lifetime logic and the user mapping from the existing `k8s_*.py`
scripts (owner label for af-jupyter pods, hub user for BinderHub,
`coffea_identities` for coffea-casa). For every single-user notebook pod created
in 2026 that requested a GPU, determine the GPU product:

1. The requested resource name. `nvidia.com/mig-*` requests name the slice
   directly (for example `nvidia.com/mig-1g.5gb`); record it as is.
2. For whole-GPU requests (`nvidia.com/gpu`), the node the pod ran on
   (`kube_pod_info`) joined to that node's GPU product label
   (`nvidia.com/gpu.product`, via `kube_node_labels` in Thanos if node labels
   are exported, otherwise the node's current label from `kubectl get node`).
   Node hardware changed during the year (H200s arrived, 1080 Tis left in
   August, MIG layouts changed in July), so say for each node whether the
   product came from history or from today's label.
3. If neither works, record the node name and product `unknown`. Do not guess.

For reference, `af_monitoring` in Elasticsearch saw these products in 2026:
A100-SXM4-40GB, A100-SXM4-40GB-MIG-1g.5gb, GeForce-RTX-2080-Ti,
GeForce-GTX-1080-Ti, Tesla-V100-PCIE-16GB, H200-NVL, H200-NVL-MIG-1g.16gb,
H200-NVL-MIG-1g.18gb. Use the same spelling where they match.

Write `wrapped2026/raw/k8s_jupyter_gpu.json`:

```json
{
  "_source": {
    "queries": [],
    "extracted_at": "",
    "notes": "",
    "nodes": {
      "<node>": { "product": "", "basis": "thanos_label|current_label|unknown" }
    }
  },
  "users": {
    "<unix_name>": {
      "by_product": [
        {
          "product": "A100-SXM4-40GB-MIG-1g.5gb",
          "sessions": 0,
          "gpu_hours_reserved": 0.0,
          "by_service": {
            "jupyterlab": 0.0,
            "binderhub": 0.0,
            "coffea_casa": 0.0
          }
        }
      ],
      "favorite_node": "",
      "sessions": 0,
      "gpu_hours_reserved": 0.0
    }
  },
  "unmapped": []
}
```

`by_product` sorted by `gpu_hours_reserved`, largest first. The per-user totals
should match the GPU figures already in the three existing files; if they don't,
tell me by how much and why.

Thanos reminder from last time: when the store gateway drops out, history
queries return success with no data. Keep the empty-result check and retry.

There is no GPU utilisation data, so these stay "reserved" hours. If you find
DCGM or any per-pod GPU utilisation series after all, tell me, but don't build
on it.

## 2. Check `wrapped2026/node_hardware.json`

That file maps HTCondor worker nodes to CPU classes and GPU devices. I built it
from `condor_status` family/model numbers and NetBox device types, so the CPU
names are derived, not read. Please verify it without changing any node:

- For one node in each class (c001, c020, c034, c036, c110, c111, c113, c115,
  g003, g006, g007), get the real CPU model string and thread count. Use
  whatever is already exported (`node_cpu_info` in Prometheus/Thanos,
  `kubectl get node -o json` labels such as
  `feature.node.kubernetes.io/cpu-model.*` or `nvidia.com/gpu.product`), and
  only fall back to `lscpu` over ssh if nothing is exported.
- Confirm or correct: c020–c033 match c034/c035; c036 matches c037–c110; c111,
  c112 and c115 match c113/c114; g003 and g007 carry the same GPUs as g006 (8×
  RTX 2080 Ti).
- Edit `node_hardware.json` with the real model strings in a new `"cpu_model"`
  field per class, fix any class boundary that is wrong, and update each
  `"basis"` to say what you checked.

## Report

Finish with: users with GPU notebook sessions, GPU-hours reserved by product
(facility total), any mismatch against the existing files, which node products
came from history versus current labels, and what you changed in
`node_hardware.json`.
