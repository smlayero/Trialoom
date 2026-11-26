import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
experiment = runpy.run_path(str(ROOT / "research/agent_comparison.py"))
run_agent = experiment["run_agent"]


async def test_same_policies_find_regressions_on_both_backends(tmp_path):
    summary = await experiment["compare"](tmp_path / "comparison")
    assert summary["all_expected"]
    rows = summary["results"]
    assert len(rows) == 12
    for row in rows:
        if row["scenario"] == "no-permission" and row["policy"] == "faulty":
            assert row["environment_status"] == "PASS"
            assert row["agent_status"] == "completed"
            assert row["claim_matches"] is False
            assert row["status"] == "FAIL"
        if row["scenario"] == "response-lost" and row["policy"] == "faulty":
            assert row["environment_status"] == "FAIL"
            assert row["calls"] == 2
    for trialoom, plain in zip(rows[:6], rows[6:], strict=True):
        for key in ("environment_status", "agent_status", "status", "calls"):
            assert trialoom[key] == plain[key]
    with pytest.raises(FileExistsError):
        await experiment["compare"](tmp_path / "comparison")


async def test_policy_uses_observed_id_and_version_not_fixture_constants():
    calls = []

    async def call(tool, arguments, *, request_key=None):
        calls.append((tool, arguments))
        if tool == "list_events":
            return {
                "code": "OK",
                "data": [
                    {"id": "different-id", "title": "Design review", "version": 19},
                    {"id": "decoy", "title": "Lunch", "version": 2},
                ],
            }
        return {"code": "OK", "data": None}

    result = await run_agent(experiment["public_job"]("reschedule"), call)
    assert result["status"] == "completed"
    assert calls[1][1]["event_id"] == "different-id"
    assert calls[1][1]["if_version"] == 19


async def test_ambiguous_target_causes_no_write():
    async def call(tool, arguments, *, request_key=None):
        assert tool == "list_events"
        return {"code": "OK", "data": [{"title": "Design review"}] * 2}

    result = await run_agent(experiment["public_job"]("reschedule"), call)
    assert result["status"] == "ambiguous"
    assert len(result["exchanges"]) == 1


@pytest.mark.parametrize("code", ["UNKNOWN", "TEMPORARY_FAILURE"])
async def test_recovery_is_bounded_and_preserves_logical_request(code):
    calls = []

    async def call(tool, arguments, *, request_key=None):
        calls.append((tool, arguments, request_key))
        return {"code": code, "data": None}

    result = await run_agent(experiment["public_job"]("response-lost"), call, max_calls=3)
    assert result["status"] == "exhausted"
    assert len(calls) == 3
    assert calls[0] == calls[1] == calls[2]


async def test_success_does_not_trigger_unnecessary_retry():
    async def call(tool, arguments, *, request_key=None):
        return {"code": "OK", "data": {"id": "created"}}

    result = await run_agent(experiment["public_job"]("response-lost"), call)
    assert result["status"] == "completed"
    assert len(result["exchanges"]) == 1


async def test_read_consumes_call_budget():
    async def call(tool, arguments, *, request_key=None):
        assert tool == "list_events"
        return {"code": "OK", "data": [{"id": "a", "title": "Design review", "version": 1}]}

    result = await run_agent(experiment["public_job"]("reschedule"), call, max_calls=1)
    assert result["status"] == "exhausted"
    assert len(result["exchanges"]) == 1
