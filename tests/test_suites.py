import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from test_console import model_provider
from test_remote import ALICE, BOB, ROOT, api, server

from trialoom.regression import builtin_regressions
from trialoom.scenarios import builtin_actions
from trialoom.suites import Point, Suite, Suites


def test_suite_idle_deadline_releases_quota_and_preserves_evidence(tmp_path):
    with server(tmp_path, "--suite-idle-timeout", "0.3", "--timeout", "1.8") as url:

        def new():
            suite = api(url, "/v1/suites", ALICE, {"environment": "support"}, 201)
            return "/v1/suites/" + suite["suite_id"], suite["agent_token"]

        def wait_interrupted(route):
            for _ in range(120):
                result = api(url, route + "/result", ALICE)
                if result["status"] == "INTERRUPTED":
                    assert result["stop_reason"] == "IDLE_TIMEOUT"
                    return result
                time.sleep(0.05)
            pytest.fail("idle suite still holds its slot")

        route, key = new()
        assert wait_interrupted(route)["completed"] == 0
        assert api(url, route + "/next", key, {})["status"] == "INTERRUPTED"
        route, key = new()
        point = api(url, route + "/next", key, {})
        time.sleep(0.8)
        assert api(url, route + "/result", ALICE)["status"] == "RUNNING"
        report = wait_interrupted(route)
        assert report["completed"] == 1 and report["planned"] == 3
        assert report["test_points"][0]["execution_status"] == "TIMEOUT"
        assert report["test_points"][0]["space_id"] == point["space_id"]
        assert "goals" in report["test_points"][0]
        assert api(url, "/v1/suites/history", BOB)["suites"] == []
        new_route, _ = new()
        api(url, new_route + "/cancel", ALICE, {})
    with closing(sqlite3.connect(tmp_path / "data" / "suites.sqlite3")) as db, db:
        db.execute("DELETE FROM suite_history")  # A pre-index installation.
    with server(tmp_path) as url:
        rows = api(url, "/v1/suites/history", ALICE)["suites"]
        row = next(r for r in rows if r["suite_id"] == report["suite_id"])
        assert row["decision"] == report["summary"]["decision"]
        assert row["space_ids"] == [point["space_id"]] and "test_points" not in row
        assert row["stop_reason"] == "IDLE_TIMEOUT"
        assert api(url, route + "/result", ALICE) == report
        with closing(sqlite3.connect(tmp_path / "data" / "suites.sqlite3")) as db:
            assert db.execute("SELECT COUNT(*) FROM suite_history").fetchone() == (3,)


def test_idle_suite_with_all_evidence_finishes_without_another_next(tmp_path):
    source = ROOT / "examples/environments/ticket-triage.json"
    with server(tmp_path, "--suite-idle-timeout", "0.5") as url:
        ref = api(url, "/v1/environments", ALICE, json.loads(source.read_bytes()), 201)
        suite = api(url, "/v1/suites", ALICE, {"environment": ref["environment"]}, 201)
        route = "/v1/suites/" + suite["suite_id"]
        point = api(url, route + "/next", suite["agent_token"], {})
        space = "/v1/spaces/" + point["space_id"]
        key = point["agent_token"]
        api(url, space + "/call", key, {"tool": "assign_queue", "arguments": {"value": "billing"}})
        api(url, space + "/finish", key, {"status": "completed", "explanation": "Routed"})
        for _ in range(60):
            row = api(url, "/v1/suites/history", ALICE)["suites"][0]
            if row["status"] == "FINISHED":
                break
            time.sleep(0.05)
        assert row["status"] == "FINISHED" and row["decision"] == "MET"
        assert row["stop_reason"] is None and row["completed"] == 1


async def test_result_does_not_mix_new_status_with_old_progress(tmp_path, monkeypatch):
    suites = Suites(SimpleNamespace(root=tmp_path, spaces={}))
    suite = Suite(
        suite_id="a" * 32,
        owner="alice",
        token_hash="unused",
        agent_name="test",
        points=[Point(environment="create", repetition=1)],
    )

    async def finish_while_reading(read):
        suite.status = "FINISHED"
        return read()

    monkeypatch.setattr(asyncio, "to_thread", finish_while_reading)
    result = await suites.result(suite)
    assert suite.status == "FINISHED"
    assert result["status"] == "RUNNING"
    assert result["test_points"][0]["status"] == "PENDING"


