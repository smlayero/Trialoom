"""Keep a single task coordinator per local data directory."""

import sqlite3
from pathlib import Path


def acquire_workspace(root: Path) -> sqlite3.Connection:
    """Hold a dedicated SQLite file lock until shutdown or process exit.

    This database contains no application data. The other databases remain
    independently accessible. Never unlink the file while a service is running.
    """
    root.mkdir(parents=True, exist_ok=True)
    lease = sqlite3.connect(root / ".trialoom.lock", timeout=0, isolation_level=None)
    try:
        lease.execute("BEGIN EXCLUSIVE")
    except sqlite3.Error as exc:
        lease.close()
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise RuntimeError(
                "Another Trialoom service is using this data directory. "
                "Stop it first or choose a different --root."
            ) from exc
        raise
    return lease
