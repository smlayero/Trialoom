import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from trialoom.contracts import RunSnapshot, StepRecord


class ConcurrentWriteError(RuntimeError):
    pass


class SQLiteStore:
    """Connections are short-lived and only used by the owning runtime worker."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        # mode=rw prevents an accidental open from creating a new, empty run.
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            yield connection
        finally:
            connection.close()

    def initialize(self, snapshot: RunSnapshot, records: list[StepRecord] | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation protects an existing run, even if two creators race.
        with self.path.open("xb"):
            pass
        with self._connection() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("PRAGMA user_version=1")
            connection.execute(
                "CREATE TABLE run (id INTEGER PRIMARY KEY CHECK(id=1), "
                "revision INTEGER NOT NULL, snapshot TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE steps (step INTEGER PRIMARY KEY, record TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE reports (id INTEGER PRIMARY KEY, report TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO run VALUES (1, ?, ?)", (snapshot.step, snapshot.model_dump_json())
            )
            connection.executemany(
                "INSERT INTO steps VALUES (?, ?)",
                [(record.step, record.model_dump_json()) for record in records or []],
            )

    def _check_version(self, connection: sqlite3.Connection) -> None:
        if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unsupported run database version")

    def load(self) -> RunSnapshot:
        with self._connection() as connection:
            self._check_version(connection)
            return self._snapshot(connection)

    @staticmethod
    def _snapshot(connection: sqlite3.Connection) -> RunSnapshot:
        row = connection.execute("SELECT revision, snapshot FROM run WHERE id=1").fetchone()
        if row is None:
            raise ValueError("missing run snapshot")
        snapshot = RunSnapshot.model_validate_json(row[1])
        if row[0] != snapshot.step:
            raise ValueError("database revision does not match the snapshot")
        return snapshot

    def commit(self, expected_step: int, snapshot: RunSnapshot, record: StepRecord) -> None:
        if snapshot.step != expected_step + 1 or record.step != snapshot.step:
            raise ValueError("step sequence must advance exactly once")
        with self._connection() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            self._check_version(connection)
            revision = connection.execute("SELECT revision FROM run WHERE id=1").fetchone()[0]
            if revision != expected_step:
                raise ConcurrentWriteError("run changed; use a single host session for each run")
            connection.execute(
                "INSERT INTO steps VALUES (?, ?)", (record.step, record.model_dump_json())
            )
            connection.execute(
                "UPDATE run SET revision=?, snapshot=? WHERE id=1",
                (snapshot.step, snapshot.model_dump_json()),
            )

    def records(self) -> list[StepRecord]:
        with self._connection() as connection:
            self._check_version(connection)
            return self._records(connection)

    @staticmethod
    def _records(connection: sqlite3.Connection) -> list[StepRecord]:
        return [
            StepRecord.model_validate_json(row[0])
            for row in connection.execute("SELECT record FROM steps ORDER BY step")
        ]

    def capture(self) -> tuple[RunSnapshot, list[StepRecord]]:
        with self._connection() as connection, connection:
            connection.execute("BEGIN")
            self._check_version(connection)
            return self._snapshot(connection), self._records(connection)

    def save_report(self, report: str) -> None:
        with self._connection() as connection, connection:
            self._check_version(connection)
            connection.execute("INSERT INTO reports (report) VALUES (?)", (report,))
