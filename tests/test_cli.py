import json
import subprocess
import sys

import pytest

from trialoom import __version__


def invoke(*args):
    return subprocess.run(
        [sys.executable, "-m", "trialoom", *map(str, args)],
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_flag_requires_no_subcommand(flag):
    result = invoke(flag)
    assert result.returncode == 0
    assert result.stdout.strip() == f"trialoom {__version__}"
    assert not result.stderr


def test_custom_scenario_authoring_end_to_end(tmp_path):
    project = tmp_path / "my scenario"
    created = invoke(
        "scenario",
        "init",
        "--template",
        "version-conflict",
        "--id",
        "custom",
        "--output",
        project,
    )
    assert created.returncode == 0, created.stderr
    scenario = project / "scenario.json"
    actions = project / "actions.json"
    valid = invoke("scenario", "validate", scenario, "--actions", actions)
    assert valid.returncode == 0, valid.stderr
    assert json.loads(valid.stdout)["status"] == "VALID"
    run = invoke("run", scenario, "--actions", actions, "--output", tmp_path / "run")
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.splitlines()[-1])["status"] == "PASS"
    assert invoke("scenario", "init", "--id", "overwrite", "--output", project).returncode == 2
    schema = invoke("scenario", "schema")
    assert schema.returncode == 0
    assert "initial_state" in json.loads(schema.stdout)["properties"]
    scenario.write_text('{"task":', encoding="utf-8")
    invalid = invoke("scenario", "validate", scenario)
    assert invalid.returncode == 2
    assert json.loads(invalid.stdout)["status"] == "INVALID"


def test_static_valid_does_not_mean_task_passes(tmp_path):
    from trialoom.scenarios.authoring import create_scenario_project

    project = tmp_path / "project"
    create_scenario_project("reschedule", project, scenario_id="unfulfilled")
    actions = project / "actions.json"
    actions.write_text("[]", encoding="utf-8")
    assert (
        invoke("scenario", "validate", project / "scenario.json", "--actions", actions).returncode
        == 0
    )
    run = invoke(
        "run", project / "scenario.json", "--actions", actions, "--output", tmp_path / "run"
    )
    assert run.returncode == 1
    assert json.loads(run.stdout.splitlines()[-1])["status"] == "FAIL"


def test_demo_export_report_and_existing_run_protection(tmp_path):
    output = tmp_path / "demo"
    completed = invoke("demo", "response-lost", "--output", output)
    assert completed.returncode == 0, completed.stderr
    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert lines[0]["code"] == "UNKNOWN" and lines[-1]["status"] == "PASS"
    assert json.loads((output / "report.json").read_text())["status"] == "PASS"
    assert len((output / "steps.jsonl").read_text().splitlines()) == 3
    report = invoke("report", output / "run.sqlite3")
    assert report.returncode == 0 and json.loads(report.stdout)["status"] == "PASS"
    assert invoke("demo", "response-lost", "--output", output).returncode == 2
    assert invoke("report", output / "run.sqlite3").returncode == 0


def test_fail_and_invalid_input_have_distinct_exit_codes(tmp_path):
    from trialoom.scenarios import builtin_scenario

    scenario = tmp_path / "scenario.json"
    scenario.write_text(builtin_scenario("reschedule").model_dump_json())
    actions = tmp_path / "actions.json"
    actions.write_text("[]")
    completed = invoke("run", scenario, "--actions", actions, "--output", tmp_path / "fail")
    assert completed.returncode == 1
    actions.write_text('[{"tool":"x", "unknown":true}]')
    invalid = invoke("run", scenario, "--actions", actions, "--output", tmp_path / "invalid")
    assert invalid.returncode == 2 and "ERROR" in invalid.stderr


def test_regression_command_checks_negative_paths_and_rejects_reuse(tmp_path):
    output = tmp_path / "suite"
    completed = invoke("regress", "--scenario", "no-permission", "--output", output)
    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)
    assert summary["status"] == "PASS" and summary["cases"] == summary["matched"] == 2
    assert invoke("regress", "--output", output).returncode == 2
    duplicate = invoke(
        "regress",
        "--scenario",
        "create",
        "--scenario",
        "create",
        "--output",
        tmp_path / "duplicate",
    )
    assert duplicate.returncode == 2
    assert not (tmp_path / "duplicate").exists()


