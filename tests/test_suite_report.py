import asyncio
import json

import pytest
from test_remote import ALICE, ROOT, api, server

from trialoom.integrations.remote import run_remote_suite
from trialoom.integrations.runner import CompletionClaim


@pytest.mark.parametrize(
    "queue,claim,minimum_runs,critical,minimum_score,decision,completed,unmet,blockers",
    [
        ("billing", "completed", 3, True, 100, "INSUFFICIENT_EVIDENCE", 2, 0, []),
        ("billing", "blocked", 1, True, 100, "NOT_MET", 2, 0, ["completion_claim"]),
        ("technical", "completed", 1, True, 100, "NOT_MET", 1, 1, ["critical_goal", "score"]),
        ("technical", "completed", 1, False, 20, "MET", 1, 1, []),
    ],
)
def test_suite_report_explains_goal_results_without_changing_business_gates(
    tmp_path,
    queue,
    claim,
    minimum_runs,
    critical,
    minimum_score,
    decision,
    completed,
    unmet,
    blockers,
):
    definition = json.loads((ROOT / "examples/environments/ticket-triage-scored.json").read_text())
    definition["scoring"]["minimum_runs"] = minimum_runs
    definition["scoring"]["minimum_score"] = minimum_score
    definition["scoring"]["goals"][0]["critical"] = critical

    async def agent(task, tools):
        await tools.invoke("assign_queue", {"value": queue})
        return CompletionClaim(status=claim, explanation="Test receipt")

    with server(tmp_path) as url:
        ref = api(url, "/v1/environments", ALICE, definition, 201)["environment"]
        suite = api(url, "/v1/suites", ALICE, {"environment": ref}, 201)
        asyncio.run(
            run_remote_suite(
                agent,
                url=url,
                suite_id=suite["suite_id"],
                token=suite["agent_token"],
            )
        )
        route = f"/v1/suites/{suite['suite_id']}/result"
        result = api(url, route, ALICE)
        assert result["summary"]["decision"] == decision
        assert result["goal_summary"] == {
            "completed": completed,
            "unmet": unmet,
            "unverified": 0,
            "unscored_points": 0,
        }
        point = result["test_points"][0]
        assert point["blockers"] == blockers
        assert point["minimum_score"] == minimum_score
        assert point["run_id"] in result["summary"]["groups"][0]["run_ids"]
        assert point["goals"][0]["status"] == ("COMPLETED" if not unmet else "UNMET")
        assert point["goals"][0]["critical"] == critical
        assert "evidence" not in point["goals"][0]

        scoring = next((tmp_path / "data").rglob("assessment.json"))
        # Missing evaluator evidence is distinct from a confirmed failed goal.
        saved = json.loads(scoring.read_text(encoding="utf-8"))
        saved["goals"][0].update(evaluated=False, passed=False)
        scoring.write_text(json.dumps(saved), encoding="utf-8")
        unknown = api(url, route, ALICE)
        assert unknown["goal_summary"]["unverified"] == 1
        assert unknown["goal_summary"]["unmet"] == 0
        assert unknown["test_points"][0]["goals"][0]["status"] == "UNVERIFIED"

        # Older runs without assessment files retain an explicit evidence gap.
        scoring.unlink()
        legacy = api(url, route, ALICE)
        assert legacy["summary"]["decision"] == "INSUFFICIENT_EVIDENCE"
        assert legacy["goal_summary"]["unscored_points"] == 1
        assert "goals" not in legacy["test_points"][0]
