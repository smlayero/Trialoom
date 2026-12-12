"""Offline evidence commands must resolve the engine saved with each run."""

import json
import sys
from importlib.resources import files
from pathlib import Path

import pytest

from trialoom import cli
from trialoom.contracts.json import digest
from trialoom.contracts.models import Checkpoint
from trialoom.environment_catalog import EnvironmentDefinition
from trialoom.integrations.runner import evaluate_calendar_agent
from trialoom.rehearsal import record_examples, rehearse
from trialoom.snapshots import load_checkpoint, write_checkpoint


@pytest.fixture
def command(monkeypatch, capsys):
    monkeypatch.setattr(cli, "source_identity", lambda: "test-build")

    def invoke(*args, expected=0):
        monkeypatch.setattr(sys, "argv", ["trialoom", *map(str, args)])
        status = cli.main()
        output = capsys.readouterr()
        assert status == expected, output.err or output.out
        text = output.err or output.out
        if args[0] in {"run", "restore", "reset"}:
            text = text.splitlines()[-1]
        return json.loads(text)

    return invoke


def record_run(root, name, command):
    template = files("trialoom").joinpath("data", "environments", f"{name}.json")
    suite = EnvironmentDefinition.model_validate_json(template.read_bytes())
    definition = suite.test_points[0].definition
    reference = definition.reference_paths or record_examples(definition.scenario)
    scenario = root / f"{name}.json"
    actions = root / f"{name}-actions.json"
    scenario.write_text(definition.scenario.model_dump_json(), encoding="utf-8")
    actions.write_text(json.dumps([a.model_dump() for a in reference.positive]), encoding="utf-8")
    output = root / name
    result = command("run", scenario, "--actions", actions, "--output", output)
    assert result["status"] == "PASS" and result["steps"] == len(reference.positive)
    return output / "run.sqlite3"


@pytest.mark.parametrize("name", ["procurement-approval", "expense-audit"])
def test_record_evidence_roundtrip(tmp_path, command, name):
    database = record_run(tmp_path, name, command)
    report = command("report", database)
    assert report["environment_id"] == "records" and report["status"] == "PASS"
    output = tmp_path / "export"
    assert command("export", database, "--output", output) == report
    assert json.loads((output / "report.json").read_text(encoding="utf-8")) == report
    checkpoint = tmp_path / "checkpoint.json"
    saved = command("snapshot", database, "--output", checkpoint)
    assert saved["step"] == report["steps"]
    restored = command("restore", checkpoint, "--output", tmp_path / "restored")
    assert restored["verification_status"] == "PASS"
    assert restored["origin"]["run_id"] == report["run_id"]
    reset = command("reset", database, "--output", tmp_path / "reset")
    assert reset["steps"] == 0 and reset["verification_status"] == "FAIL"
    replay = command("replay", checkpoint, "--output", tmp_path / "replay")
    assert replay["status"] == "MATCH" and replay["matched_steps"] == report["steps"]
    assert command("report", database) == report


def test_mixed_baseline_resolves_every_scenario(tmp_path, command):
    calendar = Path(__file__).parent / "fixtures/checkpoint-v1.json"
    sources = [calendar]
    for name in ("procurement-approval", "expense-audit"):
        checkpoint = tmp_path / f"{name}-checkpoint.json"
        command("snapshot", record_run(tmp_path, name, command), "--output", checkpoint)
        sources.append(checkpoint)
    bundle = tmp_path / "bundle"
    command(
        "baseline", "create", *sources, "--name", "mixed", "--revision", "1", "--output", bundle
    )
    result = command("baseline", "run", bundle / "baseline.json", "--output", tmp_path / "batch")
    assert result == {"status": "MATCH", "complete": True, "cases": 3, "matched": 3}


@pytest.mark.parametrize("field", ["environment_id", "behavior_version"])
def test_unsupported_engine_never_falls_back_to_calendar(tmp_path, command, field):
    source = load_checkpoint(Path(__file__).parent / "fixtures/checkpoint-v1.json")
    snapshot = source.snapshot
    setattr(snapshot.scenario, field, "unknown")
    snapshot.scenario_digest = digest(snapshot.scenario.model_dump(mode="json"))
    invalid = tmp_path / "unsupported.json"
    write_checkpoint(invalid, Checkpoint.capture(snapshot, source.records))
    for operation in ("restore", "replay"):
        output = tmp_path / operation
        failure = command(operation, invalid, "--output", output, expected=2)
        assert "Unsupported environment or behavior version" in failure["message"]
        assert not output.exists()


@pytest.mark.parametrize("name", ["procurement-approval", "expense-audit"])
async def test_unknown_version_rejected_before_rehearsal_or_agent_execution(tmp_path, name):
    template = files("trialoom").joinpath("data", "environments", f"{name}.json")
    suite = EnvironmentDefinition.model_validate_json(template.read_bytes())
    definition = suite.test_points[0].definition
    scenario = definition.scenario
    scenario.behavior_version = "unknown"
    with pytest.raises(ValueError, match="Unsupported environment or behavior version"):
        await rehearse(definition)

    async def agent(task, tools):
        pytest.fail("incompatible engine must never reach the agent")

    output = tmp_path / "run"
    with pytest.raises(ValueError, match="Unsupported environment or behavior version"):
        await evaluate_calendar_agent(
            agent, scenario, output, task=scenario.task, expected_claim=definition.expected_claim
        )
    assert not output.exists()
