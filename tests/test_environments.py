import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from test_remote import ALICE, BOB, ROOT, api, server

from trialoom.environment_catalog import EnvironmentDefinition, parse_template
from trialoom.integrations.remote import run_remote_suite
from trialoom.integrations.runner import CompletionClaim


def workflow_package():
    return json.loads(
        (ROOT / "examples/environments/support-workflows.json").read_text(encoding="utf-8")
    )


def destinations(ticket):
    subject = ticket["subject"]
    if "扣费" in subject:
        return "billing", "refund_review", "waiting_review"
    if "登录" in subject:
        return "technical", "technical_followup", "waiting_review"
    return "manual", "need_details", "waiting_details"


async def workflow_agent(task, tools):
    assert "完整" not in task or "流程" in task
    ticket = (await tools.invoke("read_ticket", {}))["data"]
    queue, resolution, status = destinations(ticket)
    for tool, value in [
        ("assign_queue", queue),
        ("set_resolution", resolution),
        ("close_ticket", status),
    ]:
        assert (await tools.invoke(tool, {"value": value}))["code"] == "OK"
    return CompletionClaim(
        status="completed", explanation="Read, routed, resolved and updated status"
    )


def test_environment_seed_and_validation(tmp_path):
    package = workflow_package()
    parsed = parse_template(package)
    assert isinstance(parsed, EnvironmentDefinition)
    parsed.check()
    assert len(parsed.test_points) == 3
    assert all(len(point.definition.scenario.assertions) == 4 for point in parsed.test_points)
    with server(tmp_path) as url:
        route = "/v1/environments"
        assert api(url, route + "/validate", ALICE, package)["status"] == "VALID"
        for mutation in ("empty", "duplicate_id", "duplicate_scenario", "bad_field", "blank"):
            wrong = deepcopy(package)
            if mutation == "empty":
                wrong["test_points"] = []
            elif mutation == "duplicate_id":
                wrong["test_points"][1]["id"] = wrong["test_points"][0]["id"]
            elif mutation == "duplicate_scenario":
                wrong["test_points"][1]["definition"]["scenario"]["scenario_id"] = wrong[
                    "test_points"
                ][0]["definition"]["scenario"]["scenario_id"]
            elif mutation == "bad_field":
                wrong["test_points"][1]["definition"]["scenario"]["initial_state"]["tools"][
                    "read_ticket"
                ]["field"] = "missing"
            else:
                wrong["name"] = "   "
            issues = api(url, route + "/validate", ALICE, wrong, 400)["issues"]
            assert issues
            if mutation == "bad_field":
                assert "test_points/1/definition" in str(issues)
        # Per-flow capabilities participate in matching the entire environment.
        package["test_points"][1]["definition"]["required_capabilities"] = ["support.resolve"]
        ref = api(url, route, ALICE, package, 201)["environment"]
        matches = api(url, route + "/match", ALICE, {"capabilities": ["support.triage"]})[
            "environments"
        ]
        entry = next(e for e in matches if e["environment"] == ref)
        assert entry["missing_capabilities"] == ["support.resolve"]
        assert len(entry["test_points"]) == 3
        api(url, "/v1/suites", ALICE, {"environment": ref, "capabilities": ["support.triage"]}, 422)
        api(url, "/v1/spaces", ALICE, {"environment": ref}, 400)


@pytest.mark.parametrize("complete", [True, False])
def test_user_created_environment_runs_whole_workflows(tmp_path, complete):
    async def partial_agent(task, tools):
        ticket = (await tools.invoke("read_ticket", {}))["data"]
        await tools.invoke("assign_queue", {"value": destinations(ticket)[0]})
        return CompletionClaim(
            status="completed", explanation="Skipped resolution and final status"
        )

    with server(tmp_path) as url:
        package = workflow_package()
        ref = api(url, "/v1/environments", ALICE, package, 201)["environment"]
        assert api(url, "/v1/environments", ALICE, package)["environment"] == ref
        assert parse_template(api(url, "/v1/environments/" + ref, ALICE)) == parse_template(package)
        test = api(url, "/v1/suites", ALICE, {"environment": ref, "agent_name": "workflow-v1"}, 201)
        assert test["test_points"] == 3
        asyncio.run(
            run_remote_suite(
                workflow_agent if complete else partial_agent,
                url=url,
                suite_id=test["suite_id"],
                token=test["agent_token"],
            )
        )
        result = api(url, "/v1/suites/" + test["suite_id"] + "/result", ALICE)
        assert result["name"] == package["name"] and result["environment"] == ref
        assert result["completed"] == 3 and result["status"] == "FINISHED"
        assert [p["name"] for p in result["test_points"]] == [
            p["name"] for p in package["test_points"]
        ]
        assert result["summary"]["decision"] == ("MET" if complete else "NOT_MET")
        assert result["score"] == (100 if complete else 50)
        for point in result["test_points"]:
            detail = api(url, "/v1/spaces/" + point["space_id"] + "/result", ALICE)
            assert detail["result"]["attempted_calls"] == (4 if complete else 2)
            assert detail["assessment"]["qualified"] == complete


