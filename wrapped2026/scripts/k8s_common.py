"""Shared helpers for the cluster-side (kubectl) extracts of AF Wrapped 2026.

Every query runs through ``kubectl exec ... psql`` against the pod's local
socket with ``default_transaction_read_only=on``, so a mistyped statement
cannot write. Credentials never leave the pod.
"""

from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from collections import defaultdict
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


def psql_json(
    namespace: str,
    pod: str,
    container: str,
    db: str,
    sql: str,
    user: str | None = None,
    password_env: str | None = None,
):
    """Run one read-only SELECT that yields a single JSON value and decode it.

    The SQL is passed on stdin so quoting never has to survive the shell.
    ``password_env`` names an environment variable of the pod holding the
    password; it is expanded inside the pod so the secret never reaches us.
    """
    cmd = ["exec", "-i", "-n", namespace, pod, "-c", container, "--"]
    if password_env:
        cmd += ["sh", "-c", f'PGPASSWORD="${password_env}" exec "$@"', "sh"]
    cmd += [
        "env",
        "PGOPTIONS=-c default_transaction_read_only=on",
        "psql",
        "-X",
        "-q",
        "-d",
        db,
        "-At",
        "-v",
        "ON_ERROR_STOP=1",
    ]
    if user:
        cmd += ["-U", user]
    out = kubectl(*cmd, stdin=sql).strip()
    return json.loads(out) if out else None


def load_users() -> dict:
    return json.loads((RAW / "users.json").read_text())


def load_identity_map() -> dict:
    return json.loads((RAW / "k8s_identity_map.json").read_text())


def _norm_name(name: str | None) -> str:
    """Lower-case, strip accents and hyphens, collapse whitespace."""
    ascii_name = (
        unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    )
    return " ".join(ascii_name.lower().replace("-", " ").split())


def name_lookup() -> dict[str, str]:
    """Full name -> unix name from users.json, keeping only names that are unique.

    A last-resort join for services whose accounts have no link to Keycloak
    (e.g. CERN e-mails); every match made this way should be flagged.
    """
    by_name: dict[str, set] = defaultdict(set)
    for un, rec in load_users().items():
        if key := _norm_name(rec.get("name")):
            by_name[key].add(un)
    return {k: next(iter(v)) for k, v in by_name.items() if len(v) == 1}


def match_name(lookup: dict[str, str], name: str | None) -> str | None:
    return lookup.get(_norm_name(name))


def write_source(name: str, source: dict, users: dict, unmapped: list) -> Path:
    """Write raw/k8s_<name>.json in the shape DESIGN.md expects."""
    source = {"extracted_at": arrow.utcnow().isoformat(), **source}
    path = RAW / f"k8s_{name}.json"
    path.write_text(
        json.dumps(
            {"_source": source, "users": users, "unmapped": sorted(unmapped)},
            indent=1,
            sort_keys=True,
            default=str,
        )
    )
    return path


def unescape_jhub(name: str) -> str:
    """Invert JupyterHub's escapism encoding (``-2e`` -> ``.``, ``-40`` -> ``@``, ...)."""
    return re.sub(r"-([0-9a-f]{2})", lambda m: chr(int(m.group(1), 16)), name)


def map_identity(key: str, users: dict, idmap: dict) -> str | None:
    """Resolve a service's user key to an AF unix name, or None if it cannot be mapped.

    Tries, in order: the key itself as a unix name, the key as an e-mail, and the
    key as a Keycloak username. Ambiguous identities were dropped from the
    lookups when the map was built, so no guess is made here.
    """
    if key in users:
        return key
    k = key.lower()
    lk = idmap["lookups"]
    return lk["email"].get(k) or lk["username"].get(k)
