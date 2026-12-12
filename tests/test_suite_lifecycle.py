import asyncio
import json
import secrets
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from trialoom.accounts import fingerprint
from trialoom.integrations.runner import AgentBudget
from trialoom.remote import ApiError, Service

ALICE = secrets.token_urlsafe(32)
BOB = secrets.token_urlsafe(32)


def service(root):
    return Service(
        root, {"alice": ALICE, "bob": BOB}, {}, AgentBudget(), 1, 2, suite_idle_timeout=0.05
    )


async def create(host):
    _, data = await host.dispatch("POST", "/v1/suites", ALICE, {"environment": "support"})
    return "/v1/suites/" + data["suite_id"], data["agent_token"]


def assert_retired(suites):
    assert not suites.records
    assert not suites.current
    assert not suites.idle_since
    assert not suites.model_jobs


async def test_terminal_suites_evict_snapshots_and_keep_owner_only_summary(tmp_path, monkeypatch):
    with closing(service(tmp_path)) as host:
        suites = host.suites
        route, token = await create(host)
        _, running = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert running["status"] == "RUNNING" and running["completed"] == 0
        for _ in range(running["planned"]):
            _, point = await host.dispatch("POST", route + "/next", token, {})
            await host.dispatch(
                "POST",
                "/v1/spaces/" + point["space_id"] + "/finish",
                point["agent_token"],
                {"status": "completed", "explanation": "Done"},
            )
        for _ in range(2):
            assert await host.dispatch("POST", route + "/next", token, {}) == (
                200,
                {"status": "FINISHED"},
            )
            assert_retired(suites)
        _, checked = await host.dispatch("POST", route + "/check", token, {})
        assert checked["status"] == "FINISHED" and not checked["ready"]
        with pytest.raises(ApiError) as denied:
            await host.dispatch("POST", route + "/check", BOB, {})
        assert denied.value.status == 403
        for caller, status in [(BOB, 404), (token, 403)]:
            with pytest.raises(ApiError) as denied:
                await host.dispatch("GET", route + "/summary", caller, None)
            assert denied.value.status == status
        _, history = await host.dispatch("GET", "/v1/suites/history", ALICE, None)

        def unexpected_load(*args):
            pytest.fail("Polling a completed suite should read only its summary")

        monkeypatch.setattr(suites, "_read", unexpected_load)
        _, row = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert row == history["suites"][0]
        assert row["status"] == "FINISHED" and row["completed"] == running["planned"]
        assert "agent_token" not in json.dumps(row) and "test_points" not in row
        assert_retired(suites)
    with closing(service(tmp_path)) as host:
        assert await host.dispatch("GET", route + "/summary", ALICE, None) == (200, row)
        with pytest.raises(ApiError) as denied:
            await host.dispatch("POST", route + "/next", token, {})
        assert denied.value.status == 403


async def test_cancel_idle_and_shutdown_release_pending_state(tmp_path):
    with closing(service(tmp_path)) as host:
        for i in range(20):
            route, token = await create(host)
            if i == 0:
                await host.dispatch("POST", route + "/next", token, {})
            await host.dispatch("POST", route + "/cancel", ALICE, {})
            assert_retired(host.suites)
        route, token = await create(host)
        await wait_for_retirement(host.suites)
        _, summary = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert summary["stop_reason"] == "IDLE_TIMEOUT"
        route, token = await create(host)
        await host.suites.interrupt_all()
        assert_retired(host.suites)
        _, summary = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert summary["status"] == "INTERRUPTED" and summary["stop_reason"] is None
        assert len(await host.suites.history(fingerprint("alice"))) == 22


async def wait_for_retirement(suites):
    retired = asyncio.Event()
    save = suites.save

    async def track_save(suite):
        await save(suite)
        retired.set()

    with patch.object(suites, "save", track_save):
        async with asyncio.TaskGroup() as group:
            watcher = group.create_task(suites.watch_idle())
            await asyncio.wait_for(retired.wait(), timeout=5)
            watcher.cancel()
    assert_retired(suites)


async def test_failure_to_write_summary_is_atomic_and_watcher_retries(tmp_path):
    with closing(service(tmp_path)) as host, closing(sqlite3.connect(host.suites.store.path)) as db:
        route, _ = await create(host)
        db.execute(
            "CREATE TRIGGER quota BEFORE INSERT ON suite_history "
            "BEGIN SELECT RAISE(ABORT, 'storage failed'); END"
        )
        with pytest.raises(sqlite3.Error, match="storage failed"):
            await host.dispatch("POST", route + "/cancel", ALICE, {})
        assert len(host.suites.records) == 1
        assert (
            json.loads(db.execute("SELECT body FROM suites").fetchone()[0])["status"] == "RUNNING"
        )
        assert not db.execute("SELECT 1 FROM suite_history").fetchone()
        db.execute("DROP TRIGGER quota")
        await wait_for_retirement(host.suites)
        assert (
            json.loads(db.execute("SELECT body FROM suites").fetchone()[0])["status"] == "CANCELLED"
        )
        _, data = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert data["status"] == "CANCELLED"


async def test_startup_recovers_before_history_and_backfill_does_not_modify_suites(tmp_path):
    with closing(service(tmp_path)) as host:
        route, _ = await create(host)
        # Simulate a lost process without orderly interrupt_all().
    with closing(service(tmp_path)) as host, closing(sqlite3.connect(host.suites.store.path)) as db:
        body = db.execute("SELECT body FROM suites").fetchone()[0]
        assert json.loads(body)["status"] == "INTERRUPTED"
        db.execute(
            "CREATE TRIGGER no_update BEFORE INSERT ON suites "
            "BEGIN SELECT RAISE(ABORT, 'rewrote historical body'); END"
        )
        _, row = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert row["status"] == "INTERRUPTED" and row["decision"] == "INSUFFICIENT_EVIDENCE"
        assert db.execute("SELECT body FROM suites").fetchone()[0] == body
        assert_retired(host.suites)


async def test_model_failure_discards_space_credentials_and_model_request(tmp_path, monkeypatch):
    async def fail_start(*args):
        raise RuntimeError("Simulated model startup failure")

    monkeypatch.setattr("trialoom.console.start_model", fail_start)
    with closing(service(tmp_path)) as host:
        route, _ = await create(host)
        record = next(iter(host.suites.records.values()))
        request = {"api_key": "test-only"}
        job = asyncio.create_task(host.suites.run_model(record, request))
        host.suites.model_jobs[record.suite_id] = job
        await job
        assert not request["api_key"]
        assert not host.spaces
        assert_retired(host.suites)
        _, row = await host.dispatch("GET", route + "/summary", ALICE, None)
        assert row["status"] == "ERROR"