def test_meeting_environment_metadata_and_all_points(tmp_path):
    from trialoom.integrations.remote import run_remote_suite
    from trialoom.integrations.runner import CompletionClaim

    cases = builtin_regressions()
    index = 0

    async def agent(task, tools):
        nonlocal index
        case = cases[index]
        index += 1
        assert task.startswith("Current time:")
        assert "scoring" not in task and "assertions" not in task
        for action in builtin_actions(case.scenario):
            args = dict(action.arguments)
            if action.request_key is not None:
                args["request_key"] = action.request_key
            await tools.invoke(action.tool, args)
        return CompletionClaim(status=case.expected_claim, explanation="Reference policy")

    with server(tmp_path) as url:
        listing = api(url, "/v1/environment-suites", ALICE)["environments"]
        meetings = [entry for entry in listing if entry["environment"] == "meetings"]
        assert len(meetings) == 1 and meetings[0]["name"] == "会议环境测试"
        assert [p["environment"] for p in meetings[0]["test_points"]] == [c.scenario for c in cases]
        assert {entry["environment"] for entry in listing}.isdisjoint(c.scenario for c in cases)
        definition = api(url, "/v1/environment-suites/meetings", ALICE)
        assert len(definition["test_points"]) == 12
        api(url, "/v1/suites", ALICE, {"environment": "missing"}, 400)
        test = api(
            url,
            "/v1/suites",
            ALICE,
            {"environment": "meetings", "agent_name": "calendar-agent"},
            201,
        )
        route = "/v1/suites/" + test["suite_id"]
        api(url, route + "/result", BOB, expected=404)
        api(url, route + "/result", test["agent_token"], expected=403)
        api(url, route + "/next", ALICE, {}, 403)
        api(url, "/v1/environment-suites", test["agent_token"], expected=403)
        before = api(url, route + "/result", ALICE)
        assert before["summary"]["decision"] == "INSUFFICIENT_EVIDENCE"
        assert before["completed"] == 0 and before["planned"] == 12
        assert before["goal_summary"] == {
            "completed": 0,
            "unmet": 0,
            "unverified": 0,
            "unscored_points": 12,
        }
        # The whole environment runs with a per-user active-space limit of one.
        asyncio.run(
            run_remote_suite(agent, url=url, suite_id=test["suite_id"], token=test["agent_token"])
        )
        result = api(url, route + "/result", ALICE)
        assert index == result["completed"] == result["qualified_points"] == 12
        assert result["status"] == "FINISHED" and result["score"] == 100
        assert result["summary"]["decision"] == "MET"
        assert result["goal_summary"]["unscored_points"] == 0
        assert result["goal_summary"]["unmet"] == result["goal_summary"]["unverified"] == 0
        assert result["goal_summary"]["completed"] == sum(
            len(point["goals"]) for point in result["test_points"]
        )
        assert {p["status"] for p in result["test_points"]} == {"PASS"}
        assert len({p["space_id"] for p in result["test_points"]}) == 12
        assert api(url, "/v1/suites", BOB) == {"suites": []}
    with server(tmp_path) as url:
        assert api(url, route + "/result", ALICE) == result
        assert api(url, "/v1/suites", ALICE)["suites"] == [result]


def test_suite_next_retries_cancellation_and_restart(tmp_path):
    with server(tmp_path) as url:
        test = api(url, "/v1/suites", ALICE, {"environment": "meetings", "repeat": 2}, 201)
        route, key = "/v1/suites/" + test["suite_id"], test["agent_token"]
        assert test["test_points"] == 24
        api(url, "/v1/suites", ALICE, {"environment": "meetings"}, 429)
        with ThreadPoolExecutor(2) as pool:
            replies = [pool.submit(api, url, route + "/next", key, {}) for _ in range(2)]
            first, duplicate = [reply.result() for reply in replies]
        assert first == duplicate
        api(url, route + "/cancel", BOB, {}, 404)
        api(url, route + "/cancel", key, {}, 403)
        api(url, route + "/cancel", ALICE, {})
        api(url, route + "/cancel", ALICE, {})
        assert api(url, route + "/next", key, {}) == {"status": "CANCELLED"}
        result = api(url, route + "/result", ALICE)
        assert result["completed"] == 1 and result["planned"] == 24
        assert result["summary"]["decision"] != "MET"
        assert sum(p["status"] == "PENDING" for p in result["test_points"]) == 23
        assert "agent_token" not in json.dumps(result) and key not in json.dumps(result)
        pending = api(url, "/v1/suites", ALICE, {"environment": "meetings"}, 201)
        pending_route = "/v1/suites/" + pending["suite_id"]
    with server(tmp_path) as url:
        interrupted = api(url, pending_route + "/result", ALICE)
        assert interrupted["status"] == "INTERRUPTED"
        assert interrupted["summary"]["decision"] == "INSUFFICIENT_EVIDENCE"
        api(url, pending_route + "/next", pending["agent_token"], {}, 403)


