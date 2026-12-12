import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from test_cli import invoke
from test_environments import workflow_agent, workflow_package
from test_remote import ALICE, BOB, api, server

from trialoom.integrations.model_test import check_batch_size
from trialoom.integrations.remote import run_remote_suite
from trialoom.remote import ApiError
from trialoom.scoring import Rubric
from trialoom.suites import Suites


async def test_batch_counts_each_point_and_repeated_selection_once_per_occurrence():
    host = Mock()
    host.request.side_effect = {
        "v1/environments/suite": {"test_points": [{}, {}, {}, {}]},
        "v1/environments/single": {},
    }.__getitem__
    await check_batch_size(host, ["suite"], 25)
    host.request.assert_not_called()
    await check_batch_size(host, ["suite"], 250)
    host.request.reset_mock()
    with pytest.raises(ValueError, match="1008 spaces.*--repeat 111"):
        await check_batch_size(host, ["suite", "single", "suite"], 112)
    assert host.request.call_count == 2
    with pytest.raises(ValueError, match="Select fewer environments"):
        await check_batch_size(host, ["single"] * 1001, 1)


def test_oversized_batches_fail_before_running_or_contacting_a_provider(tmp_path, monkeypatch):
    with server(tmp_path) as url:
        monkeypatch.setenv("TRIALOOM_USER_TOKEN", ALICE)
        monkeypatch.setenv("TRIALOOM_API_KEY", "unused")
        result = invoke(
            "model-test",
            "--url",
            url,
            "--base-url",
            "https://example.invalid/v1",
            "--model",
            "unused",
            "--environment",
            "meetings",
            "--repeat",
            84,
        )
        assert result.returncode == 2, result
        assert "--repeat 83" in json.loads(result.stderr)["message"]
        assert api(url, "/v1/suites/history", ALICE)["suites"] == []
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []
        error = api(url, "/v1/assessments", ALICE, {"space_ids": ["a" * 32] * 1001}, 400)
        assert "1000" in error["error"]


def test_template_gate_keeps_legacy_data_readable_and_rejects_unreachable_targets(tmp_path):
    template = workflow_package()
    rubric = template["test_points"][0]["definition"]["scoring"]
    rubric["minimum_runs"] = 1001
    assert Rubric.model_validate(rubric).minimum_runs == 1001
    with server(tmp_path) as url:
        for route in ("/v1/environments", "/v1/environments/validate"):
            failed = api(url, route, ALICE, template, 400)
            issue = failed["issues"][0]["message"]
            assert "test_points/0" in issue and "minimum_runs" in issue and "1000" in issue
        rubric["minimum_runs"] = 1000
        ref = api(url, "/v1/environments", ALICE, template, 201)["environment"]
        for repeat in (0, 11):
            api(url, "/v1/suites", ALICE, {"environment": ref, "repeat": repeat}, 400)
        suite = api(url, "/v1/suites", ALICE, {"environment": ref, "repeat": 10}, 201)
        assert suite["test_points"] == 10 * len(template["test_points"])


def test_cli_suite_connect_validates_rounds_before_connecting(tmp_path):
    output = tmp_path / "connection.json"
    result = invoke(
        "suite-connect", "--environment", "meetings", "--repeat", 11, "--output", output
    )
    assert result.returncode == 2
    assert "between 1 and 10" in json.loads(result.stderr)["message"]
    assert not output.exists()


async def test_suite_assessment_counts_expanded_spaces_before_reading_evidence(tmp_path):
    suites = Suites(Mock(root=tmp_path))
    ids = [f"{n:032x}" for n in range(4)]
    sizes = dict(zip(ids, (400, 400, 200, 1), strict=True))

    def summary(owner, sid):
        rows = [f"{sid}-{i}" for i in range(sizes[sid])]
        return {"status": "FINISHED", "planned": len(rows), "space_ids": rows}

    suites.get_summary = AsyncMock(side_effect=summary)
    assert len(await suites.assessment_spaces("owner", {"suite_ids": ids[:3]})) == 1000
    with pytest.raises(ApiError, match="1000") as rejected:
        await suites.assessment_spaces("owner", {"suite_ids": ids})
    assert rejected.value.status == 400


def test_assess_complete_suites_across_batches_and_filter_by_workflow(tmp_path, monkeypatch):
    template = workflow_package()
    template["test_points"][0]["definition"]["scoring"]["minimum_runs"] = 11
    route = "/v1/assessments"
    ids = []
    spaces = []
    monkeypatch.setenv("TRIALOOM_USER_TOKEN", ALICE)
    with server(tmp_path) as url:
        ref = api(url, "/v1/environments", ALICE, template, 201)["environment"]
        for rounds in (10, 1):
            suite = api(url, "/v1/suites", ALICE, {"environment": ref, "repeat": rounds}, 201)
            sid = suite["suite_id"]
            ids.append(sid)
            api(url, route, ALICE, {"suite_ids": ids}, 409)
            asyncio.run(
                run_remote_suite(workflow_agent, url=url, suite_id=sid, token=suite["agent_token"])
            )
            summary = api(url, f"/v1/suites/{sid}/summary", ALICE)
            assert summary["decision"] == "INSUFFICIENT_EVIDENCE"
            spaces.extend(summary["space_ids"])

        combined = api(url, route, ALICE, {"suite_ids": ids})
        assert combined == api(url, route, ALICE, {"space_ids": spaces})
        assert combined["decision"] == "MET" and len(combined["groups"]) == 3
        assert all(group["runs"] == 11 for group in combined["groups"])
        api(url, route, BOB, {"suite_ids": ids}, 404)
        api(url, route, ALICE, {"suite_ids": ids * 2}, 400)
        api(url, route, ALICE, {"suite_ids": ids, "space_ids": spaces}, 400)
        api(url, route, ALICE, {"suite_ids": ids, "workflow": "unknown"}, 400)
        api(url, route, suite["agent_token"], {"suite_ids": ids}, 403)
        cancelled = api(url, "/v1/suites", ALICE, {"environment": ref}, 201)
        api(url, "/v1/suites/" + cancelled["suite_id"] + "/cancel", ALICE, {})
        api(url, route, ALICE, {"suite_ids": [*ids, cancelled["suite_id"]]}, 409)

    with server(tmp_path) as url:
        args = ["assess", "--url", url, "--suite", ids[0], "--suite", ids[1]]
        result = invoke(*args)
        assert result.returncode == 0 and json.loads(result.stdout) == combined
        selected = invoke(*args, "--workflow", "billing-flow")
        assert selected.returncode == 0, selected.stderr
        (group,) = json.loads(selected.stdout)["groups"]
        assert group["runs"] == 11 and group["rubric"]["minimum_runs"] == 11
        failed = invoke(*args, "--workflow", "unknown")
        assert failed.returncode == 2 and "流程" in json.loads(failed.stderr)["message"]