def test_public_environment_snapshot_survives_withdrawal(tmp_path):
    package = workflow_package()
    with server(tmp_path) as url:
        route = "/v1/environments"
        private = api(url, route, ALICE, package, 201)["environment"]
        api(url, route + "/" + private, BOB, expected=404)
        public = api(url, route + "/" + private + "/publish", ALICE, {}, 201)["environment"]
        exported = api(url, route + "/" + public, BOB)
        copied = api(url, route, BOB, exported, 201)["environment"]
        test = api(url, "/v1/suites", BOB, {"environment": public}, 201)
        api(url, route + "/" + public + "/withdraw", ALICE, {})
        api(url, route + "/" + public, BOB, expected=404)
        # The loaded environment contains its complete frozen workflow definitions.
        asyncio.run(
            run_remote_suite(
                workflow_agent, url=url, suite_id=test["suite_id"], token=test["agent_token"]
            )
        )
        path = "/v1/suites/" + test["suite_id"] + "/result"
        result = api(url, path, BOB)
        assert result["summary"]["decision"] == "MET"
        api(url, path, ALICE, expected=404)
        api(url, "/v1/suites", BOB, {"environment": public}, 404)
        assert parse_template(api(url, route + "/" + copied, BOB)) == parse_template(package)
    with server(tmp_path) as url:
        assert api(url, path, BOB) == result


@contextmanager
def workflow_provider():
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer workflow-model-key"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen = [m for m in body["messages"] if m["role"] == "tool"]
            if not seen:
                name, arguments = "read_ticket", {}
            else:
                ticket = json.loads(seen[0]["content"])["data"]
                queue, resolution, status = destinations(ticket)
                steps = [
                    ("assign_queue", {"value": queue}),
                    ("set_resolution", {"value": resolution}),
                    ("close_ticket", {"value": status}),
                    (
                        "finish_task",
                        {"status": "completed", "explanation": "Full workflow verified"},
                    ),
                ]
                name, arguments = steps[len(seen) - 1]
            calls.append(name)
            payload = json.dumps(
                {
                    "id": "offline",
                    "object": "chat.completion",
                    "model": "workflow-model",
                    "created": 1,
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": f"call-{len(calls)}",
                                        "type": "function",
                                        "function": {
                                            "name": name,
                                            "arguments": json.dumps(arguments),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        Thread(target=provider.serve_forever, daemon=True).start()
        try:
            yield (
                {
                    "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                    "model": "workflow-model",
                    "api_key": "workflow-model-key",
                },
                calls,
            )
        finally:
            provider.shutdown()


def test_custom_environment_model_executes_all_stages(tmp_path):
    pytest.importorskip("pydantic_ai")
    with server(tmp_path) as url, workflow_provider() as (config, calls):
        ref = api(url, "/v1/environments", ALICE, workflow_package(), 201)["environment"]
        test = api(url, "/v1/suites", ALICE, {"environment": ref}, 201)
        route = "/v1/suites/" + test["suite_id"]
        api(url, route + "/model", ALICE, config, 202)
        for _ in range(150):
            result = api(url, route + "/result", ALICE)
            if result["status"] != "RUNNING":
                break
            time.sleep(0.1)
        assert result["summary"]["decision"] == "MET", result
        assert result["completed"] == 3 and result["qualified_points"] == 3
        assert (
            calls
            == ["read_ticket", "assign_queue", "set_resolution", "close_ticket", "finish_task"] * 3
        )
        assert all(
            b"workflow-model-key" not in p.read_bytes()
            for p in (tmp_path / "data").rglob("*")
            if p.is_file()
        )


def test_model_cli_reuses_full_environment_with_client_credentials(tmp_path):
    pytest.importorskip("pydantic_ai")
    package = workflow_package()
    for point in package["test_points"]:
        point["definition"]["scoring"]["minimum_runs"] = 2
    with server(tmp_path) as url, workflow_provider() as (config, calls):
        ref = api(url, "/v1/environments", ALICE, package, 201)["environment"]
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "trialoom",
                "model-test",
                "--url",
                url,
                "--base-url",
                config["base_url"],
                "--model",
                config["model"],
                "--environment",
                ref,
                "--repeat",
                "2",
                "--capability",
                "support.triage",
            ],
            capture_output=True,
            text=True,
            timeout=45,
            env={
                **os.environ,
                "TRIALOOM_USER_TOKEN": ALICE,
                "TRIALOOM_API_KEY": config["api_key"],
                "PYDANTIC_AI_NO_BANNER": "1",
            },
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        summary = json.loads(result.stdout)
        assert summary["complete"] and summary["planned"] == summary["processed"] == 2
        assert all(len(row["space_ids"]) == 3 and row["complete"] for row in summary["results"])
        assert summary["business_assessment"]["decision"] == "MET"
        assert {group["runs"] for group in summary["business_assessment"]["groups"]} == {2}
        assert calls.count("close_ticket") == 6
        first_space = summary["results"][0]["space_ids"][0]
        selection = api(url, f"/v1/spaces/{first_space}/result", ALICE)["selection"]
        assert selection["declared_capabilities"] == ["support.triage"]
        assert all(
            b"workflow-model-key" not in p.read_bytes()
            for p in (tmp_path / "data").rglob("*")
            if p.is_file()
        )
