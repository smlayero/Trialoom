import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from trialoom.contracts.models import Action
from trialoom.regression import RegressionCase, builtin_regressions, run_regression_suite
from trialoom.scenarios import BUILTINS, builtin_actions


def selected(name="create"):
    return next(case for case in builtin_regressions() if case.scenario == name)


def test_regression_assets_cover_every_packaged_demo():
    cases = builtin_regressions()
    assert len(cases) == 12
    assert {case.scenario for case in cases} == set(BUILTINS)
    for case in cases:
        assert case.variants[0].actions == builtin_actions(case.scenario)


async def test_complete_suite_detects_all_expected_failures_and_preserves_evidence(tmp_path):
    output = tmp_path / "suite"
    suite = await run_regression_suite(output)
    assert suite.status == "PASS"
    assert len(suite.results) == 24
    assert suite.deferred_scenarios == []
    assert len(suite.selected_scenarios) == len(suite.available_scenarios) == 12
    assert all(row.matches_expectations for row in suite.results)
    assert [row.status for row in suite.results].count("PASS") == 12
    assert [row.status for row in suite.results].count("FAIL") == 12
    permission = next(
        row
        for row in suite.results
        if row.scenario == "no-permission" and row.variant == "counterexample"
    )
    assert permission.environment_status == "PASS"
    assert permission.status == "FAIL"
    assert permission.failed_paths == []
    for row in suite.results:
        directory = output / row.directory
        for filename in (
            "run.sqlite3",
            "report.json",
            "steps.jsonl",
            "result.json",
            "diagnosis.md",
        ):
            assert (directory / filename).is_file()
        detail = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        assert detail["claim_source"] == "fixture"
        assert detail["usage"]["model_responses"] == 0
    assert json.loads((output / "summary.json").read_text())["status"] == "PASS"


@pytest.mark.parametrize(
    "mutation", ["unexpected-pass", "observation", "failure-path", "internal-error"]
)
async def test_gate_cannot_accept_wrong_reason_or_infrastructure_error(tmp_path, mutation):
    case = selected()
    counter = case.variants[1]
    if mutation == "unexpected-pass":
        counter.actions = case.variants[0].actions
    elif mutation == "observation":
        case.variants[0].expected_observations[0] = "CONFLICT"
    elif mutation == "failure-path":
        counter.expected_failed_paths = ["/unrelated"]
    else:
        counter.actions = [Action(tool="unsupported")]
        counter.expected_observations = ["UNSUPPORTED_TOOL"]
    suite = await run_regression_suite(tmp_path / "suite", [case])
    assert suite.status == ("ERROR" if mutation == "internal-error" else "FAIL")
    assert not all(row.matches_expectations for row in suite.results)
    if mutation == "internal-error":
        assert suite.results[-1].status == "ERROR"


async def test_suite_output_and_selection_are_protected(tmp_path):
    case = selected()
    for cases in ([], [case, case]):
        with pytest.raises(ValueError):
            await run_regression_suite(tmp_path / "invalid", cases)
        assert not (tmp_path / "invalid").exists()
    output = tmp_path / "existing"
    output.mkdir()
    marker = output / "keep.txt"
    marker.write_text("keep")
    with pytest.raises(FileExistsError):
        await run_regression_suite(output, [case])
    assert marker.read_text() == "keep"
    assert list(output.iterdir()) == [marker]


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_status", "ERROR"),
        ("expected_observations", []),
    ],
)
def test_invalid_fixture_expectations_rejected(field, value):
    data = selected().model_dump()
    data["variants"][0][field] = value
    with pytest.raises(ValidationError):
        RegressionCase.model_validate(data)


def test_same_name_example_and_packaged_scenario_do_not_drift():
    from trialoom.scenarios import builtin_scenario, load_scenario

    example = Path(__file__).resolve().parents[1] / "examples/scenarios/same-name.json"
    assert load_scenario(example) == builtin_scenario("same-name")