@pytest.mark.parametrize("internal_error,expected_exit", [(False, 1), (True, 2)])
def test_regression_cli_returns_nonzero_for_unexpected_results(
    tmp_path, monkeypatch, capsys, internal_error, expected_exit
):
    from trialoom import cli, regression
    from trialoom.contracts.models import Action

    case = regression.builtin_regressions()[0]
    if internal_error:
        case.variants[0].actions = [Action(tool="unsupported")]
        case.variants[0].expected_observations = ["UNSUPPORTED_TOOL"]
    else:
        case.variants[0].expected_observations[0] = "CONFLICT"
    monkeypatch.setattr(regression, "builtin_regressions", lambda: [case])
    monkeypatch.setattr(sys, "argv", ["trialoom", "regress", "--output", str(tmp_path / "suite")])
    assert cli.main() == expected_exit
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("ERROR" if internal_error else "FAIL")
    assert len(result["unexpected"]) == 1


def test_cli_checkpoint_restore_reset_and_continue(tmp_path):
    from trialoom.scenarios import builtin_actions, builtin_scenario

    scenario = tmp_path / "scenario.json"
    scenario.write_text(builtin_scenario("response-lost").model_dump_json())
    actions = builtin_actions("response-lost")
    first = tmp_path / "first.json"
    first.write_text(json.dumps([actions[0].model_dump(mode="json")]))
    source = tmp_path / "source"
    assert invoke("run", scenario, "--actions", first, "--output", source).returncode == 0
    checkpoint = tmp_path / "checkpoint.json"
    saved = invoke("snapshot", source / "run.sqlite3", "--output", checkpoint)
    assert saved.returncode == 0, saved.stderr
    assert json.loads(saved.stdout)["step"] == 1
    assert invoke("snapshot", source / "run.sqlite3", "--output", checkpoint).returncode == 2
    rest = tmp_path / "rest.json"
    rest.write_text(json.dumps([a.model_dump(mode="json") for a in actions[1:]]))
    restored = tmp_path / "restored"
    resumed = invoke("restore", checkpoint, "--output", restored, "--actions", rest)
    assert resumed.returncode == 0, resumed.stderr
    result = json.loads(resumed.stdout.splitlines()[-1])
    assert result["steps"] == 3 and result["status"] == "PASS"
    assert result["origin"]["operation"] == "restore"
    reset = invoke("reset", source / "run.sqlite3", "--output", tmp_path / "reset")
    assert reset.returncode == 0, reset.stderr
    reset_result = json.loads(reset.stdout)
    assert reset_result["status"] == "RESET"
    assert reset_result["steps"] == 0 and reset_result["verification_status"] == "FAIL"
    assert reset_result["origin"]["operation"] == "reset"
    source_report = json.loads(invoke("report", source / "run.sqlite3").stdout)
    assert source_report["steps"] == 1


def test_cli_replay_native_events_and_protect_source(tmp_path):
    source = tmp_path / "source"
    assert invoke("demo", "version-conflict", "--output", source).returncode == 0
    checkpoint = tmp_path / "checkpoint.json"
    assert invoke("snapshot", source / "run.sqlite3", "--output", checkpoint).returncode == 0
    before = checkpoint.read_bytes()
    output = tmp_path / "replay"
    replay = invoke("replay", checkpoint, "--output", output)
    assert replay.returncode == 0, replay.stderr
    result = json.loads(replay.stdout)
    assert result["status"] == "MATCH" and result["matched_steps"] == 4
    assert invoke("replay", checkpoint, "--output", output).returncode == 2
    assert checkpoint.read_bytes() == before


@pytest.mark.parametrize("broken,exit_code", [(False, 1), (True, 2)])
def test_cli_replay_divergence_and_execution_error(
    tmp_path, monkeypatch, capsys, broken, exit_code
):
    from trialoom import cli
    from trialoom.environments.calendar import CalendarEnvironment

    source = tmp_path / "source"
    assert invoke("demo", "response-lost", "--output", source).returncode == 0
    checkpoint = tmp_path / "checkpoint.json"
    assert invoke("snapshot", source / "run.sqlite3", "--output", checkpoint).returncode == 0

    class Changed(CalendarEnvironment):
        def transition(self, state, action, context):
            if broken:
                raise RuntimeError("execution failed")
            result = super().transition(state, action, context)
            result.result.message = "behavior changed"
            return result

    monkeypatch.setattr(cli, "CalendarEnvironment", Changed)
    monkeypatch.setattr(
        sys, "argv", ["trialoom", "replay", str(checkpoint), "--output", str(tmp_path / "replay")]
    )
    assert cli.main() == exit_code
    assert json.loads(capsys.readouterr().out)["status"] == ("ERROR" if broken else "DIVERGED")
