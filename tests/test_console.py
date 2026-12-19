import asyncio
import json
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Event, Thread
from urllib.request import OpenerDirector, urlopen

import pytest
from test_remote import ALICE, BOB, ROOT, api, server, start, wait_result

from trialoom.console import asset
from trialoom.remote import ApiError, community_release


def test_community_release_reads_a_pinned_complete_suite(monkeypatch):
    monkeypatch.delenv("TRIALOOM_COMMUNITY_URL", raising=False)
    with pytest.raises(ApiError) as error:
        community_release("support-workflows", "1")
    assert error.value.status == 503
    doc = (ROOT / "examples/environments/support-workflows.json").read_bytes()
    origin = "https://community.example"
    monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", origin + "/")
    payload = doc

    def download(self, url, *, timeout):
        assert url == origin + "/community/support-workflows/v/1/download"
        headers = dict(self.addheaders)
        assert headers["User-Agent"].startswith("Trialoom-Workbench/")
        assert headers["Accept"] == "application/json"
        assert {"Authorization", "Cookie"}.isdisjoint(headers)
        return BytesIO(payload)

    monkeypatch.setattr(OpenerDirector, "open", download)
    assert community_release("support-workflows", "1") == json.loads(doc)
    for invalid, status in [(b"x" * 65537, 413), (b"{}", 422), (b"bad-json", 422)]:
        payload = invalid
        with pytest.raises(ApiError) as error:
            community_release("support-workflows", "1")
        assert error.value.status == status


def test_console_links_to_the_configured_community(monkeypatch):
    monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", "http://127.0.0.1:8787/")
    page = asset("/")
    assert page and b'href="http://127.0.0.1:8787/community"' in page[0]
    for invalid in ("https://user:pass@example.com", "https://example.com/internal", "invalid"):
        monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", invalid)
        page = asset("/console/")
        assert page and b'href="https://trialoom.cv/community"' in page[0]


def test_console_assets_and_environment_validation(tmp_path):
    with server(tmp_path) as url:
        for path, mime in (
            ("/", "text/html"),
            ("/console/", "text/html"),
            ("/console/fold.svg", "image/svg+xml"),
            ("/console/landscape.svg", "image/svg+xml"),
            ("/console/studies.svg", "image/svg+xml"),
            ("/console/app.js", "text/javascript"),
            ("/console/instruments.js", "text/javascript"),
            ("/console/test-rig.webp", "image/webp"),
            ("/console/styles.css", "text/css"),
            ("/console/seed.json", "application/json"),
            ("/console/environment-handbook.md", "text/markdown"),
        ):
            with urlopen(url + path, timeout=10) as response:
                assert response.status == 200
                assert response.headers.get_content_type() == mime
                assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                assert response.headers["Cache-Control"] == "no-store"
                assert response.read()
        api(url, "/console/../remote.py", ALICE, expected=404)
        doc = json.loads((ROOT / "examples/environments/ticket-triage-scored.json").read_text())
        route = "/v1/environments"
        assert api(url, route + "/validate", ALICE, doc) == {"status": "VALID"}
        assert len(api(url, route, ALICE)["environments"]) == 12
        invalid = api(url, route + "/validate", ALICE, {"bad": "input"}, 400)
        assert invalid["issues"] and "input" not in invalid["issues"][0]
        wrong = json.loads(json.dumps(doc))
        wrong["scenario"]["initial_state"]["tools"]["read_ticket"]["field"] = "missing"
        assert api(url, route + "/validate", ALICE, wrong, 400)["issues"]
        private = api(url, route, ALICE, doc, 201)["environment"]
        public = api(url, route + f"/{private}/publish", ALICE, {}, 201)["environment"]
        own = next(e for e in api(url, route, ALICE)["environments"] if e["environment"] == public)
        other = next(e for e in api(url, route, BOB)["environments"] if e["environment"] == public)
        assert own["can_withdraw"] and not other["can_withdraw"]
        _, key = start(url, ALICE)
        api(url, route + "/validate", key, doc, 403)


