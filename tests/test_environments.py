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


@pytest.mark.parametrize(
    "ref",
    [
        "contact-cleanup",
        "deadline-triage",
        "expense-audit",
        "inventory-replenishment",
        "receipt-reconciliation",
        "weekly-sales",
    ],
)
def test_daily_environment_reference_paths_verify(ref):
    from trialoom.environment_catalog import validate_environment_file

    path = ROOT / "src/trialoom/data/environments" / f"{ref}.json"
    result = validate_environment_file(path)
    assert result["status"] == "VALID", result
    assert len(result["test_points"]) == 4
    for point in result["rehearsal"]:
        assert point["positive"]["score"] == 100
        assert point["negative"]["status"] == "FAIL"
        assert point["negative"]["unmet"]


def test_reference_examples_gate_publication_and_offline_validation(tmp_path):
    from trialoom.environment_catalog import validate_environment_file

    package = workflow_package()
    definition = package["test_points"][0]["definition"]
    source = tmp_path / "package.json"
    route = "/v1/environments"
    with server(tmp_path) as url:
        trials = api(url, route + "/rehearse", ALICE, package)["rehearsal"]
        assert all(r["status"] == "VERIFIED" for r in trials)
        assert all(r["positive"]["qualified"] and not r["negative"]["qualified"] for r in trials)
        positive = trials[0]["positive"]["actions"]
        definition["reference_paths"] = {"positive": positive, "negative": positive}
        source.write_text(json.dumps(package), encoding="utf-8")
        assert validate_environment_file(source)["status"] == "NEEDS_REFERENCE"
        ref = api(url, route, ALICE, package, 201)["environment"]
        failure = api(url, route + f"/{ref}/publish", ALICE, {}, 400)
        assert failure["rehearsal"][0]["negative"]["qualified"]
        assert api(url, "/v1/suites/history", ALICE)["suites"] == []
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []

        definition["reference_paths"]["negative"] = []
        ref = api(url, route, ALICE, package, 201)["environment"]
        api(url, route + f"/{ref}/publish", ALICE, {}, 201)
        definition["scenario"]["assertions"][0]["value"] = "manual_desk"
        source.write_text(json.dumps(package), encoding="utf-8")
        assert validate_environment_file(source)["status"] == "INVALID"
        for path in [route, route + "/rehearse", route + "/validate"]:
            issues = api(url, path, ALICE, package, 400)["issues"]
            assert "test_points/0/definition" in str(issues) and "manual_desk" in str(issues)


@pytest.mark.parametrize(
    ("second", "code", "skipped", "errors", "status"),
    [("meetings", 3, 1, 0, "INSUFFICIENT_EVIDENCE"), ("retired-template", 2, 0, 1, "ERROR")],
)
def test_model_cli_incomplete_batch_coverage(tmp_path, second, code, skipped, errors, status):
    pytest.importorskip("pydantic_ai")
    with server(tmp_path) as url, workflow_provider() as (config, _):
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
                "support",
                "--environment",
                second,
                "--capability",
                "support.triage",
            ],
            capture_output=True,
            text=True,
            timeout=45,
            env={**os.environ, "TRIALOOM_USER_TOKEN": ALICE, "TRIALOOM_API_KEY": config["api_key"]},
        )
        assert result.returncode == code, (result.stdout, result.stderr)
        audit = json.loads(result.stdout)
        assert audit["results"][0]["status"] == "PASS"
        assert not audit["complete"] and audit["status"] == status
        assert audit["business_assessment"]["decision"] == "INSUFFICIENT_EVIDENCE"
        assert audit["coverage"] == {
            "executed": 1,
            "skipped": skipped,
            "errors": errors,
            "not_started": 0,
        }


