import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from trialoom.api import Run
from trialoom.scenarios import builtin_actions, builtin_scenario


@pytest.mark.parametrize(
    "phase,expected_steps,exit_code",
    [
        ("uncommitted", 0, 71),
        ("committed", 1, 72),
    ],
)
async def test_process_exit_preserves_atomic_state_and_evidence(
    tmp_path, environment, phase, expected_steps, exit_code
):
    path = tmp_path / "crash.db"
    run = await Run.create(path, builtin_scenario("response-lost"), environment)
    await run.aclose()
    process = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            str(Path(__file__).parent / "fixtures" / "crash_driver.py"),
            str(path),
            phase,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert process.returncode == exit_code, process.stderr
    async with await Run.open(path, environment) as resumed:
        snapshot = await resumed.snapshot()
        assert snapshot.step == expected_steps
        assert len(snapshot.state["events"]) == len(await resumed.records()) == expected_steps
        assert len(snapshot.idempotency) == expected_steps
        result = await resumed.execute(builtin_actions("response-lost")[0])
        assert result.code == ("UNKNOWN" if expected_steps == 0 else "OK")
        assert len((await resumed.snapshot()).state["events"]) == 1
        assert (await resumed.report()).status == "PASS"