def test_goal_preview_matches_execution_and_preserves_exact_gates(tmp_path):
    doc = json.loads((ROOT / "examples/environments/ticket-triage-scored.json").read_text())
    doc["scoring"]["minimum_score"] = 80
    doc["scoring"]["goals"][1]["critical"] = False
    route = "/v1/environments/preview"
    with server(tmp_path) as url:
        before = api(url, "/v1/environments", ALICE)
        preview = api(url, route, ALICE, doc)
        assert preview == {
            "minimum_score": 80,
            "cases": [
                {"name": None, "score": 100, "blockers": []},
                {
                    "name": doc["scoring"]["goals"][0]["name"],
                    "score": 20,
                    "blockers": ["critical_goal", "score"],
                },
                {"name": doc["scoring"]["goals"][1]["name"], "score": 80, "blockers": []},
            ],
        }
        assert api(url, "/v1/environments", ALICE) == before
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []
        ref = api(url, "/v1/environments", ALICE, doc, 201)["environment"]
        space = api(url, "/v1/spaces", ALICE, {"environment": ref}, 201)
        path = "/v1/spaces/" + space["space_id"]
        token = space["agent_token"]
        api(url, route, token, doc, 403)
        api(url, path + "/finish", token, {"status": "completed", "explanation": "Skipped routing"})
        actual = api(url, path + "/result", ALICE)["assessment"]
        assert actual["score"] == preview["cases"][1]["score"]
        assert actual["blockers"] == preview["cases"][1]["blockers"]

        doc["scoring"]["minimum_score"] = 66.67
        for goal, weight in zip(doc["scoring"]["goals"], [1, 2], strict=True):
            goal.update(weight=weight, critical=False)
        rounded = api(url, route, ALICE, doc)["cases"][1]
        assert rounded["score"] == 66.67 and rounded["blockers"] == ["score"]
        doc["scoring"]["minimum_score"] = 0
        doc["scoring"]["goals"][0]["critical"] = True
        assert api(url, route, ALICE, doc)["cases"][1]["blockers"] == ["critical_goal"]

        del doc["scoring"]
        defaults = api(url, route, ALICE, doc)
        assert defaults["minimum_score"] == 100
        assert [case["score"] for case in defaults["cases"]] == [100, 50, 50]
        assert defaults["cases"][1]["blockers"] == ["score"]
        assert api(url, route, ALICE, {"bad": "input"}, 400)["issues"]
        doc["scenario"]["initial_state"]["tools"]["read_ticket"]["field"] = "missing"
        assert api(url, route, ALICE, doc, 400)["issues"]


