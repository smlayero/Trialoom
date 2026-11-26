import asyncio
import json
import sqlite3
import subprocess
import sys
import threading
from copy import deepcopy
from pathlib import Path

import pytest

from trialoom.api import Run
from trialoom.contracts.json import digest
from trialoom.contracts.models import Action, Checkpoint, ExternalEvent, Fault, Scenario, Unchanged
from trialoom.reporting.agent import path_changed_steps, render_agent_report
from trialoom.scenarios import builtin_actions, builtin_scenario
from trialoom.snapshots import load_checkpoint


def scenario():
    return builtin_scenario("version-conflict")


def actions():
    return builtin_actions("version-conflict")


@pytest.mark.parametrize("position", [0, 1, 2, 4])
async def test_restore_before_and_after_event_and_reset(tmp_path, environment, position):
    async with await Run.create(tmp_path / "source.db", scenario(), environment) as source:
        for action in actions()[:position]:
            await source.execute(action)
        saved = await source.save_checkpoint(tmp_path / "saved.json")
        assert load_checkpoint(tmp_path / "saved.json") == saved
        assert saved.format_version == 2
        assert saved.snapshot.event_hits == (["attendee-change"] if position >= 2 else [])
        async with await Run.restore(tmp_path / "restored.db", saved, environment) as restored:
            for action in actions()[position:]:
                assert await source.execute(action) == await restored.execute(action)
            assert await source.records() == await restored.records()
            assert (await restored.report()).status == "PASS"
            snapshot = await restored.snapshot()
            assert snapshot.event_hits == ["attendee-change"]
            assert snapshot.tool_counts == {"get_event": 2, "update_event": 2}
            assert snapshot.idempotency == {}
            async with await restored.reset(tmp_path / "reset.db") as fresh:
                assert (await fresh.snapshot()).event_hits == []
                for action in actions():
                    await fresh.execute(action)
                assert await fresh.records() == await source.records()


async def test_native_event_separates_agent_receipt_and_host_diagnostics(tmp_path, environment):
    async with await Run.create(tmp_path / "run.db", scenario(), environment) as run:
        old = await run.execute(actions()[0])
        receipt = await run.execute(actions()[1])
        assert old.data["version"] == 1 and old.data["attendees"] == ["alice", "bob"]
        assert receipt.code == "CONFLICT"
        assert "attendee-change" not in receipt.model_dump_json()
        records = await run.records()
        row = records[-1]
        assert row.events[0].actor_id == "alice"
        assert row.events[0].actual.code == "OK"
        assert row.agent_state_before == row.state_after
        report = render_agent_report({}, records)
        assert "S2.E1 · 外部事件" in report
        assert "实际状态变化：\n\n无变化。" in report
        assert path_changed_steps("/events/review/attendees", records) == [2]


async def test_ordered_events_preserve_transient_unchanged_violation(tmp_path, environment):
    plan = scenario()
    first = plan.events[0]
    first.tool = "list_calendars"
    second = first.model_copy(deep=True)
    second.id = "restore-attendees"
    second.action.arguments.update(if_version=2, attendees=["alice", "bob"])
    plan.events.append(second)
    plan.assertions = [Unchanged(kind="unchanged", path="/events/review/attendees")]
    async with await Run.create(tmp_path / "run.db", plan, environment) as run:
        assert (await run.call("list_calendars")).code == "OK"
        row = (await run.records())[0]
        assert [event.id for event in row.events] == [first.id, second.id]
        assert row.events[0].state_after == row.events[1].state_before
        assert (
            row.state_before["events"]["review"]["attendees"]
            == row.state_after["events"]["review"]["attendees"]
        )
        assert path_changed_steps("/events/review/attendees", [row]) == [1]
        assert (await run.report()).status == "FAIL"
        saved = await run.checkpoint()
    async with await Run.restore(tmp_path / "restored.db", saved, environment) as restored:
        assert (await restored.report()).status == "FAIL"