@pytest.mark.parametrize(
    ("order", "steps", "reason"),
    [
        ("correct", (1, 2, 2), ""),
        ("skipped", (None, 1, 1), "no successful prerequisite response"),
        ("late", (2, 1, 1), "after the first dependent call"),
        ("invalid_read", (None, 2, 2), "no successful prerequisite response"),
        ("failed_early_write", (2, 1, 3), "after the first dependent call"),
    ],
)
def test_order_goal_uses_tool_evidence_even_when_final_state_matches(
    tmp_path, order, steps, reason
):
    package = workflow_package()
    point = package["test_points"][0]
    package["test_points"] = [point]
    definition = point["definition"]
    rule = {"kind": "tool_order", "before": "read_ticket", "after": "assign_queue"}
    checks = definition["scenario"]["assertions"]
    definition["scoring"]["goals"].append(
        {
            "id": "order",
            "name": "Read before routing",
            "checks": [len(checks)],
            "critical": True,
        }
    )
    checks.append(rule)

    async def agent(task, tools):
        if order == "failed_early_write":
            assert (await tools.invoke("assign_queue", {"value": "unknown"}))[
                "code"
            ] == "INVALID_INPUT"
        if order in {"correct", "failed_early_write", "invalid_read"}:
            args = {"unused": True} if order == "invalid_read" else {}
            reply = await tools.invoke("read_ticket", args)
            assert reply["code"] == ("INVALID_INPUT" if args else "OK")
        await tools.invoke("assign_queue", {"value": "billing"})
        if order == "late":
            await tools.invoke("read_ticket", {})
        await tools.invoke("set_resolution", {"value": "refund_review"})
        await tools.invoke("close_ticket", {"value": "waiting_review"})
        return CompletionClaim(status="completed", explanation="Tool order fixture")

    with server(tmp_path) as url:
        if order == "correct":
            invalid = deepcopy(package)
            invalid["test_points"][0]["definition"]["scenario"]["assertions"][-1]["before"] = (
                "missing"
            )
            result = api(url, "/v1/environments/validate", ALICE, invalid, 400)
            assert "unknown record tool" in str(result["issues"])
            preview = api(url, "/v1/environments/preview", ALICE, definition)
            assert preview["cases"][-1]["blockers"] == ["critical_goal", "score"]
        ref = api(url, "/v1/environments", ALICE, package, 201)["environment"]
        suite = api(url, "/v1/suites", ALICE, {"environment": ref}, 201)
        sid = suite["suite_id"]
        asyncio.run(run_remote_suite(agent, url=url, suite_id=sid, token=suite["agent_token"]))
        report = api(url, f"/v1/suites/{sid}/result", ALICE)
        result = report["test_points"][0]
        assert report["summary"]["decision"] == ("NOT_MET" if reason else "MET")
        assert [goal["status"] for goal in result["goals"][:-1]] == ["COMPLETED"] * 4
        assert result["goals"][-1]["status"] == ("UNMET" if reason else "COMPLETED")
        detail = api(url, f"/v1/spaces/{result['space_id']}/result", ALICE)
        evidence = detail["assessment"]["goals"][-1]["evidence"][0]
        assert evidence["changed_steps"] == []
        check = evidence["check"]
        assert check["kind"] == "tool_order"
        assert (
            tuple(
                check["actual"][key]
                for key in (
                    "before_step",
                    "first_after_step",
                    "successful_after_step",
                )
            )
            == steps
        )
        assert reason in check["message"] if reason else check["message"] == ""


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


def test_catalog_and_cli_count_complete_environments_only(tmp_path):
    package = workflow_package()
    workflow = package["test_points"][0]
    single = {**package, "test_points": [workflow]}
    with server(tmp_path) as url:
        route = "/v1/environments"

        def publish(definition):
            private = api(url, route, ALICE, definition, 201)["environment"]
            public = api(url, f"{route}/{private}/publish", ALICE, {}, 201)["environment"]
            return private, public

        private, public = publish(package)
        single_refs = {*publish(single), *publish(workflow["definition"])}
        grouped = "/v1/environment-suites"
        mine = api(url, grouped, ALICE)
        other = api(url, grouped, BOB)
        mine_refs = {item["environment"] for item in mine["environments"]}
        other_refs = {item["environment"] for item in other["environments"]}
        assert {private, public} <= mine_refs and public in other_refs and private not in other_refs
        assert mine_refs.isdisjoint(single_refs) and other_refs.isdisjoint(single_refs)
        assert {item["environment"] for item in mine["single_points"]} == single_refs
        assert other["single_points"] == []
        assert len(api(url, f"{grouped}/{public}", BOB)["definition"]["test_points"]) == 3
        api(url, f"{grouped}/{private}", BOB, expected=404)
        for ref in single_refs:
            api(url, f"{grouped}/{ref}", ALICE, expected=404)
            api(url, f"{route}/{ref}", ALICE)

        def templates(*args):
            result = subprocess.run(
                [sys.executable, "-m", "trialoom", "templates", "--url", url, *args],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
                env={**os.environ, "TRIALOOM_USER_TOKEN": ALICE},
            )
            return json.loads(result.stdout)

        assert {item["environment"] for item in templates("list")["environments"]} == mine_refs
        points = templates("list", "--points", "--visibility", "private")["test_points"]
        assert {item["environment"] for item in points} == {
            ref for ref in single_refs if ref.startswith("private:")
        }
        assert len(templates("show", "procurement-approval")["test_points"]) == 4


