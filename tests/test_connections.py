import asyncio
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen

import pytest
from test_environments import workflow_package
from test_mcp import create_suite
from test_remote import ALICE, BOB, api, server

from trialoom.environment_catalog import validate_environment_file
from trialoom.integrations.connections import Connection, check_connection, read_connection
from trialoom.integrations.mcp import SuiteBridge


def test_authoring_checks_full_suite_without_echoing_initial_data(tmp_path):
    package = workflow_package()
    path = tmp_path / "environment.json"
    single = {**package, "test_points": package["test_points"][:1]}
    path.write_text(json.dumps(single), encoding="utf-8")
    result = validate_environment_file(path)
    assert result["status"] == "INVALID"
    assert result["issues"][0]["path"] == "test_points"

    initial = package["test_points"][0]["definition"]["scenario"]["initial_state"]
    initial["values"]["sample"] = "do-not-echo-this-data"
    initial["tools"]["read_ticket"]["field"] = "unknown"
    path.write_text(json.dumps(package), encoding="utf-8")
    result = validate_environment_file(path)
    assert result["status"] == "INVALID"
    assert "test_points/0/definition" in str(result)
    assert "do-not-echo-this-data" not in str(result)

    path.write_text(" " * 65537, encoding="utf-8")
    assert "64 KiB" in str(validate_environment_file(path))


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["LF", "CRLF"])
async def test_downloaded_handbook_example_imports_and_runs_via_suite_bridge(tmp_path, newline):
    def download(url):
        with urlopen(url + "/console/environment-handbook.md", timeout=10) as response:
            handbook = response.read().decode("utf-8")
            return newline.join(handbook.splitlines())

    def cli(*args, token=None):
        env = dict(os.environ)
        env.pop("TRIALOOM_USER_TOKEN", None)
        if token is not None:
            env["TRIALOOM_USER_TOKEN"] = token
        return subprocess.run(
            [sys.executable, "-m", "trialoom", *args],
            capture_output=True,
            text=True,
            timeout=25,
            env=env,
        )

    with server(tmp_path) as url:
        handbook = await asyncio.to_thread(download, url)
        lines = handbook.splitlines()
        start = lines.index("~~~json") + 1
        example = "\n".join(lines[start : lines.index("~~~", start)])
        source = tmp_path / "my-environment.json"
        source.write_text(example, encoding="utf-8")
        checked = cli("templates", "validate", str(source))
        assert checked.returncode == 0, checked.stderr
        assert json.loads(checked.stdout)["test_points"] == [
            "limit-approval",
            "above-limit",
            "missing-receipt",
        ]

        uploaded = cli("templates", "--url", url, "upload", str(source), token=ALICE)
        assert uploaded.returncode == 0, uploaded.stderr
        ref = json.loads(uploaded.stdout)["environment"]
        assert ref.startswith("private:")
        api(url, f"/v1/environment-suites/{ref}", BOB, expected=404)

        output = tmp_path / "trialoom-connection-with spaces.json"
        command = ("suite-connect", "--url", url, "--environment", ref, "--output", str(output))
        denied = cli(*command, token=BOB)
        assert denied.returncode == 2 and not output.exists()
        created = cli(*command, token=ALICE)
        assert created.returncode == 0, created.stderr
        config = read_connection(output)
        assert config.suite_id == json.loads(created.stdout)["suite_id"]
        assert config.agent_token not in created.stdout + created.stderr
        assert ALICE not in output.read_text(encoding="utf-8")
        if os.name == "posix":
            assert output.stat().st_mode & 0o777 == 0o600
        assert cli(*command, token=ALICE).returncode == 2
        assert read_connection(output) == config
        assert len(api(url, "/v1/suites", ALICE)["suites"]) == 1
        assert (await check_connection(config))["ready"]
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []

        bridge = SuiteBridge(config.url, config.suite_id, config.agent_token)
        for decision in ("approved", "manual_review", "needs_receipt"):
            case = await bridge.next_task()
            cid = case["case_id"]
            assert (await bridge.call(cid, "read_claim", {}))["code"] == "OK"
            assert (await bridge.call(cid, "set_decision", {"value": decision}))["code"] == "OK"
            await bridge.close_case(cid, "finish", {"status": "completed", "explanation": decision})
        assert await bridge.next_task() == {"status": "FINISHED"}
        report = api(url, f"/v1/suites/{config.suite_id}/result", ALICE)
        assert report["qualified_points"] == 3 and report["summary"]["decision"] == "MET"


async def test_suite_preflight_is_read_only_and_scoped(tmp_path):
    with server(tmp_path) as url:
        first, bridge = create_suite(url, ALICE)
        second, _ = create_suite(url, BOB)
        config = Connection(url=url, suite_id=first["suite_id"], agent_token=first["agent_token"])
        checked = await check_connection(config)
        assert checked["ready"] and checked["capability_check"] == "unknown"
        assert checked == await check_connection(config)
        assert first["agent_token"] not in json.dumps(checked) and ALICE not in json.dumps(checked)
        assert not any(word in checked for word in ("assertions", "scoring", "agent_token"))
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []
        wrong = config.model_copy(update={"agent_token": second["agent_token"]})
        assert (await check_connection(wrong))["code"] == "CREDENTIAL_REJECTED"
        case = await bridge.next_task()
        public = api(url, "/v1/spaces/" + case["case_id"] + "/task", bridge.current["agent_token"])
        assert checked["tools"][case["environment"]] == {
            item["name"]: item["parameters"] for item in public["tools"]
        }
        before = api(url, "/v1/spaces", ALICE)
        await check_connection(config)
        assert before == api(url, "/v1/spaces", ALICE)
        api(url, "/v1/suites/" + first["suite_id"] + "/cancel", ALICE, {})
        assert (await check_connection(config))["code"] == "SUITE_UNAVAILABLE"
        assert (await check_connection(config))["ready"] is False
    with server(tmp_path) as restarted:
        config.url = restarted
        assert (await check_connection(config))["code"] == "CREDENTIAL_REJECTED"


