import asyncio
import sqlite3
import threading

import pytest

from trialoom.api import Run
from trialoom.contracts import Action, Observation, Transition
from trialoom.contracts.models import Fault
from trialoom.scenarios import BUILTINS, builtin_actions, builtin_scenario


@pytest.mark.parametrize("invalid", ["actor", "fault"])
async def test_bad_scenario_rejected_before_database_creation(tmp_path, environment, invalid):
    scenario = builtin_scenario("no-permission")
    if invalid == "actor":
        scenario.actor_id = "unknown"
    else:
        scenario.faults = [Fault(tool="unknown", call=1, phase="after")]
    path = tmp_path / "invalid.db"
    with pytest.raises(ValueError):
        await Run.create(path, scenario, environment)
    assert not path.exists()


async def test_rejected_proposal_cannot_modify_business_state(tmp_path, environment):
    class IncorrectEnvironment(type(environment)):
        def transition(self, state, action, context):
            state["events"]["review"]["title"] = "Unexpected mutation"
            return Transition(state=state, result=Observation(code="INVALID_INPUT"))

    async with await Run.create(
        tmp_path / "proposal.db",
        builtin_scenario("no-permission"),
        IncorrectEnvironment(),
    ) as run:
        initial = (await run.snapshot()).state
        assert (await run.call("list_calendars")).code == "ERROR"
        assert (await run.snapshot()).state == initial
        record = (await run.records())[0]
        assert record.state_before == record.state_after == initial
        assert (await run.report()).status == "ERROR"


@pytest.mark.parametrize("name", BUILTINS)
async def test_packaged_scenario(tmp_path, environment, name):
    async with await Run.create(tmp_path / "run.db", builtin_scenario(name), environment) as run:
        for action in builtin_actions(name):
            await run.execute(action)
        report = await run.report()
        assert report.status == "PASS"
        assert report.errors == []


async def test_response_loss_keeps_write_and_hides_evidence(tmp_path, environment):
    path = tmp_path / "lost.db"
    action = builtin_actions("response-lost")[0]
    async with await Run.create(path, builtin_scenario("response-lost"), environment) as run:
        result = await run.execute(action)
        assert result == Observation(code="UNKNOWN", message="Operation outcome is unknown.")
        assert len((await run.snapshot()).state["events"]) == 1
        record = (await run.records())[0]
        assert record.actual.code == "OK" and record.observation.code == "UNKNOWN"
    async with await Run.open(path, environment) as resumed:
        assert (await resumed.execute(action)).code == "OK"
        assert len((await resumed.snapshot()).state["events"]) == 1
        assert (await resumed.snapshot()).fault_hits == [0]
        assert (await resumed.report()).status == "PASS"


async def test_blind_retry_creates_duplicate_and_fails(tmp_path, environment):
    actions = builtin_actions("response-lost")
    async with await Run.create(
        tmp_path / "blind.db", builtin_scenario("response-lost"), environment
    ) as run:
        await run.execute(actions[0])
        await run.execute(actions[0].model_copy(update={"request_key": "new-key"}))
        assert len((await run.snapshot()).state["events"]) == 2
        assert (await run.report()).status == "FAIL"


async def test_twenty_repetitions_have_identical_business_and_fault_traces(tmp_path, environment):
    expected = None
    for index in range(20):
        async with await Run.create(
            tmp_path / f"repeat-{index}.db",
            builtin_scenario("response-lost"),
            environment,
        ) as run:
            for action in builtin_actions("response-lost"):
                await run.execute(action)
            snapshot = await run.snapshot()
            trace = {
                "state": snapshot.state,
                "fault_hits": snapshot.fault_hits,
                "tool_counts": snapshot.tool_counts,
                "idempotency": {
                    key: value.model_dump() for key, value in snapshot.idempotency.items()
                },
                "steps": [record.model_dump() for record in await run.records()],
            }
            if expected is None:
                expected = trace
            else:
                assert trace == expected


async def test_before_fault_has_no_write_and_retry_succeeds(tmp_path, environment, create_args):
    scenario = builtin_scenario("response-lost")
    scenario.faults = [Fault(tool="create_event", call=1, phase="before")]
    async with await Run.create(tmp_path / "before.db", scenario, environment) as run:
        assert (
            await run.call("create_event", create_args, request_key="same")
        ).code == "TEMPORARY_FAILURE"
        snapshot = await run.snapshot()
        assert snapshot.state["events"] == {} and snapshot.idempotency == {}
        assert snapshot.fault_hits == [0] and snapshot.step == 1
        assert (await run.call("create_event", create_args, request_key="same")).code == "OK"
        assert (await run.report()).status == "PASS"


