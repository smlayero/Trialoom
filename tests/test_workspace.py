import asyncio
import json
import socket
import subprocess
import sys
from contextlib import closing

import pytest
from test_remote import ALICE, api, server

from trialoom import http_server
from trialoom.integrations.runner import AgentBudget
from trialoom.remote import ApiError, Service, catalog, serve


def workspace(path):
    return Service(path, {"alice": ALICE}, catalog(), AgentBudget(), 1, 1)


def test_exclusive_directory_is_independent_of_port_and_released_after_process_exit(tmp_path):
    root = tmp_path / "data"
    with server(tmp_path) as url:
        started = api(url, "/v1/suites", ALICE, {"environment": "expense-audit"}, 201)
        second = subprocess.run(
            [
                sys.executable,
                "-m",
                "trialoom",
                "serve",
                "--local",
                "--port",
                "0",
                "--root",
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert second.returncode == 2 and not second.stdout
        assert "--root" in json.loads(second.stderr)["message"]
        active = api(url, "/v1/suites/history", ALICE)["suites"]
        assert active[0]["suite_id"] == started["suite_id"]
        assert active[0]["status"] == "RUNNING"
    # The OS releases the lock even if the previous process did not shut down cleanly.
    with server(tmp_path) as restarted:
        assert api(restarted, "/v1/suites/history", ALICE)["suites"][0]["status"] == "INTERRUPTED"


async def test_workspace_lock_covers_initialization_aliases_and_shutdown(tmp_path):
    root = tmp_path / "data"
    with pytest.raises(ValueError, match="bearer token"):
        Service(root, {}, catalog(), AgentBudget(), 1, 1)
    with closing(workspace(root)) as first, closing(workspace(tmp_path / "other")):
        with pytest.raises(RuntimeError, match="Another Trialoom"):
            workspace(root / ".." / "data")
    with pytest.raises(ApiError) as stopped:
        await first.dispatch("GET", "/v1/accounts/me", ALICE, None)
    assert stopped.value.status == 503
    local = Service(root, {"local": ALICE}, catalog(), AgentBudget(), 1, 1, local=True)
    with pytest.raises(ValueError, match="127.0.0.1"):
        await serve(local, 0, host="0.0.0.0")
    with closing(workspace(root)):
        pass


async def test_listening_on_loopback_does_not_depend_on_reverse_dns(tmp_path, monkeypatch):
    def unexpected_lookup(*args):
        pytest.fail("A numeric bind address does not need a hostname lookup")

    monkeypatch.setattr(socket, "getfqdn", unexpected_lookup)
    monkeypatch.setattr(socket, "gethostbyaddr", unexpected_lookup)
    with (
        closing(workspace(tmp_path)) as host,
        http_server.Server(("127.0.0.1", 0), host) as listener,
    ):
        assert listener.server_name == "127.0.0.1"
        assert listener.server_port == listener.socket.getsockname()[1] > 0


async def test_shutdown_keeps_workspace_until_inflight_http_handlers_finish(tmp_path, monkeypatch):
    host = workspace(tmp_path)
    _, suite = await host.dispatch("POST", "/v1/suites", ALICE, {"environment": "support"})
    route = "/v1/suites/" + suite["suite_id"]
    await host.dispatch("POST", route + "/next", suite["agent_token"], {})
    loop = asyncio.get_running_loop()
    url = loop.create_future()
    started, release, drained = asyncio.Event(), asyncio.Event(), asyncio.Event()
    serve_forever = http_server.Server.serve_forever
    dispatch, shutdown = host.dispatch, host.shutdown

    def listen(listener):
        loop.call_soon_threadsafe(url.set_result, f"http://127.0.0.1:{listener.server_port}")
        serve_forever(listener)

    async def slow_request(*args, **kwargs):
        result = await dispatch(*args, **kwargs)
        started.set()
        await release.wait()
        return result

    async def stop_jobs():
        await shutdown()
        drained.set()

    monkeypatch.setattr(http_server.Server, "serve_forever", listen)
    monkeypatch.setattr(host, "dispatch", slow_request)
    monkeypatch.setattr(host, "shutdown", stop_jobs)
    listener = asyncio.create_task(serve(host, 0))
    try:
        async with asyncio.timeout(10):
            request = asyncio.create_task(
                asyncio.to_thread(api, await url, "/v1/accounts/me", ALICE)
            )
            await started.wait()
            listener.cancel()
            await drained.wait()
            assert not listener.done()
            with pytest.raises(RuntimeError, match="Another Trialoom"):
                workspace(tmp_path)
            release.set()
            assert "account" in await request
    finally:
        release.set()
        if not listener.cancelling():
            listener.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(listener, 10)

    with closing(workspace(tmp_path)) as restarted:
        _, row = await restarted.dispatch("GET", route + "/summary", ALICE, None)
        assert row["status"] == "INTERRUPTED"
        assert len(row["space_ids"]) == 1
