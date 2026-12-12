"""SQLite persistence for suite snapshots and their owner-scoped history indexes."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


class InvalidCursor(ValueError):
    """The requested suite is not in this owner's history."""


class SuiteStore:
    def __init__(self, path: Path):
        self.path = path
        # Initialization runs only after the service has acquired the workspace.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS suites (owner TEXT, id TEXT PRIMARY KEY, body TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS suite_owner ON suites(owner)")
            db.execute("CREATE TABLE IF NOT EXISTS suite_history (id TEXT PRIMARY KEY, body TEXT)")
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='suite_spaces'"
            ).fetchone():
                db.execute(
                    "CREATE TABLE suite_spaces (owner TEXT, space_id TEXT, suite_id TEXT NOT NULL, "
                    "PRIMARY KEY(owner,space_id)) WITHOUT ROWID"
                )
                # Old suites with no cached summary can still have completed points.
                for owner, sid, raw in db.execute("SELECT owner,id,body FROM suites"):
                    points = json.loads(raw)["points"]
                    self._index_spaces(
                        db, owner, sid, [p["space_id"] for p in points if p.get("space_id")]
                    )
            self._recover(db)

    @staticmethod
    def _recover(db: sqlite3.Connection) -> None:
        # A crash leaves live suites without summaries. Never change their status on GET.
        missing = db.execute(
            "SELECT id FROM suites WHERE id NOT IN (SELECT id FROM suite_history)"
        ).fetchall()
        for (sid,) in missing:
            raw = db.execute("SELECT body FROM suites WHERE id=?", (sid,)).fetchone()[0]
            body = json.loads(raw)
            if body.get("status", "RUNNING") == "RUNNING":
                body["status"] = "INTERRUPTED"
                db.execute(
                    "UPDATE suites SET body=? WHERE id=?",
                    (json.dumps(body, ensure_ascii=False), sid),
                )

    @staticmethod
    def _index_spaces(db: sqlite3.Connection, owner: str, sid: str, ids: list[str]) -> None:
        db.executemany(
            "INSERT OR IGNORE INTO suite_spaces VALUES(?,?,?)",
            ((owner, space_id, sid) for space_id in ids),
        )

    def save(
        self,
        owner: str,
        sid: str,
        body: str,
        child_id: str | None,
        summary: dict[str, Any] | None,
    ) -> None:
        """Commit lifecycle state, child membership and any terminal summary together."""
        with closing(sqlite3.connect(self.path)) as db, db:
            # UPSERT preserves the rowid used to order history pages.
            db.execute(
                "INSERT INTO suites VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (owner, sid, body),
            )
            if child_id is not None:
                self._index_spaces(db, owner, sid, [child_id])
            if summary is not None:
                self._index_spaces(db, owner, sid, summary["space_ids"])
                db.execute(
                    "INSERT OR REPLACE INTO suite_history VALUES(?,?)",
                    (sid, json.dumps(summary)),
                )

    def read(self, sid: str, owner: str | None) -> str | None:
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT body FROM suites WHERE id=? AND (? IS NULL OR owner=?)",
                (sid, owner, owner),
            ).fetchone()
        return row[0] if row else None

    def ids(self, owner: str) -> list[str]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT id FROM suites WHERE owner=? ORDER BY id", (owner,))
            return [row[0] for row in rows]

    def standalone_ids(self, owner: str, ordered: list[str], count: int) -> list[str]:
        """Exclude children on all history pages, stopping at the lookahead row."""
        visible: list[str] = []
        with closing(sqlite3.connect(self.path)) as db:
            for start in range(0, len(ordered), 500):
                batch = ordered[start : start + 500]
                marks = ",".join("?" for _ in batch)
                rows = db.execute(
                    f"SELECT space_id FROM suite_spaces WHERE owner=? AND space_id IN ({marks})",
                    (owner, *batch),
                )
                children = {row[0] for row in rows}
                visible.extend(sid for sid in batch if sid not in children)
                if len(visible) >= count:
                    break
        return visible[:count]

    def backfill(self, sid: str, summary: dict[str, Any]) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO suite_history VALUES(?,?)", (sid, json.dumps(summary))
            )

    def summary(self, owner: str, sid: str) -> dict[str, Any] | None:
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT h.body FROM suite_history h JOIN suites s ON h.id=s.id "
                "WHERE s.id=? AND s.owner=?",
                (sid, owner),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def history(
        self, owner: str, limit: int | None, after: str
    ) -> tuple[list[tuple[str, dict[str, Any] | None]], str | None]:
        sql = (
            "SELECT s.id,h.body FROM suites s LEFT JOIN suite_history h ON s.id=h.id "
            "WHERE s.owner=?"
        )
        args: list[str | int] = [owner]
        with closing(sqlite3.connect(self.path)) as db:
            if limit is None:
                # Preserve the original order for clients without pagination.
                sql += " ORDER BY s.id"
            else:
                if after:
                    cursor = db.execute(
                        "SELECT rowid FROM suites WHERE id=? AND owner=?", (after, owner)
                    ).fetchone()
                    if cursor is None:
                        raise InvalidCursor("Invalid limit or cursor")
                    sql += " AND s.rowid<?"
                    args.append(cursor[0])
                sql += " ORDER BY s.rowid DESC LIMIT ?"
                args.append(limit + 1)
            page = db.execute(sql, args).fetchall()
        next_cursor = None
        if limit is not None and len(page) > limit:
            page.pop()
            next_cursor = page[-1][0]
        return [(sid, json.loads(body) if body else None) for sid, body in page], next_cursor
