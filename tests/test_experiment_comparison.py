import runpy
from copy import deepcopy
from pathlib import Path

import pytest

summarize = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "research/summarize_prompt_comparison.py")
)["summarize"]


def suite(policy):
    return {
        "model": "test",
        "endpoint": "test-endpoint",
        "requested_scenarios": ["test-case"],
        "requested_repetitions": 1,
        "prompt_variant": "baseline",
        "recovery_policy": policy,
        "results": [
            {
                "model": "test",
                "scenario": "test-case",
                "repetition": 1,
                "prompt_variant": "baseline",
                "prompt_digest": "same-prompt",
                "recovery_policy": policy,
                "budgets": {"model_requests": 8},
                "model_settings": {},
                "pydantic_ai_version": "test-version",
                "status": "PASS",
                "execution_status": "OK",
                "environment_status": "PASS",
                "create_retries_after_observed_success": [],
                "usage": {"model_responses": 2, "input_tokens": 10, "output_tokens": 10},
            }
        ],
    }


def test_policy_comparison_supports_old_baseline_and_distinct_policy():
    baseline = suite("none")
    del baseline["recovery_policy"]
    del baseline["results"][0]["recovery_policy"]
    result = summarize(baseline, suite("single-write-v1"), dimension="policy")
    assert result["groups"][0]["recovery_policy"] == "none"
    assert result["groups"][1]["statuses"] == {"PASS": 1}


@pytest.mark.parametrize(
    "field,value",
    [
        ("prompt_digest", "changed"),
        ("budgets", {"model_requests": 12}),
        ("recovery_policy", "none"),
    ],
)
def test_policy_comparison_rejects_unmatched_controls(field, value):
    candidate = suite("single-write-v1")
    candidate["results"][0][field] = value
    with pytest.raises(ValueError):
        summarize(suite("none"), candidate, dimension="policy")


def test_prompt_comparison_cannot_silently_change_controller():
    candidate = deepcopy(suite("single-write-v1"))
    candidate["results"][0]["prompt_digest"] = "changed"
    with pytest.raises(ValueError, match="controls differ"):
        summarize(suite("none"), candidate)
