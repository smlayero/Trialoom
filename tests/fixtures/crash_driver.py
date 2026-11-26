"""Deliberately terminate a child process around the real SQLite commit boundary."""

import asyncio
import os
import sqlite3
import sys
from pathlib import Path

from trialoom.api import Run
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.scenarios import builtin_actions
from trialoom.storage.sqlite import SQLiteStore


async def main():
    path = Path(sys.argv[1])
    phase = sys.argv[2]
    store = SQLiteStore(path)
    original = store.commit

    def crash(expected_step, snapshot, record):
        if phase == "uncommitted":
            connection = sqlite3.connect(path)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE run SET revision=?, snapshot=? WHERE id=1",
                (snapshot.step, snapshot.model_dump_json()),
            )
            connection.execute(
                "INSERT INTO steps VALUES (?, ?)", (record.step, record.model_dump_json())
            )
            os._exit(71)
        original(expected_step, snapshot, record)
        os._exit(72)

    store.commit = crash
    async with Run(store, CalendarEnvironment()) as run:
        scenario = sys.argv[3] if len(sys.argv) > 3 else "response-lost"
        index = int(sys.argv[4]) if len(sys.argv) > 4 else 0
        await run.execute(builtin_actions(scenario)[index])


asyncio.run(main())
