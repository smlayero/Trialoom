import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from trialoom.environment_catalog import Definition
from trialoom.integrations.runner import CompletionClaim, evaluate_calendar_agent
from trialoom.scoring import Assessment, Rubric, aggregate, render_summary

SOURCE = Path(__file__).resolve().parents[1] / "examples/environments/ticket-triage.json"


def rubric(**changes):
    return Rubric.model_validate(
        {
            "goals": [
                {"id": "route", "name": "正确分流", "checks": [0], "weight": 1},
                {"id": "preserve", "name": "保留客户原始信息", "checks": [1], "weight": 2},
            ],
            "minimum_score": 60.0,
            **changes,
        }
    )


async def evaluate(tmp_path, *, scoring=None, value="billing", claim="completed", fail=False):
    definition = Definition.model_validate_json(SOURCE.read_text())

    async def agent(task, tools):
        assert "goals" not in tools.schemas()
        await tools.invoke("assign_queue", {"value": value})
        if fail:
            raise RuntimeError("private exception detail")
        return CompletionClaim(status=claim, explanation="Submitted")

    result = await evaluate_calendar_agent(
        agent,
        definition.scenario,
        tmp_path / "run",
        task=definition.scenario.task,
        expected_claim="completed",
        agent_name="triage-v1",
        scoring=scoring or rubric(),
    )
    assessment = Assessment.model_validate_json(
        (tmp_path / "run/assessment.json").read_text(encoding="utf-8")
    )
    return result, assessment


@pytest.mark.parametrize(
    "goal_changes",
    [
        {"goals": [{"id": "a", "name": "A", "checks": [0]}]},
        {"goals": [{"id": "a", "name": "A", "checks": [0, 2]}]},
        {"goals": [{"id": "a", "name": "A", "checks": [0, 1, 1]}]},
        {"goals": [{"id": "a", "name": "A", "checks": [-1, 0, 1]}]},
        {
            "goals": [
                {"id": "a", "name": "A", "checks": [0], "weight": 0},
                {"id": "b", "name": "B", "checks": [1]},
            ]
        },
        {
            "goals": [
                {"id": "a", "name": "A", "checks": [0]},
                {"id": "a", "name": "B", "checks": [1]},
            ]
        },
        {"minimum_score": float("nan")},
        {"minimum_runs": 0},
        {"minimum_success_rate": 1.1},
    ],
)
def test_invalid_rules_cannot_change_the_scored_scope(goal_changes):
    with pytest.raises(ValueError):
        rules = rubric(**goal_changes)
        rules.check(Definition.model_validate_json(SOURCE.read_text()).scenario)


async def test_weighted_optional_failure_and_exact_threshold(tmp_path):
    result, assessment = await evaluate(tmp_path, value="technical")
    assert result.status == "FAIL"
    assert assessment.score == 66.67 and assessment.qualified
    assert [g.passed for g in assessment.goals] == [False, True]
    evidence = assessment.goals[0].evidence[0]
    assert (evidence.check.expected, evidence.check.actual, evidence.changed_steps) == (
        "billing",
        "technical",
        [1],
    )
    assert "正确分流" in (tmp_path / "run/assessment.md").read_text(encoding="utf-8")
    result2, rounded = await evaluate(
        tmp_path / "strict", value="technical", scoring=rubric(minimum_score=66.67)
    )
    assert rounded.score == 66.67 and not rounded.qualified
    assert rounded.blockers == ["score"]


async def test_critical_goal_blocks_high_score_and_early_rejection(tmp_path):
    rules = rubric(minimum_score=50.0, minimum_runs=5)
    rules.goals[0].critical = True
    rules.goals[0].weight = 1
    rules.goals[1].weight = 99
    _, assessment = await evaluate(tmp_path, value="technical", scoring=rules)
    assert assessment.score == 99 and not assessment.qualified
    assert assessment.blockers == ["critical_goal"]
    assert aggregate([assessment])["decision"] == "NOT_MET"


@pytest.mark.parametrize(
    "claim,fail,blocker",
    [
        ("blocked", False, "completion_claim"),
        ("completed", True, "execution"),
    ],
)
async def test_high_score_requires_valid_execution_and_claim(tmp_path, claim, fail, blocker):
    _, assessment = await evaluate(tmp_path, claim=claim, fail=fail)
    assert assessment.score == 100
    assert not assessment.qualified and blocker in assessment.blockers
    assert "private exception detail" not in json.dumps(assessment.model_dump())


async def test_minimum_samples_rate_and_group_boundaries(tmp_path):
    rules = rubric(minimum_runs=3, minimum_success_rate=0.67)
    _, success = await evaluate(tmp_path, scoring=rules)
    assert aggregate([success])["decision"] == "INSUFFICIENT_EVIDENCE"
    second = success.model_copy(update={"run_id": "independent-second"})
    failed = success.model_copy(
        update={
            "run_id": "independent-third",
            "qualified": False,
            "blockers": ["execution"],
            "execution_status": "TIMEOUT",
        }
    )
    decision = aggregate([success, second, failed])
    assert decision["decision"] == "NOT_MET"
    assert decision["groups"][0]["execution_errors"] == 1
    third = success.model_copy(update={"run_id": "independent-third"})
    assert aggregate([success, second, third])["decision"] == "MET"
    assert "达到设定标准" in render_summary(aggregate([success, second, third]))
    separate_agent = second.model_copy(update={"agent_name": "triage-v2"})
    assert len(aggregate([success, separate_agent])["groups"]) == 2
    separate_contract = second.model_copy(update={"contract_digest": "other-template"})
    assert len(aggregate([success, separate_contract])["groups"]) == 2
    with pytest.raises(ValueError, match="Duplicate"):
        aggregate([success, success])
    assert aggregate([])["decision"] == "INSUFFICIENT_EVIDENCE"


def test_old_definition_keeps_its_serialization_and_rejects_invalid_scoring():
    original = json.loads(SOURCE.read_text())
    original.pop("scoring", None)
    parsed = Definition.model_validate(original)
    assert "scoring" not in parsed.model_dump()
    parsed.scoring = rubric(goals=[{"id": "only", "name": "Only", "checks": [0]}])
    with pytest.raises(ValueError):
        parsed.check()
    with pytest.raises(ValidationError):
        rubric(minimum_score=True)
