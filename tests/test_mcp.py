import asyncio
import json
import subprocess
import sys
from threading import Event

import pytest
from test_environments import destinations, workflow_package
from test_remote import ALICE, BOB, api, server

from trialoom.integrations.mcp import SuiteBridge, dsh_config


def create_suite(url, owner):
    ref = api(url, "/v1/environments", owner, workflow_package(), 201)["environment"]
    suite = api(url, "/v1/suites", owner, {"environment": ref}, 201)
    return suite, SuiteBridge(url, suite["suite_id"], suite["agent_token"])


async def test_bridge_isolation_reconnect_and_completion_receipts(tmp_path):
    with server(tmp_path) as url:
        alice, first = create_suite(url, ALICE)
        bob, second = create_suite(url, BOB)
        a, b = await asyncio.gather(first.next_task(), second.next_task())
        assert a["case_id"] != b["case_id"]
        assert await first.next_task() == a
        assert not {"agent_token", "scoring", "assertions"}.intersection(a)
        assert alice["agent_token"] not in json.dumps(a)
        assert ALICE not in json.dumps(a)
        with pytest.raises(ValueError, match="not current"):
            await first.call(b["case_id"], "read_ticket", {})
        wrong = SuiteBridge(url, alice["suite_id"], bob["agent_token"])
        with pytest.raises(RuntimeError, match="HTTP 403"):
            await wrong.next_task()
        restarted = SuiteBridge(url, alice["suite_id"], alice["agent_token"])
        assert await restarted.next_task() == a
        claim = {"status": "completed", "explanation": "Deliberately skipped all writes"}
        ack = await restarted.close_case(a["case_id"], "finish", claim)
        assert await restarted.close_case(a["case_id"], "finish", claim) == ack
        with pytest.raises(ValueError, match="different completion"):
            await restarted.close_case(a["case_id"], "abort", {})
        next_case = await restarted.next_task()
        assert next_case["case_id"] != a["case_id"]
        assert await restarted.close_case(a["case_id"], "finish", claim) == ack
        with pytest.raises(ValueError, match="not current"):
            await restarted.call(a["case_id"], "read_ticket", {})
        api(url, "/v1/suites/" + alice["suite_id"] + "/cancel", ALICE, {})
        assert await restarted.next_task() == {"status": "CANCELLED"}
        assert await second.next_task() == b
        assert (await second.call(b["case_id"], "read_ticket", {}))["code"] == "OK"
        api(url, "/v1/suites/" + bob["suite_id"] + "/cancel", BOB, {})


async def test_bridge_timeout_does_not_qualify_case(tmp_path):
    with server(tmp_path, "--timeout", "0.3") as url:
        suite, bridge = create_suite(url, ALICE)
        case = await bridge.next_task()
        await asyncio.sleep(0.5)
        with pytest.raises(RuntimeError, match="HTTP 403"):
            await bridge.call(case["case_id"], "read_ticket", {})
        result = api(url, "/v1/spaces/" + case["case_id"] + "/result", ALICE)
        assert result["result"]["execution_status"] == "TIMEOUT"
        assert not result["assessment"]["qualified"]
        api(url, "/v1/suites/" + suite["suite_id"] + "/cancel", ALICE, {})


async def test_cancelled_bridge_request_keeps_lock_until_http_settles(monkeypatch):
    bridge = SuiteBridge("http://127.0.0.1:1", "a" * 32, "test-token")
    entered, release = Event(), Event()

    def delayed(route, payload):
        entered.set()
        assert release.wait(5)
        return {"status": "CANCELLED"}

    monkeypatch.setattr(bridge.suite, "request", delayed)
    pending = asyncio.create_task(bridge.next_task())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        pending.cancel()
        await asyncio.sleep(0)
        assert bridge.lock.locked()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not bridge.lock.locked()


async def test_mcp_stdio_runs_whole_suite_and_hides_credentials(tmp_path):
    mcp = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    with server(tmp_path) as url:
        suite, _ = create_suite(url, ALICE)
        params = mcp.StdioServerParameters(
            command=sys.executable,
            args=["-m", "trialoom", "mcp"],
            env={
                "TRIALOOM_URL": url,
                "TRIALOOM_SUITE_ID": suite["suite_id"],
                "TRIALOOM_AGENT_TOKEN": suite["agent_token"],
            },
        )
        async with stdio_client(params) as streams, mcp.ClientSession(*streams) as client:
            await client.initialize()
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == {"next_task", "call", "finish", "abort"}
            # DSH probes MCP discovery in a temporary process. Discovery must not start a case.
            assert api(url, "/v1/spaces", ALICE)["spaces"] == []
            invalid = await client.call_tool(
                "call", {"case_id": "not-current", "tool": "read_ticket", "arguments": {}}
            )
            assert invalid.isError
            error = invalid.content[0].text
            assert "not current" in error
            assert ALICE not in error and suite["agent_token"] not in error

            async def invoke(name, arguments=None):
                result = await client.call_tool(name, arguments or {})
                assert not result.isError, result
                text = result.content[0].text
                assert suite["agent_token"] not in text and ALICE not in text
                return json.loads(text)

            for _ in range(3):
                point = await invoke("next_task")
                assert await invoke("next_task") == point
                cid = point["case_id"]
                ticket = await invoke(
                    "call", {"case_id": cid, "tool": "read_ticket", "arguments": {}}
                )
                queue, resolution, status = destinations(ticket["data"])
                for name, value in (
                    ("assign_queue", queue),
                    ("set_resolution", resolution),
                    ("close_ticket", status),
                ):
                    receipt = await invoke(
                        "call", {"case_id": cid, "tool": name, "arguments": {"value": value}}
                    )
                    assert receipt["code"] == "OK"
                claim = {
                    "case_id": cid,
                    "status": "completed",
                    "explanation": "Verified tool receipts",
                }
                assert await invoke("finish", claim) == {"status": "FINISHED"}
                assert await invoke("finish", claim) == {"status": "FINISHED"}
            assert await invoke("next_task") == {"status": "FINISHED"}
        result = api(url, "/v1/suites/" + suite["suite_id"] + "/result", ALICE)
        assert result["score"] == 100 and result["completed"] == 3
        assert result["summary"]["decision"] == "MET"


def test_dsh_config_is_secret_free_and_cli_is_available():
    config = dsh_config(r"C:\Python with spaces\python.exe")
    assert 'command: "C:\\\\Python with spaces\\\\python.exe"' in config
    assert "!!js process.env.TRIALOOM_AGENT_TOKEN" in config
    result = subprocess.run(
        [sys.executable, "-m", "trialoom", "dsh-config"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "@deepseek-ai/dsh-mcp-client" in result.stdout
    assert "['-m', 'trialoom', 'mcp']" in result.stdout