def test_capability_match_retains_environment_level_requirements(tmp_path):
    with server(tmp_path) as url:
        package = workflow_package()
        package["required_capabilities"] = ["business.approval"]
        ref = api(url, "/v1/environments", ALICE, package, 201)["environment"]
        request = {"environment": ref, "capabilities": []}
        missing = api(url, "/v1/suites", ALICE, request, 422)["missing_capabilities"]
        assert "business.approval" in missing
        assert api(url, "/v1/suites", ALICE)["suites"] == []
        request["capabilities"] = missing
        suite = api(url, "/v1/suites", ALICE, request, 201)
        result = api(url, "/v1/suites/" + suite["suite_id"] + "/check", suite["agent_token"], {})
        assert result["capability_check"] == "matched"
        assert result["required_capabilities"] == missing
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []


def test_downloaded_config_cli_checks_mcp_without_claiming_tasks(tmp_path):
    pytest.importorskip("mcp")
    with server(tmp_path) as url:
        # Calendar and record engines both expose the same public schemas as their task endpoint.
        suite = api(url, "/v1/suites", ALICE, {"environment": "meetings"}, 201)
        config = Connection(url=url, suite_id=suite["suite_id"], agent_token=suite["agent_token"])
        path = tmp_path / "connection with spaces.json"
        path.write_text(config.model_dump_json(), encoding="utf-8-sig")
        assert read_connection(path) == config
        result = subprocess.run(
            [sys.executable, "-m", "trialoom", "connect-check", "--config", str(path), "--mcp"],
            capture_output=True,
            text=True,
            timeout=100,
        )
        assert result.returncode == 0, result.stderr
        checked = json.loads(result.stdout)
        assert checked["mcp_check"] == "passed"
        assert "request_key" in checked["tools"]["create"]["create_event"]["properties"]
        assert suite["agent_token"] not in result.stdout + result.stderr
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"url": "http://example.com"},
        {"suite_id": "invalid"},
        {"agent_token": "secret\nheader"},
        {"owner_token": "must-not-load"},
    ],
)
def test_invalid_connection_file_does_not_echo_secrets(tmp_path, change):
    value = {
        "version": 1,
        "url": "http://127.0.0.1:7324",
        "suite_id": "a" * 32,
        "agent_token": "secret-value",
        **change,
    }
    path = tmp_path / "connection.json"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="Invalid connection configuration") as error:
        read_connection(path)
    assert "secret" not in str(error.value)


def test_connection_file_size_limit(tmp_path):
    path = tmp_path / "large.json"
    path.write_text(" " * 16385)
    with pytest.raises(ValueError, match="Invalid connection"):
        read_connection(path)


async def test_network_failure_is_not_reported_as_bad_credentials(monkeypatch):
    from trialoom.integrations.remote import RemoteHTTP

    def timeout(*args):
        raise TimeoutError("private transport diagnostics")

    monkeypatch.setattr(RemoteHTTP, "request", timeout)
    config = Connection(url="http://127.0.0.1:1", suite_id="a" * 32, agent_token="secret-value")
    assert await check_connection(config) == {"ready": False, "code": "SERVICE_UNREACHABLE"}


def test_model_check_verifies_tool_receipt_and_classifies_errors(tmp_path):
    pytest.importorskip("pydantic_ai")
    mode, calls = "ok", []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            calls.append(self.path)
            assert self.headers["Authorization"] == "Bearer secret-provider-key"
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            function = request["tools"][0]["function"]
            nonce = function["parameters"]["properties"]["nonce"]["enum"][0]
            self.send_response({"auth": 401, "rate": 429, "redirect": 307}.get(mode, 200))
            if mode == "redirect":
                self.send_header("Location", "/should-not-follow")
            self.send_header("Content-Type", "application/json")
            response = {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": function["name"],
                                        "arguments": json.dumps(
                                            {"nonce": nonce if mode == "ok" else "wrong"}
                                        ),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
            if mode == "text":
                response = {"choices": [{"message": {"content": "Tool works!"}}]}
            if mode in {"auth", "rate", "redirect"}:
                response = {"error": "secret-provider-key must never be returned"}
            data = b"not JSON" if mode == "invalid" else json.dumps(response).encode()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with server(tmp_path) as url, ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        Thread(target=provider.serve_forever, daemon=True).start()
        try:
            config = {
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "probe",
                "api_key": "secret-provider-key",
            }
            for mode, expected in [
                ("ok", "READY"),
                ("text", "TOOL_CALL_NOT_CONFIRMED"),
                ("wrong", "TOOL_CALL_NOT_CONFIRMED"),
                ("auth", "MODEL_CREDENTIAL_REJECTED"),
                ("rate", "MODEL_RATE_LIMITED"),
                ("redirect", "MODEL_REQUEST_REJECTED"),
                ("invalid", "INVALID_MODEL_RESPONSE"),
            ]:
                result = api(url, "/v1/model-check", ALICE, config)
                assert result["code"] == expected
                assert result["ready"] == (mode == "ok")
                assert "secret-provider-key" not in json.dumps(result)
            suite, _ = create_suite(url, ALICE)
            api(url, "/v1/model-check", suite["agent_token"], config, 403)
            assert calls == ["/v1/chat/completions"] * 7
            assert api(url, "/v1/spaces", ALICE)["spaces"] == []
        finally:
            provider.shutdown()