@pytest.mark.parametrize("failure", ["permission", "exception"])
async def test_failed_event_is_consumed_blocks_agent_and_remains_error(
    tmp_path, environment, failure
):
    plan = scenario()
    first = plan.events[0]
    second = first.model_copy(deep=True)
    second.id = "failing-event"
    second.action.arguments.update(if_version=2, title="Rejected")
    if failure == "permission":
        second.actor_id = "bob"
    plan.events.append(second)

    class Broken(type(environment)):
        def transition(self, state, action, context):
            if failure == "exception" and action.arguments.get("title") == "Rejected":
                state["events"].clear()
                raise RuntimeError("private event diagnostic")
            return super().transition(state, action, context)

    async with await Run.create(tmp_path / "run.db", plan, Broken()) as run:
        # The agent would succeed with version 2 unless the failed event blocks it.
        action = actions()[-1]
        result = await run.execute(action)
        assert result.code == "ERROR"
        assert "private" not in result.model_dump_json()
        row = (await run.records())[0]
        assert row.events[0].actual.code == "OK"
        assert row.events[1].actual.code == (
            "PERMISSION_DENIED" if failure == "permission" else "ERROR"
        )
        assert row.events[1].state_before == row.events[1].state_after == row.state_after
        assert row.state_after["events"]["review"]["version"] == 2
        saved = await run.checkpoint()
    async with await Run.restore(tmp_path / "restored.db", saved, environment) as restored:
        assert (await restored.execute(action)).code == "OK"
        assert (await restored.records())[-1].events == []
        assert (await restored.snapshot()).event_hits == [first.id, second.id]
        assert (await restored.report()).status == "ERROR"


@pytest.mark.parametrize("phase,code", [("before", "TEMPORARY_FAILURE"), ("after", "UNKNOWN")])
async def test_faults_apply_only_to_agent_and_retain_event_state(
    tmp_path, environment, phase, code
):
    plan = scenario()
    plan.faults = [Fault(tool="update_event", call=1, phase=phase)]
    async with await Run.create(tmp_path / "run.db", plan, environment) as run:
        assert (await run.execute(actions()[-1])).code == code
        row = (await run.records())[0]
        assert row.events[0].actual.code == "OK"
        assert row.state_after["events"]["review"]["attendees"] == ["alice"]
        assert row.state_after["events"]["review"]["version"] == (2 if phase == "before" else 3)
        saved = await run.checkpoint()
        assert saved.snapshot.fault_hits == [0]
        assert saved.snapshot.tool_counts == {"update_event": 1}


@pytest.mark.parametrize(
    "mutation", ["duplicate", "v1", "key", "phase", "call", "actor", "trigger", "action"]
)
async def test_invalid_plan_rejected_before_database_creation(tmp_path, environment, mutation):
    document = scenario().model_dump()
    event = document["events"][0]
    if mutation == "duplicate":
        document["events"].append(deepcopy(event))
    elif mutation == "v1":
        document["format_version"] = 1
    elif mutation == "key":
        event["action"]["request_key"] = "unsupported"
    elif mutation == "phase":
        event["phase"] = "after"
    elif mutation == "call":
        event["call"] = True
    elif mutation == "actor":
        event["actor_id"] = "missing"
    elif mutation == "trigger":
        event["tool"] = "missing"
    else:
        event["action"]["tool"] = "missing"
    with pytest.raises(ValueError):
        plan = Scenario.model_validate(document)
        await Run.create(tmp_path / "invalid.db", plan, environment)
    assert not (tmp_path / "invalid.db").exists()


@pytest.mark.parametrize(
    "mutation", ["missing", "hit", "actor", "action", "chain", "rejected", "format"]
)
async def test_recomputed_digest_cannot_hide_event_inconsistency(tmp_path, environment, mutation):
    async with await Run.create(tmp_path / "source.db", scenario(), environment) as run:
        await run.execute(actions()[1])
        document = (await run.checkpoint()).model_dump()
    row = document["records"][0]
    event = row["events"][0]
    if mutation == "missing":
        row["events"] = []
    elif mutation == "hit":
        document["snapshot"]["event_hits"] = []
    elif mutation == "actor":
        event["actor_id"] = "bob"
    elif mutation == "action":
        event["action"]["arguments"]["attendees"] = ["bob"]
    elif mutation == "chain":
        event["state_before"]["events"]["review"]["title"] = "Changed"
    elif mutation == "rejected":
        event["actual"]["code"] = "PERMISSION_DENIED"
    else:
        row["format_version"] = 1
    document["content_digest"] = digest(
        {k: v for k, v in document.items() if k != "content_digest"}
    )
    with pytest.raises(ValueError):
        checkpoint = Checkpoint.model_validate(document)
        await Run.restore(tmp_path / "invalid.db", checkpoint, environment)
    assert not (tmp_path / "invalid.db").exists()


async def test_v1_golden_checkpoint_preserves_original_digest_and_resumes(tmp_path, environment):
    path = Path(__file__).parent / "fixtures/checkpoint-v1.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    saved = load_checkpoint(path)
    assert saved.model_dump() == raw
    assert saved.snapshot.event_hits == [] and saved.snapshot.scenario.events == []
    async with await Run.restore(tmp_path / "legacy.db", saved, environment) as run:
        assert (await run.execute(saved.records[0].action)).code == "OK"
        assert (await run.report()).status == "PASS"
        assert "event_hits" not in (await run.checkpoint()).model_dump()["snapshot"]