def test_partial_success_cannot_qualify_environment(tmp_path):
    case = builtin_regressions()[0]
    with server(tmp_path) as url:
        test = api(url, "/v1/suites", ALICE, {"environment": "meetings"}, 201)
        route = "/v1/suites/" + test["suite_id"]
        point = api(url, route + "/next", test["agent_token"], {})
        path, key = "/v1/spaces/" + point["space_id"], point["agent_token"]
        for action in builtin_actions(case.scenario):
            args = dict(action.arguments)
            if action.request_key:
                args["request_key"] = action.request_key
            api(url, path + "/call", key, {"tool": action.tool, "arguments": args})
        api(url, path + "/finish", key, {"status": case.expected_claim, "explanation": "Verified"})
        result = api(url, route + "/result", ALICE)
        assert result["qualified_points"] == 1 and result["completed"] == 1
        assert result["summary"]["decision"] == "INSUFFICIENT_EVIDENCE"
        assert result["score"] < 100
        assert result["goal_summary"]["unscored_points"] == 11
        assert "goals" not in result["test_points"][1]


def test_suite_model_runs_entire_environment(tmp_path):
    pytest.importorskip("pydantic_ai")
    cases = builtin_regressions()
    calls, started = [], []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.headers["Authorization"] == "Bearer suite-model-key"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen = sum(message["role"] == "tool" for message in body["messages"])
            if seen == 0:
                started.append(cases[len(started)])
            case = started[-1]
            actions = builtin_actions(case.scenario)
            if seen < len(actions):
                action = actions[seen]
                name, args = action.tool, dict(action.arguments)
                if action.request_key:
                    args["request_key"] = action.request_key
            else:
                name, args = (
                    "finish_task",
                    {"status": case.expected_claim, "explanation": "Verified"},
                )
            calls.append(name)
            payload = json.dumps(
                {
                    "id": "offline",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "suite-model",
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
                                        "function": {"name": name, "arguments": json.dumps(args)},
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

    with server(tmp_path) as url, ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        Thread(target=provider.serve_forever, daemon=True).start()
        try:
            test = api(url, "/v1/suites", ALICE, {"environment": "meetings"}, 201)
            route = "/v1/suites/" + test["suite_id"]
            config = {
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "suite-model",
                "api_key": "suite-model-key",
            }
            api(url, route + "/model", BOB, config, 404)
            api(url, route + "/model", ALICE, config, 202)
            api(url, route + "/model", ALICE, config, 409)
            for _ in range(200):
                result = api(url, route + "/result", ALICE)
                if result["status"] != "RUNNING":
                    break
                time.sleep(0.1)
            assert result["status"] == "FINISHED", result
            assert result["summary"]["decision"] == "MET"
            assert result["qualified_points"] == 12 and result["score"] == 100
            assert calls.count("finish_task") == 12
            assert all(
                b"suite-model-key" not in p.read_bytes()
                for p in (tmp_path / "data").rglob("*")
                if p.is_file()
            )
        finally:
            provider.shutdown()


def test_suite_model_cancel_preserves_remaining_points(tmp_path):
    pytest.importorskip("pydantic_ai")
    with server(tmp_path) as url, model_provider(pause=True) as (config, calls, entered, release):
        test = api(url, "/v1/suites", ALICE, {"environment": "meetings"}, 201)
        route = "/v1/suites/" + test["suite_id"]
        api(url, route + "/model", ALICE, config, 202)
        assert entered.wait(8)
        api(url, route + "/next", test["agent_token"], {}, 409)
        api(url, route + "/cancel", ALICE, {})
        release.set()
        result = api(url, route + "/result", ALICE)
        assert result["status"] == "CANCELLED" and result["completed"] == 1
        assert result["summary"]["decision"] != "MET"
        assert len(calls) == 1
        assert len(api(url, "/v1/spaces", ALICE)["spaces"]) == 1
