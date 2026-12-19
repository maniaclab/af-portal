"""Shared helpers for the cluster-side (kubectl) extracts of AF Wrapped 2026.

Every query runs through ``kubectl exec ... psql`` against the pod's local
socket with ``default_transaction_read_only=on``, so a mistyped statement
cannot write. Credentials never leave the pod.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import arrow

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw"

WINDOW_START = "2026-01-01T00:00:00Z"
WINDOW_END = "2027-01-01T00:00:00Z"
# SQL fragment for a timestamptz column inside the 2026 window.
WINDOW_SQL = f"between '{WINDOW_START}'::timestamptz and '{WINDOW_END}'::timestamptz - interval '1 microsecond'"


def kubectl(*args: str, stdin: str | None = None) -> str:
    """Run kubectl and return stdout, raising with stderr on failure."""
    proc = subprocess.run(
        ["kubectl", *args], input=stdin, capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        msg = f"kubectl {' '.join(args[:4])} failed: {proc.stderr.strip()}"
        raise RuntimeError(msg)
    return proc.stdout


def psql_json(namespace: str, pod: str, container: str, db: str, sql: str, user: str | None = None):
    """Run one read-only SELECT that yields a single JSON value and decode it.

    The SQL is passed on stdin so quoting never has to survive the shell.
    """
    cmd = ["exec", "-i", "-n", namespace, pod, "-c", container, "--",
           "env", "PGOPTIONS=-c default_transaction_read_only=on",
           "psql", "-X", "-q", "-d", db, "-At", "-v", "ON_ERROR_STOP=1"]
    if user:
        cmd += ["-U", user]
    out = kubectl(*cmd, stdin=sql).strip()
    return json.loads(out) if out else None


def load_users() -> dict:
    return json.loads((RAW / "users.json").read_text())


def load_identity_map() -> dict:
    return json.loads((RAW / "k8s_identity_map.json").read_text())


def write_source(name: str, source: dict, users: dict, unmapped: list) -> Path:
    """Write raw/k8s_<name>.json in the shape DESIGN.md expects."""
    source = {"extracted_at": arrow.utcnow().isoformat(), **source}
    path = RAW / f"k8s_{name}.json"
    path.write_text(
        json.dumps({"_source": source, "users": users, "unmapped": sorted(unmapped)},
                   indent=1, sort_keys=True, default=str)
    )
    return path