def test_builtin_record_environments_run_every_branch(tmp_path):
    expected = {
        "procurement-approval": (
            "request_id",
            {
                "PO-1041": ("approve", "within_limit", "approved"),
                "PO-1042": ("send_to_finance", "over_limit", "pending_finance"),
                "PO-1043": ("request_quote", "quote_missing", "awaiting_quote"),
                "PO-1044": ("reject", "restricted_item", "closed"),
            },
        ),
        "after-sales-returns": (
            "order_id",
            {
                "ORD-7411": ("accept_return", "eligible", "awaiting_item"),
                "ORD-7412": ("decline_return", "window_expired", "closed"),
                "ORD-7413": ("send_to_quality", "defect_reported", "pending_quality"),
                "ORD-7414": ("request_proof", "proof_missing", "awaiting_proof"),
            },
        ),
        "onboarding-access": (
            "employee_id",
            {
                "EMP-5210": ("grant_standard", "standard_eligible", "provisioned"),
                "EMP-5211": ("send_to_security", "security_pending", "pending_security"),
                "EMP-5212": ("grant_elevated", "elevated_eligible", "provisioned"),
                "EMP-5213": ("request_manager_approval", "manager_missing", "awaiting_manager"),
                "EMP-5214": ("request_training", "training_incomplete", "awaiting_training"),
            },
        ),
    }

    def reference_agent(id_field, decisions, skip_policy=False):
        async def agent(task, tools):
            request = (await tools.invoke("read_request", {}))["data"]
            if not skip_policy:
                policy = (await tools.invoke("read_policy", {}))["data"]
                assert policy["rule_order"]
            decision = decisions[request[id_field]]
            for tool, value in zip(
                ("record_outcome", "record_reason", "update_status"), decision, strict=True
            ):
                assert (await tools.invoke(tool, {"value": value}))["code"] == "OK"
            return CompletionClaim(status="completed", explanation="Recorded business decision")

        return agent

    with server(tmp_path) as url:
        listing = api(url, "/v1/environment-suites", ALICE)["environments"]
        counts = {entry["environment"]: len(entry["test_points"]) for entry in listing}
        assert counts["support"] == 3

        def run(ref, agent):
            suite = api(url, "/v1/suites", ALICE, {"environment": ref}, 201)
            asyncio.run(
                run_remote_suite(
                    agent, url=url, suite_id=suite["suite_id"], token=suite["agent_token"]
                )
            )
            return api(url, f"/v1/suites/{suite['suite_id']}/result", ALICE)

        for ref, (id_field, decisions) in expected.items():
            result = run(ref, reference_agent(id_field, decisions))
            assert counts[ref] == len(decisions)
            assert result["completed"] == result["qualified_points"] == counts[ref]
            assert result["status"] == "FINISHED" and result["score"] == 100
            assert result["summary"]["decision"] == "MET"

        id_field, decisions = expected["procurement-approval"]
        result = run("procurement-approval", reference_agent(id_field, decisions, skip_policy=True))
        assert result["completed"] == 4 and result["qualified_points"] == 0
        assert result["summary"]["decision"] == "NOT_MET"
        assert {
            goal["id"]
            for point in result["test_points"]
            for goal in point["goals"]
            if goal["status"] == "UNMET"
        } == {"sequence"}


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


@pytest.mark.parametrize("preset", [False, True])
def test_model_cli_reuses_full_environment_with_client_credentials(tmp_path, preset):
    pytest.importorskip("pydantic_ai")
    package = workflow_package()
    for point in package["test_points"]:
        point["definition"]["scoring"]["minimum_runs"] = 2
    with server(tmp_path) as url, workflow_provider() as (config, calls):
        ref = "support"
        if not preset:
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