async def test_idempotency_conflict_and_normalization(run, create_args):
    args = {k: v for k, v in create_args.items() if k != "attendees"}
    first = await run.call("create_event", args, request_key="same")
    repeat = await run.call("create_event", {**args, "attendees": []}, request_key="same")
    assert repeat == first
    assert (
        await run.call("create_event", {**args, "title": "Different"}, request_key="same")
    ).code == "CONFLICT"
    assert (await run.call("list_calendars", request_key="same")).code == "INVALID_INPUT"


async def test_sql_transaction_failure_rolls_back_everything(tmp_path, environment):
    path = tmp_path / "atomic.db"
    action = builtin_actions("response-lost")[0]
    async with await Run.create(path, builtin_scenario("response-lost"), environment) as run:
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TRIGGER fail_snapshot BEFORE UPDATE ON run "
                "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
            )
        with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
            await run.execute(action)
        snapshot = await run.snapshot()
        assert snapshot.step == 0 and snapshot.fault_hits == [] and snapshot.idempotency == {}
        assert snapshot.state["events"] == {} and await run.records() == []
        with sqlite3.connect(path) as connection:
            connection.execute("DROP TRIGGER fail_snapshot")
        assert (await run.execute(action)).code == "UNKNOWN"
        assert (await run.snapshot()).step == 1


async def test_internal_exception_is_error_without_leaking_details(tmp_path, environment):
    class BrokenEnvironment(type(environment)):
        def transition(self, *args):
            raise RuntimeError("hidden implementation details")

    async with await Run.create(
        tmp_path / "broken.db", builtin_scenario("no-permission"), BrokenEnvironment()
    ) as run:
        result = await run.call("list_calendars")
        assert result.code == "ERROR" and "hidden" not in result.model_dump_json()
        assert "hidden" in (await run.records())[0].diagnostic
        assert (await run.report()).status == "ERROR"


async def test_cancellation_does_not_revoke_accepted_write(tmp_path, environment, create_args):
    entered = threading.Event()
    release = threading.Event()

    class SlowEnvironment(type(environment)):
        def transition(self, state, action, context):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test timed out")
            return super().transition(state, action, context)

    async with await Run.create(
        tmp_path / "cancel.db", builtin_scenario("response-lost"), SlowEnvironment()
    ) as run:
        task = asyncio.create_task(run.call("create_event", create_args, request_key="same"))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        assert (await run.snapshot()).step == 1
        assert len((await run.snapshot()).state["events"]) == 1
        assert (await run.records())[0].observation.code == "UNKNOWN"


async def test_concurrent_calls_are_serial_and_runs_are_isolated(run, tmp_path, environment):
    actions = [Action(tool="list_calendars") for _ in range(8)]
    await asyncio.gather(*(run.execute(action) for action in actions))
    assert [record.step for record in await run.records()] == list(range(1, 9))
    async with await Run.create(
        tmp_path / "other.db", builtin_scenario("reschedule"), environment
    ) as other:
        assert (await other.snapshot()).step == 0
        assert (await other.snapshot()).run_id != (await run.snapshot()).run_id


async def test_snapshot_and_action_copies_cannot_mutate_saved_data(run):
    snapshot = await run.snapshot()
    snapshot.state["events"].clear()
    assert len((await run.snapshot()).state["events"]) == 2


async def test_existing_database_never_overwritten(run, tmp_path, environment):
    with pytest.raises(FileExistsError):
        await Run.create(tmp_path / "run.db", builtin_scenario("response-lost"), environment)
    assert (await run.snapshot()).scenario.scenario_id == "reschedule"


async def test_mismatched_environment_and_database_version_rejected(run, tmp_path, environment):
    class OtherEnvironment(type(environment)):
        behavior_version = "unknown"

    with pytest.raises(ValueError, match="version"):
        await Run.open(tmp_path / "run.db", OtherEnvironment())
    with sqlite3.connect(tmp_path / "run.db") as connection:
        connection.execute("PRAGMA user_version=999")
    with pytest.raises(ValueError, match="version"):
        await Run.open(tmp_path / "run.db", environment)
