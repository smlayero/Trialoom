import json
from pathlib import Path

import pytest

from trialoom.api import Run
from trialoom.contracts import Observation
from trialoom.contracts.json import digest
from trialoom.contracts.models import Checkpoint
from trialoom.regression import builtin_regressions
from trialoom.replay import replay_checkpoint
from trialoom.scenarios import builtin_actions, builtin_scenario
from trialoom.snapshots import load_checkpoint

CASES = [(case, variant) for case in builtin_regressions() for variant in case.variants]


async def capture(tmp_path, environment, name="response-lost", count=None):
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario(name), environment, implementation="source-version"
    ) as run:
        for action in builtin_actions(name)[:count]:
            await run.execute(action)
        return await run.checkpoint()


@pytest.mark.parametrize("case,variant", CASES, ids=[f"{c.scenario}-{v.name}" for c, v in CASES])
async def test_all_standard_paths_replay_including_business_failures(
    tmp_path, environment, case, variant
):
    async with await Run.create(
        tmp_path / "source.db", builtin_scenario(case.scenario), environment
    ) as source:
        for action in variant.actions:
            await source.execute(action)
        saved = await source.checkpoint()
        before = saved.model_dump_json()
        output = tmp_path / "replay"
        result = await replay_checkpoint(saved, output, environment, implementation="new-build")
        assert result.status == "MATCH"
        assert result.first_divergence is None
        assert (
            result.matched_steps
            == result.executed_steps
            == result.expected_steps
            == len(variant.actions)
        )
        assert result.source.run_id != result.replay.run_id
        assert result.replay.implementation == "new-build"
        assert result.source_checkpoint_digest == saved.content_digest
        assert result.source_verification_status == result.replay_verification_status
        if variant.name == "counterexample" and case.scenario != "no-permission":
            assert result.source_verification_status == "FAIL"
        assert saved.model_dump_json() == before
        assert await source.checkpoint() == saved
    restored = load_checkpoint(output / "checkpoint.json")
    assert restored.records == saved.records
    assert load_checkpoint(output / "source-checkpoint.json") == saved
    assert json.loads((output / "replay.json").read_text())["status"] == "MATCH"


@pytest.mark.parametrize("count", [0, 1, 2])
async def test_recorded_prefix_is_replayed_without_finishing_task(tmp_path, environment, count):
    saved = await capture(tmp_path, environment, "version-conflict", count)
    result = await replay_checkpoint(saved, tmp_path / "replay", environment)
    assert result.status == "MATCH"
    assert result.executed_steps == count
    assert result.replay_verification_status == "FAIL"
    snapshot = load_checkpoint(tmp_path / "replay/checkpoint.json").snapshot
    assert snapshot.event_hits == (["attendee-change"] if count == 2 else [])


@pytest.mark.parametrize(
    "kind,expected_path",
    [
        ("public", "/observation/message"),
        ("hidden", "/actual/message"),
        ("state", "/state_after/events/review/title"),
        ("event", "/events"),
    ],
)
async def test_first_drift_is_detected_and_remaining_actions_not_executed(
    tmp_path, environment, kind, expected_path
):
    name = "response-lost" if kind == "hidden" else "version-conflict"
    saved = await capture(tmp_path, environment, name)

    class Changed(type(environment)):
        def transition(self, state, action, context):
            result = super().transition(state, action, context)
            if kind in {"public", "hidden"}:
                result.result.message = "changed response"
            elif kind == "state":
                result.state["events"]["review"]["title"] = "Unexpected"
            elif kind == "event" and "attendees" in action.arguments:
                result.state["events"]["review"]["attendees"] = ["bob"]
            return result

    output = tmp_path / "replay"
    result = await replay_checkpoint(saved, output, Changed(), implementation="changed")
    assert result.status == "DIVERGED"
    first = result.first_divergence
    assert first.scope == "step"
    assert first.step == (2 if kind == "event" else 1)
    assert result.executed_steps == first.step
    assert result.matched_steps == first.step - 1
    assert expected_path in {change.path for change in first.changes}
    assert result.executed_steps < result.expected_steps
    assert (output / "checkpoint.json").is_file()
    assert "首个分歧" in (output / "replay.md").read_text(encoding="utf-8")
    if kind == "hidden":
        actual = load_checkpoint(output / "checkpoint.json").records[0]
        assert actual.observation == saved.records[0].observation
        assert actual.observation.code == "UNKNOWN"


async def test_changed_input_validation_is_compared_during_replay(tmp_path, environment):
    saved = await capture(tmp_path, environment)

    class Changed(type(environment)):
        def prepare(self, state, action, context):
            return Observation(code="INVALID_INPUT", message="new validation")

    result = await replay_checkpoint(saved, tmp_path / "replay", Changed())
    assert result.status == "DIVERGED"
    assert result.executed_steps == 1


async def test_runtime_cache_is_compared_even_if_step_records_match(tmp_path, environment):
    saved = await capture(tmp_path, environment)
    # Structurally consistent but wrong cache: replay must not silently ignore it.
    document = saved.model_dump()
    document["snapshot"]["idempotency"] = {}
    document["content_digest"] = digest(
        {k: v for k, v in document.items() if k != "content_digest"}
    )
    saved = Checkpoint.model_validate(document)
    result = await replay_checkpoint(saved, tmp_path / "replay", environment)
    assert result.status == "DIVERGED"
    assert result.matched_steps == result.expected_steps
    assert result.first_divergence.scope == "runtime"
    assert result.first_divergence.changes[0].path.startswith("/idempotency/")


@pytest.mark.parametrize("same_error", [False, True])
async def test_internal_error_never_counts_as_a_matching_success(tmp_path, environment, same_error):
    class Broken(type(environment)):
        def transition(self, state, action, context):
            raise RuntimeError("host exception")

    saved = await capture(tmp_path, Broken() if same_error else environment)
    result = await replay_checkpoint(saved, tmp_path / "replay", Broken())
    assert result.status == "ERROR"
    assert result.errors
    assert result.executed_steps == 1
    assert result.first_divergence is None if same_error else result.first_divergence is not None
    assert (tmp_path / "replay/steps.jsonl").is_file()
    assert json.loads((tmp_path / "replay/replay.json").read_text())["status"] == "ERROR"


async def test_legacy_checkpoint_replays_without_new_format_fields(tmp_path, environment):
    saved = load_checkpoint(Path(__file__).parent / "fixtures/checkpoint-v1.json")
    result = await replay_checkpoint(saved, tmp_path / "replay", environment)
    assert result.status == "MATCH"
    replayed = load_checkpoint(tmp_path / "replay/checkpoint.json")
    assert replayed.format_version == 1
    assert "events" not in replayed.records[0].model_dump()


@pytest.mark.parametrize("problem", ["digest", "version", "existing"])
async def test_invalid_source_or_existing_output_is_not_overwritten(tmp_path, environment, problem):
    saved = await capture(tmp_path, environment)
    output = tmp_path / "replay"
    if problem == "digest":
        saved.snapshot.state["events"].clear()
    elif problem == "version":

        class Incompatible(type(environment)):
            behavior_version = "incompatible"

        environment = Incompatible()
    else:
        output.mkdir()
        (output / "keep.txt").write_text("keep")
    with pytest.raises((ValueError, FileExistsError)):
        await replay_checkpoint(saved, output, environment)
    if problem == "existing":
        assert list(output.iterdir()) == [output / "keep.txt"]
        assert (output / "keep.txt").read_text() == "keep"
    else:
        assert not output.exists()
