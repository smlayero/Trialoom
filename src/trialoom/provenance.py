"""Identify the host code that produced evidence, independent of the invoking directory."""

import os
import re
import subprocess
from pathlib import Path

from trialoom import __version__

_COMMIT = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")


def source_identity() -> str:
    """Prefer observed Git state, then declared build metadata for installed packages."""
    source = Path(__file__).resolve().parent.parent
    root = source.parent
    fallback = f"version-only:{__version__}"
    if source.name != "src" or not (root / ".git").exists():
        revision = os.environ.get("TRIALOOM_BUILD_REVISION", "")
        return f"build:{revision.lower()}" if _COMMIT.fullmatch(revision) else fallback

    # One read-only Git invocation captures both the revision and local changes.
    try:
        status = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "status",
                "--porcelain=v2",
                "--branch",
                "--no-ahead-behind",
            ],
            cwd=root,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=True,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return fallback
    prefix = "# branch.oid "
    for line in status:
        if line.startswith(prefix) and _COMMIT.fullmatch(line[len(prefix) :]):
            dirty = any(not row.startswith("# ") for row in status)
            return line[len(prefix) :] + ("-dirty" if dirty else "")
    return fallback
