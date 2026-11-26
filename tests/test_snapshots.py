import json
import sqlite3

import pytest

from trialoom.api import Run
from trialoom.contracts.json import digest
from trialoom.contracts.models import Checkpoint, Fault, Unchanged
from trialoom.scenarios import builtin_actions, builtin_scenario
from trialoom.snapshots import load_checkpoint, write_checkpoint


def normalized(snapshot):
    return snapshot.model_dump(exclude={"run_id", "origin", "implementation", "package_version"})


async def test_checkpoint_roundtrip_preserves_unknown_result_and_retry_position(
    tmp_path, environment
):
    source_path = tmp_path / "source.db"
    actions = builtin_actions("response-lost")
    async with await Run.create(
        source_path, builtin_scenario("response-lost"), environment
    ) as source:
        assert (await source.execute(actions[0])).code == "UNKNOWN"
        saved = await source.save_checkpoint(tmp_path / "checkpoint.json")
        assert load_checkpoint(tmp_path / "checkpoint.json") == saved
        assert saved.snapshot.step == 1 and saved.snapshot.fault_hits == [0]
        assert saved.records[0].observation.code == "UNKNOWN"
        assert saved.records[0].actual.code == "OK"
        async with await Run.restore(tmp_path / "restored.db", saved, environment) as restored:
            snapshot = await restored.snapshot()
            assert normalized(snapshot) == normalized(saved.snapshot)
            assert snapshot.run_id != saved.snapshot.run_id
            assert snapshot.origin.operation == "restore"
            assert snapshot.origin.run_id == saved.snapshot.run_id
            assert snapshot.origin.checkpoint_digest == saved.content_digest
            for action in actions[1:]:
                assert await restored.execute(action) == await source.execute(action)
            assert normalized(await restored.snapshot()) == normalized(await source.snapshot())
            assert await restored.records() == await source.records()
            assert (await restored.report()).status == "PASS"
            assert (await restored.report()).origin == snapshot.origin


async def test_reset_is_a_new_run_with_all_runtime_state_cleared(tmp_path, environment):
    actions = builtin_actions("response-lost")
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario("response-lost"), environment
    ) as source:
        for action in actions:
            await source.execute(action)
        before = await source.checkpoint()
        async with await source.reset(tmp_path / "reset.db") as fresh:
            snapshot = await fresh.snapshot()
            assert snapshot.run_id != before.snapshot.run_id
            assert snapshot.origin.operation == "reset" and snapshot.origin.step == 3
            assert snapshot.step == 0 and snapshot.tool_counts == {}
            assert snapshot.fault_hits == [] and snapshot.idempotency == {}
            assert snapshot.state == before.snapshot.scenario.initial_state
            assert await fresh.records() == []
            assert (await fresh.execute(actions[0])).code == "UNKNOWN"
            assert (await fresh.snapshot()).state["next_event_id"] == 2
        assert await source.checkpoint() == before


async def test_restored_evidence_preserves_transient_forbidden_changes(tmp_path, environment):
    scenario = builtin_scenario("reschedule")
    scenario.assertions = [Unchanged(kind="unchanged", path="/events/protected/title")]
    async with await Run.create(tmp_path / "source.db", scenario, environment) as source:
        ref = {"calendar_id": "team", "event_id": "protected"}
        await source.call("update_event", {**ref, "if_version": 1, "title": "Changed"})
        await source.call("update_event", {**ref, "if_version": 2, "title": "Lunch"})
        checkpoint = await source.checkpoint()
        assert (await source.report()).status == "FAIL"
    async with await Run.restore(tmp_path / "restored.db", checkpoint, environment) as restored:
        assert (await restored.report()).status == "FAIL"
        assert len(await restored.records()) == 2


async def test_untouched_checkpoint_restores_and_retains_original_scenario(tmp_path, environment):
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario("reschedule"), environment
    ) as source:
        checkpoint = await source.checkpoint()
    async with await Run.restore(tmp_path / "restored.db", checkpoint, environment) as restored:
        assert (await restored.snapshot()).step == 0
        for action in builtin_actions("reschedule"):
            await restored.execute(action)
        assert (await restored.report()).status == "PASS"


async def test_snapshot_and_reset_never_overwrite_source_or_existing_files(tmp_path, environment):
    path = tmp_path / "source.db"
    async with await Run.create(path, builtin_scenario("reschedule"), environment) as source:
        before = await source.checkpoint()
        checkpoint_path = tmp_path / "checkpoint.json"
        await source.save_checkpoint(checkpoint_path)
        contents = checkpoint_path.read_bytes()
        with pytest.raises(FileExistsError):
            await source.save_checkpoint(checkpoint_path)
        with pytest.raises(FileExistsError):
            await source.reset(path)
        with pytest.raises(FileExistsError):
            await Run.restore(path, before, environment)
        assert await source.checkpoint() == before
        assert checkpoint_path.read_bytes() == contents