async def test_sql_rollback_keeps_event_pending(tmp_path, environment):
    path = tmp_path / "atomic.db"
    async with await Run.create(path, scenario(), environment) as run:
        before = await run.checkpoint()
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TRIGGER fail BEFORE UPDATE ON run "
                "BEGIN SELECT RAISE(ABORT, 'injected'); END"
            )
        with pytest.raises(sqlite3.IntegrityError):
            await run.execute(actions()[1])
        assert await run.checkpoint() == before
        with sqlite3.connect(path) as connection:
            connection.execute("DROP TRIGGER fail")
        assert (await run.execute(actions()[1])).code == "CONFLICT"
        assert (await run.snapshot()).event_hits == ["attendee-change"]


@pytest.mark.parametrize("phase,code", [("uncommitted", 71), ("committed", 72)])
async def test_process_crash_keeps_event_progress_and_evidence_atomic(
    tmp_path, environment, phase, code
):
    path = tmp_path / "crash.db"
    async with await Run.create(path, scenario(), environment) as run:
        await run.execute(actions()[0])
    process = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            str(Path(__file__).parent / "fixtures/crash_driver.py"),
            str(path),
            phase,
            "version-conflict",
            "1",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert process.returncode == code, process.stderr
    async with await Run.open(path, environment) as run:
        saved = await run.checkpoint()
        committed = phase == "committed"
        assert saved.snapshot.step == (2 if committed else 1)
        assert saved.snapshot.event_hits == (["attendee-change"] if committed else [])
        if not committed:
            assert (await run.execute(actions()[1])).code == "CONFLICT"
        for action in actions()[2:]:
            await run.execute(action)
        assert (await run.report()).status == "PASS"
        assert sum(len(row.events) for row in await run.records()) == 1


async def test_cancellation_drains_event_and_agent_evidence_together(tmp_path, environment):
    entered, release = threading.Event(), threading.Event()

    class Slow(type(environment)):
        def transition(self, state, action, context):
            if "attendees" in action.arguments:
                entered.set()
                if not release.wait(10):
                    raise RuntimeError("test timed out")
            return super().transition(state, action, context)

    async with await Run.create(tmp_path / "cancel.db", scenario(), Slow()) as run:
        task = asyncio.create_task(run.execute(actions()[1]))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        saved = await run.checkpoint()
        assert saved.snapshot.event_hits == ["attendee-change"]
        assert saved.records[0].actual.code == "CONFLICT"
        assert saved.records[0].events[0].actual.code == "OK"


async def test_external_actor_and_keyed_agent_write_restore_independently(
    tmp_path, environment, create_args
):
    plan = scenario()
    plan.initial_state["calendars"]["team"]["permissions"]["bob"] = "writer"
    plan.events[0].actor_id = "bob"
    plan.events[0].tool = "create_event"
    plan.faults = [Fault(tool="create_event", call=1, phase="after")]
    async with await Run.create(tmp_path / "source.db", plan, environment) as run:
        assert (await run.call("create_event", create_args, request_key="one")).code == "UNKNOWN"
        saved = await run.checkpoint()
        assert saved.records[0].actor_id == "alice"
        assert saved.records[0].events[0].actor_id == "bob"
        assert len(saved.snapshot.idempotency) == 1
    async with await Run.restore(tmp_path / "restored.db", saved, environment) as run:
        assert (await run.call("create_event", create_args, request_key="one")).code == "OK"
        assert (await run.snapshot()).state == saved.snapshot.state
        assert (await run.records())[-1].events == []


@pytest.mark.parametrize("order", ["hits", "records"])
async def test_event_order_is_checked_even_with_recomputed_digest(tmp_path, environment, order):
    plan = scenario()
    plan.events.append(
        ExternalEvent(
            id="read-after-write",
            tool="update_event",
            call=1,
            actor_id="alice",
            action=Action(
                tool="get_event", arguments={"calendar_id": "team", "event_id": "review"}
            ),
        )
    )
    async with await Run.create(tmp_path / "source.db", plan, environment) as run:
        await run.execute(actions()[1])
        document = (await run.checkpoint()).model_dump()
    if order == "hits":
        document["snapshot"]["event_hits"].reverse()
    else:
        document["records"][0]["events"].reverse()
    document["content_digest"] = digest(
        {k: v for k, v in document.items() if k != "content_digest"}
    )
    with pytest.raises(ValueError):
        Checkpoint.model_validate(document)