@contextmanager
def model_provider(*, pause=False, fail=False, loop=False):
    entered, release = Event(), Event()
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer offline-model-key"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            entered.set()
            if pause:
                release.wait(10)
            if fail:
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"private-provider-error"}}')
                return
            seen = any(m["role"] == "tool" for m in body["messages"])
            name = "assign_queue" if not seen or loop else "finish_task"
            args = (
                {"value": "billing"}
                if name == "assign_queue"
                else {"status": "completed", "explanation": "Verified the routing"}
            )
            payload = json.dumps(
                {
                    "id": "offline",
                    "object": "chat.completion",
                    "model": "offline-model",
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
                                        "function": {"name": name, "arguments": json.dumps(args)},
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        Thread(target=provider.serve_forever, daemon=True).start()
        try:
            yield (
                {
                    "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                    "model": "offline-model",
                    "api_key": "offline-model-key",
                    "max_requests": 8,
                },
                calls,
                entered,
                release,
            )
        finally:
            release.set()
            provider.shutdown()


def test_console_model_execution_and_score(tmp_path):
    pytest.importorskip("pydantic_ai")
    doc = json.loads((ROOT / "examples/environments/ticket-triage-scored.json").read_text())
    with server(tmp_path) as url, model_provider(pause=True) as (config, calls, entered, release):
        ref = api(url, "/v1/environments", ALICE, doc, 201)["environment"]
        created = api(url, "/v1/spaces", ALICE, {"environment": ref, "agent_name": "ui-v1"}, 201)
        path, token = "/v1/spaces/" + created["space_id"], created["agent_token"]
        api(url, path + "/model", BOB, config, 404)
        api(url, path + "/model", token, config, 403)
        api(url, path + "/model", ALICE, {**config, "base_url": "http://example.com/v1"}, 400)
        api(url, path + "/model", ALICE, config, 202)
        assert entered.wait(8)
        api(url, path + "/model", ALICE, config, 409)
        api(
            url,
            path + "/call",
            token,
            {"tool": "assign_queue", "arguments": {"value": "billing"}},
            409,
        )
        api(url, path + "/finish", token, {"status": "completed", "explanation": "injected"}, 409)
        release.set()
        result = wait_result(url, path, ALICE)
        assert result["result"]["status"] == "PASS"
        assert result["result"]["attempted_calls"] == 1
        assert result["assessment"]["score"] == 100
        assert api(url, "/v1/spaces", ALICE)["spaces"][0]["score"] == 100
        assert len(calls) == 2 and ALICE not in json.dumps(calls)
        for file in (tmp_path / "data").rglob("*"):
            if file.is_file():
                assert b"offline-model-key" not in file.read_bytes()


@pytest.mark.parametrize(
    "mode,execution", [("cancel", "CANCELLED"), ("error", "ERROR"), ("budget", "BUDGET_EXHAUSTED")]
)
def test_console_model_failure_and_cancel(tmp_path, mode, execution):
    pytest.importorskip("pydantic_ai")
    doc = json.loads((ROOT / "examples/environments/ticket-triage-scored.json").read_text())
    with (
        server(tmp_path, "--max-calls", "1") as url,
        model_provider(pause=mode == "cancel", fail=mode == "error", loop=mode == "budget") as (
            config,
            calls,
            entered,
            release,
        ),
    ):
        ref = api(url, "/v1/environments", ALICE, doc, 201)["environment"]
        space = api(url, "/v1/spaces", ALICE, {"environment": ref}, 201)
        path = "/v1/spaces/" + space["space_id"]
        api(url, path + "/model", ALICE, config, 202)
        assert entered.wait(8)
        if mode == "cancel":
            api(url, path + "/cancel", ALICE, {})
            release.set()
        result = wait_result(url, path, ALICE)
        assert result["result"]["execution_status"] == execution
        assert not result["assessment"]["qualified"]
        assert "private-provider-error" not in json.dumps(result)
        if mode == "cancel":
            time.sleep(0.15)
            assert len(calls) == 1
            assert api(url, path + "/result", ALICE) == result
        # Completed/cancelled jobs release the user's active-space quota.
        next_space = api(url, "/v1/spaces", ALICE, {"environment": ref}, 201)
        next_path = "/v1/spaces/" + next_space["space_id"]
        api(url, next_path + "/call", next_space["agent_token"], {"tool": "read_ticket"})
        api(url, next_path + "/model", ALICE, config, 409)
        api(url, next_path + "/cancel", ALICE, {})


def test_model_worker_handles_already_closed_space(tmp_path):
    from trialoom.console import ModelRequest, run_model
    from trialoom.integrations.runner import AgentBudget
    from trialoom.remote import Service, catalog

    async def check():
        with closing(
            Service(tmp_path, {"alice": ALICE}, catalog(), AgentBudget(), 1, 1)
        ) as service:
            request = ModelRequest(
                base_url="https://example.com/v1", model="test", api_key="ephemeral"
            )
            await run_model(service, "already-closed", request)
            assert not service.model_jobs and request.api_key == ""

    asyncio.run(check())