@pytest.mark.parametrize("field", ["state", "counts", "faults", "records", "scenario", "format"])
async def test_modified_checkpoint_fails_before_creating_database(tmp_path, environment, field):
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario("response-lost"), environment
    ) as source:
        await source.execute(builtin_actions("response-lost")[0])
        document = (await source.checkpoint()).model_dump(mode="json")
    if field == "state":
        document["snapshot"]["state"]["events"].clear()
    elif field == "counts":
        document["snapshot"]["tool_counts"]["create_event"] += 1
    elif field == "faults":
        document["snapshot"]["fault_hits"].clear()
    elif field == "records":
        document["records"].clear()
    elif field == "scenario":
        document["snapshot"]["scenario"]["task"] = "Changed"
    else:
        document["format_version"] = 99
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError):
        checkpoint = load_checkpoint(path)
        await Run.restore(tmp_path / "invalid.db", checkpoint, environment)
    assert not (tmp_path / "invalid.db").exists()


@pytest.mark.parametrize("field", ["chain", "actor", "counts", "faults", "sequence", "cache"])
async def test_recomputed_digest_does_not_bypass_consistency_checks(tmp_path, environment, field):
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario("response-lost"), environment
    ) as source:
        await source.execute(builtin_actions("response-lost")[0])
        document = (await source.checkpoint()).model_dump(mode="json")
    if field == "chain":
        document["records"][0]["state_before"]["next_event_id"] = 5
    elif field == "actor":
        document["records"][0]["actor_id"] = "bob"
    elif field == "counts":
        document["snapshot"]["tool_counts"]["create_event"] = 5
    elif field == "faults":
        document["snapshot"]["fault_hits"] = []
    elif field == "sequence":
        document["records"][0]["step"] = 2
    else:
        document["snapshot"]["idempotency"].clear()
    document["content_digest"] = digest(
        {k: v for k, v in document.items() if k != "content_digest"}
    )
    with pytest.raises(ValueError):
        checkpoint = Checkpoint.model_validate(document)
        await Run.restore(tmp_path / "invalid.db", checkpoint, environment)
    assert not (tmp_path / "invalid.db").exists()


async def test_malformed_or_truncated_json_is_rejected(tmp_path, environment):
    path = tmp_path / "broken.json"
    path.write_text('{"format_version": 1, "snapshot":', encoding="utf-8")
    with pytest.raises(ValueError):
        load_checkpoint(path)


async def test_capture_and_report_reject_incomplete_evidence(tmp_path, environment):
    path = tmp_path / "source.db"
    async with await Run.create(path, builtin_scenario("reschedule"), environment) as source:
        await source.execute(builtin_actions("reschedule")[0])
        with sqlite3.connect(path) as connection:
            connection.execute("DELETE FROM steps")
        with pytest.raises(ValueError, match="incomplete"):
            await source.save_checkpoint(tmp_path / "incomplete.json")
        assert not (tmp_path / "incomplete.json").exists()
        assert (await source.report()).status == "ERROR"


async def test_mutating_returned_checkpoint_does_not_modify_source(tmp_path, environment):
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario("response-lost"), environment
    ) as source:
        original = await source.checkpoint()
        changed = original.model_copy(deep=True)
        changed.snapshot.state["next_event_id"] = 500
        with pytest.raises(ValueError):
            write_checkpoint(tmp_path / "changed.json", changed)
        assert await source.checkpoint() == original


async def test_pending_faults_resume_at_the_same_future_calls(tmp_path, environment, create_args):
    scenario = builtin_scenario("response-lost")
    scenario.faults = [
        Fault(tool="create_event", call=2, phase="before"),
        Fault(tool="create_event", call=3, phase="after"),
    ]
    async with await Run.create(tmp_path / "source.db", scenario, environment) as source:
        await source.call("create_event", create_args, request_key="first")
        checkpoint = await source.checkpoint()
        async with await Run.restore(tmp_path / "restored.db", checkpoint, environment) as restored:
            for code in ("TEMPORARY_FAILURE", "UNKNOWN", "OK"):
                actual = await source.call("create_event", create_args, request_key="next")
                continued = await restored.call("create_event", create_args, request_key="next")
                assert actual == continued and actual.code == code
            assert normalized(await restored.snapshot()) == normalized(await source.snapshot())
            assert (await restored.snapshot()).fault_hits == [0, 1]
            assert len((await restored.snapshot()).state["events"]) == 2


async def test_restore_rejects_mismatched_behavior_version_before_creating_db(
    tmp_path, environment
):
    async with await Run.create(
        tmp_path / "source.db",
        builtin_scenario("reschedule"),
        environment,
    ) as source:
        checkpoint = await source.checkpoint()

    class OtherEnvironment(type(environment)):
        behavior_version = "different"

    with pytest.raises(ValueError, match="version"):
        await Run.restore(tmp_path / "wrong.db", checkpoint, OtherEnvironment())
    assert not (tmp_path / "wrong.db").exists()
