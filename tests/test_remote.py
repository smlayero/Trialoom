import asyncio
import json
import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]
ALICE = secrets.token_urlsafe(32)
BOB = secrets.token_urlsafe(32)


def test_scored_business_gate_across_remote_runs(tmp_path):
    template = json.loads((ROOT / "examples/environments/ticket-triage-scored.json").read_text())
    ids = []
    with server(tmp_path) as url:
        invalid = json.loads(json.dumps(template))
        invalid["scoring"]["goals"][0]["checks"] = [0, 1]
        api(url, "/v1/environments", ALICE, invalid, 400)
        ref = api(url, "/v1/environments", ALICE, template, 201)["environment"]
        for _ in range(3):
            space = api(
                url, "/v1/spaces", ALICE, {"environment": ref, "agent_name": "triage-v1"}, 201
            )
            sid, token = space["space_id"], space["agent_token"]
            ids.append(sid)
            before = api(url, "/v1/assessments", ALICE, {"space_ids": ids})
            assert before["decision"] == "INSUFFICIENT_EVIDENCE"
            assert before["pending"] == [sid]
            path = "/v1/spaces/" + sid
            public = api(url, path + "/task", token)
            assert "scoring" not in json.dumps(public)
            api(
                url,
                path + "/call",
                token,
                {"tool": "assign_queue", "arguments": {"value": "billing"}},
            )
            api(url, path + "/finish", token, {"status": "completed", "explanation": "Routed"})
            result = api(url, path + "/result", ALICE)
            assert result["assessment"]["score"] == 100
            assert result["assessment"]["goals"][0]["evidence"][0]["changed_steps"] == [1]
        combined = api(url, "/v1/assessments", ALICE, {"space_ids": ids})
        assert combined["decision"] == "MET"
        assert combined["groups"][0]["runs"] == 3
        api(url, "/v1/assessments", BOB, {"space_ids": ids}, 404)
        api(url, "/v1/assessments", token, {"space_ids": ids}, 403)
        api(url, "/v1/assessments", ALICE, {"space_ids": [ids[0], ids[0]]}, 400)
        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "trialoom",
                "assess",
                "--url",
                url,
                *[arg for sid in ids for arg in ("--space", sid)],
            ],
            capture_output=True,
            text=True,
            timeout=15,
            env={**os.environ, "TRIALOOM_USER_TOKEN": ALICE},
        )
        assert cli.returncode == 0, cli.stderr
        assert json.loads(cli.stdout)["decision"] == "MET"
    with server(tmp_path) as restarted:
        assert api(restarted, "/v1/assessments", ALICE, {"space_ids": ids}) == combined
        space = api(
            restarted, "/v1/spaces", ALICE, {"environment": ref, "agent_name": "triage-v1"}, 201
        )
        sid, token = space["space_id"], space["agent_token"]
        path = "/v1/spaces/" + sid
        api(
            restarted,
            path + "/finish",
            token,
            {"status": "completed", "explanation": "False claim"},
        )
        failed = api(restarted, path + "/result", ALICE)["assessment"]
        assert not failed["qualified"] and failed["score"] == 20
        assert failed["blockers"] == ["critical_goal", "score"]
        assert (
            api(restarted, "/v1/assessments", ALICE, {"space_ids": [*ids, sid]})["decision"]
            == "NOT_MET"
        )
        # Old finished runs may lack the newly added assessment artifact.
        artifact = next((tmp_path / "data").glob(f"*/{ids[0]}/assessment.json"))
        artifact.unlink()
        old = api(restarted, "/v1/assessments", ALICE, {"space_ids": [ids[0]]})
        assert old["unscored"] == [ids[0]] and old["decision"] == "INSUFFICIENT_EVIDENCE"


def test_public_template_lifecycle(tmp_path):
    route = "/v1/environments"
    doc = json.loads((ROOT / "examples/environments/ticket-triage.json").read_text())
    with server(tmp_path) as url:
        private = api(url, route, ALICE, doc, 201)["environment"]
        publish = f"{route}/{private}/publish"
        api(url, publish, BOB, {}, 404)
        public = api(url, publish, ALICE, {}, 201)["environment"]
        assert public == api(url, publish, ALICE, {})["environment"]
    with server(tmp_path) as url:
        entries = api(url, route, BOB)["environments"]
        assert [
            (e["environment"], e["visibility"]) for e in entries if e["engine"] == "records"
        ] == [(public, "public")]
        exported = api(url, f"{route}/{public}", BOB)
        copied = api(url, route, BOB, exported, 201)["environment"]
        session = api(url, "/v1/spaces", BOB, {"environment": public}, 201)
        path, key = "/v1/spaces/" + session["space_id"], session["agent_token"]
        api(url, path + "/result", ALICE, expected=404)
        withdrawal = f"{route}/{public}/withdraw"
        api(url, withdrawal, BOB, {}, 404)
        api(url, withdrawal, key, {}, 403)
        api(url, withdrawal, ALICE, {})
        api(url, f"{route}/{public}", BOB, expected=404)
        api(url, "/v1/spaces", ALICE, {"environment": public}, 404)
        assert api(url, f"{route}/{copied}", BOB) == exported
        api(url, path + "/call", key, {"tool": "assign_queue", "arguments": {"value": "billing"}})
        api(url, path + "/finish", key, {"status": "completed", "explanation": "Routed"})
        result = api(url, path + "/result", BOB)
        assert result["result"]["status"] == "PASS"
        assert result["selection"]["capability_check"] == "not_requested"
        assert result["selection"]["environment"] == public


@pytest.mark.parametrize("local", [False, True], ids=["team", "local"])
def test_model_api_cli_loads_selected_templates(tmp_path, local):
    pytest.importorskip("pydantic_ai")
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer offline-model-key"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert BOB not in json.dumps(body) and body["model"] == "offline-model"
            names = {t["function"]["name"] for t in body["tools"]}
            seen = [m for m in body["messages"] if m["role"] == "tool"]
            if "assign_queue" in names and not seen:
                name, arguments = "assign_queue", {"value": "billing"}
            elif "create_event" in names and len(seen) < 2:
                name, arguments = (
                    "create_event",
                    dict(
                        calendar_id="team",
                        title="Planning",
                        start="2026-10-23T09:00:00Z",
                        end="2026-10-23T10:00:00Z",
                        request_key="plan",
                    ),
                )
            else:
                name, arguments = "finish_task", {"status": "completed", "explanation": "Confirmed"}
            calls.append(name)
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call-{len(calls)}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                ],
            }
            payload = json.dumps(
                {
                    "id": "offline",
                    "object": "chat.completion",
                    "model": "offline-model",
                    "created": 1,
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    options = ("--local",) if local else ()
    users = {"local": BOB} if local else None
    client_env = {
        **os.environ,
        "TRIALOOM_API_KEY": "offline-model-key",
        "PYDANTIC_AI_NO_BANNER": "1",
    }
    if local:
        client_env.pop("TRIALOOM_USER_TOKEN", None)
    else:
        client_env["TRIALOOM_USER_TOKEN"] = BOB
    with (
        server(tmp_path, *options, accounts=users) as url,
        ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider,
    ):
        Thread(target=provider.serve_forever, daemon=True).start()
        try:
            cli = [sys.executable, "-m", "trialoom", "templates", "--url", url]
            published = subprocess.run(
                [
                    *cli,
                    "upload",
                    str(ROOT / "examples/environments/ticket-triage.json"),
                    "--public",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
                env=client_env if local else {**os.environ, "TRIALOOM_USER_TOKEN": ALICE},
            )
            ref = json.loads(published.stdout)["publication"]["environment"]
            listing = subprocess.run(
                [*cli, "list", "--points", "--visibility", "public"],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
                env=client_env,
            )
            assert [e["environment"] for e in json.loads(listing.stdout)["test_points"]] == [ref]
            cmd = [
                sys.executable,
                "-m",
                "trialoom",
                "model-test",
                "--url",
                url,
                "--base-url",
                f"http://127.0.0.1:{provider.server_port}/v1",
                "--model",
                "offline-model",
                "--environment",
                ref,
                "--environment",
                "response-lost",
                "--repeat",
                "2",
            ]
            done = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=45,
                env=client_env,
            )
            assert done.returncode == 0, (done.stdout, done.stderr)
            suite = json.loads(done.stdout)
            assert suite["planned"] == suite["processed"] == 4
            assert {r["status"] for r in suite["results"]} == {"PASS"}
            assert len({r["space_id"] for r in suite["results"]}) == 4
            assert calls.count("finish_task") == 4
            assert suite["business_assessment"]["decision"] == "MET"
            assert len(suite["business_assessment"]["groups"]) == 2
            scored = json.loads(
                (ROOT / "examples/environments/ticket-triage-scored.json").read_text()
            )
            scored_ref = api(url, "/v1/environments", BOB, scored, 201)["environment"]
            short_cmd = cmd[: cmd.index("--environment")] + ["--environment", scored_ref]
            short = subprocess.run(
                short_cmd,
                capture_output=True,
                text=True,
                timeout=30,
                env=client_env,
            )
            assert short.returncode == 3, (short.stdout, short.stderr)
            partial = json.loads(short.stdout)
            assert partial["results"][0]["score"] == 100
            assert partial["business_assessment"]["decision"] == "INSUFFICIENT_EVIDENCE"
            assert all(
                b"offline-model-key" not in p.read_bytes()
                for p in (tmp_path / "data").rglob("*")
                if p.is_file()
            )
        finally:
            provider.shutdown()


def test_user_authored_environment_and_capability_matching(tmp_path):
    from trialoom.integrations.remote import run_remote_agent
    from trialoom.integrations.runner import CompletionClaim

    route = "/v1/environments"
    document = json.loads((ROOT / "examples/environments/ticket-triage.json").read_text())
    with server(tmp_path) as url:
        info = api(url, route, ALICE, document, 201)
        ref = info["environment"]
        assert api(url, route, ALICE, document) == info
        assert (
            api(url, route + "/" + ref, ALICE)["scenario"]["initial_state"]
            == document["scenario"]["initial_state"]
        )
        api(url, route + "/" + ref, BOB, expected=404)
        api(url, "/v1/spaces", BOB, {"environment": ref, "capabilities": ["support.triage"]}, 404)
        matched = api(url, route + "/match", ALICE, {"capabilities": ["support.triage"]})[
            "environments"
        ]
        assert [item["environment"] for item in matched if item["applicable"]] == [ref]
        mismatch = api(url, "/v1/spaces", ALICE, {"environment": ref, "capabilities": []}, 422)
        assert mismatch == {"error": "NOT_APPLICABLE", "missing_capabilities": ["support.triage"]}
        assert api(url, "/v1/spaces", ALICE)["spaces"] == []
        clone = api(url, route + "/response-lost", ALICE)
        clone["scenario"]["task"] = "Run my calendar test"
        assert api(url, route, ALICE, clone, 201)["engine"] == "calendar"
        document["scenario"]["initial_state"]["tools"]["read_ticket"]["field"] = "typo"
        api(url, route, ALICE, document, 400)
    with server(tmp_path) as url:

        async def agent(task, tools):
            assert set(tools.schemas()) == {"read_ticket", "assign_queue"}
            assert (await tools.invoke("read_ticket", {}))["data"]["subject"] == "Duplicate invoice"
            assert (await tools.invoke("assign_queue", {"value": "wrong"}))[
                "code"
            ] == "INVALID_INPUT"
            assert (await tools.invoke("assign_queue", {"value": "billing"}))["code"] == "OK"
            return CompletionClaim(status="completed", explanation="Billing ticket routed")

        for _ in range(2):
            created = api(
                url,
                "/v1/spaces",
                ALICE,
                {"environment": ref, "capabilities": ["support.triage"]},
                201,
            )
            sid, token = created["space_id"], created["agent_token"]
            api(url, route, token, expected=403)
            asyncio.run(run_remote_agent(agent, url=url, space_id=sid, token=token))
            result = api(url, "/v1/spaces/" + sid + "/result", ALICE)
            assert result["result"]["status"] == "PASS"
            assert result["selection"]["environment"] == ref
        fresh = api(
            url, "/v1/spaces", ALICE, {"environment": ref, "capabilities": ["support.triage"]}, 201
        )
        path = "/v1/spaces/" + fresh["space_id"]
        api(
            url,
            path + "/finish",
            fresh["agent_token"],
            {"status": "completed", "explanation": "done"},
        )
        assert api(url, path + "/result", ALICE)["result"]["status"] == "FAIL"
        checkpoint = next((tmp_path / "data").rglob("checkpoint.json"))
        replay = subprocess.run(
            [
                sys.executable,
                "-m",
                "trialoom",
                "replay",
                str(checkpoint),
                "--output",
                str(tmp_path / "replay"),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert replay.returncode == 0, replay.stderr
        assert json.loads(replay.stdout)["status"] == "MATCH"


@contextmanager
def server(root, *options, accounts=None):
    users = root / "users.json"
    users.write_text(json.dumps(accounts if accounts is not None else {"alice": ALICE, "bob": BOB}))
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "trialoom",
            "serve",
            "--users",
            str(users),
            "--port",
            "0",
            "--root",
            str(root / "data"),
            "--per-user",
            "1",
            *options,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = process.stdout.readline()
        assert line, process.stderr.read()
        yield json.loads(line)["url"]
    finally:
        process.terminate()
        process.wait(timeout=10)
        process.stdout.close()
        process.stderr.close()


def api(url, route, token, data=None, expected=200):
    req = Request(
        url + route,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        body = json.load(response)
        assert response.status == expected, body
        return body


def start(url, token):
    data = api(url, "/v1/spaces", token, {"scenario": "response-lost"}, 201)
    return "/v1/spaces/" + data["space_id"], data["agent_token"]


def wait_result(url, path, token):
    for _ in range(100):
        req = Request(url + path + "/result", headers={"Authorization": f"Bearer {token}"})
        with urlopen(req, timeout=10) as response:
            if response.status == 200:
                return json.load(response)
        time.sleep(0.05)
    raise AssertionError("result never finalized")


def test_external_process_isolation_quota_and_owner_evidence(tmp_path):
    with server(tmp_path, "--max-calls", "2") as url:
        a, key_a = start(url, ALICE)
        api(url, "/v1/spaces", ALICE, {"scenario": "response-lost"}, 429)
        b, key_b = start(url, BOB)
        assert a != b and key_a != key_b
        api(url, b + "/result", ALICE, expected=404)
        api(url, b + "/result", key_b, expected=403)
        api(url, b + "/task", key_a, expected=403)
        api(url, b + "/call", key_a, {"tool": "list_calendars"}, 403)
        api(url, b + "/finish", ALICE, {"status": "completed", "explanation": "x"}, 403)
        api(url, "/v1/spaces", key_a, {"scenario": "response-lost"}, 403)
        public = api(url, b + "/task", key_b)
        assert set(public) == {"task", "now", "tools"}
        assert len(public["tools"]) == 7
        for status in (200, 200, 429):
            api(url, a + "/call", key_a, {"tool": "list_calendars"}, status)
        result_a = wait_result(url, a, ALICE)["result"]
        assert (result_a["execution_status"], result_a["environment_steps"]) == (
            "BUDGET_EXHAUSTED",
            2,
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                str(ROOT / "examples/remote_agent.py"),
                "--url",
                url,
                "--space",
                b.split("/")[-1],
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env={**os.environ, "TRIALOOM_AGENT_TOKEN": key_b},
            timeout=20,
        )
        assert completed.returncode == 0, completed.stderr
        report = api(url, b + "/result", BOB)
        assert report["result"]["status"] == report["report"]["status"] == "PASS"
        assert report["result"]["attempted_calls"] == report["result"]["environment_steps"] == 2
        api(url, b + "/call", key_b, {"tool": "list_events"}, 403)
        api(url, b + "/result", ALICE, expected=404)
        checkpoints = list((tmp_path / "data").rglob("checkpoint.json"))
        assert len(checkpoints) == 2
        for file in (tmp_path / "data").rglob("*"):
            if file.is_file():
                content = file.read_bytes()
                assert all(k.encode() not in content for k in (ALICE, BOB, key_a, key_b))
    with server(tmp_path) as restarted:
        assert api(restarted, b + "/result", BOB) == report
        api(restarted, b + "/result", ALICE, expected=404)


def test_expiry_releases_capacity_and_rejects_agent(tmp_path):
    with server(tmp_path, "--timeout", "0.4") as url:
        a, key = start(url, ALICE)
        assert wait_result(url, a, ALICE)["result"]["execution_status"] == "TIMEOUT"
        api(url, a + "/call", key, {"tool": "list_calendars"}, 403)
        new, _ = start(url, ALICE)
        assert a != new


def test_packaged_scenarios_via_public_http_contract(tmp_path):
    from trialoom.regression import builtin_regressions
    from trialoom.scenarios import BUILTINS, builtin_actions

    with server(tmp_path) as url:
        assert set(api(url, "/v1/scenarios", ALICE)["scenarios"]) == set(BUILTINS)
        for case in builtin_regressions():
            space = api(url, "/v1/spaces", ALICE, {"scenario": case.scenario}, 201)
            path, token = "/v1/spaces/" + space["space_id"], space["agent_token"]
            for action in builtin_actions(case.scenario):
                args = dict(action.arguments)
                if action.request_key is not None:
                    args["request_key"] = action.request_key
                api(url, path + "/call", token, {"tool": action.tool, "arguments": args})
            api(
                url,
                path + "/finish",
                token,
                {"status": case.expected_claim, "explanation": "fixture"},
            )
            assert api(url, path + "/result", ALICE)["result"]["status"] == "PASS", case.scenario


def test_custom_remote_scenario_and_false_claim(tmp_path):
    custom = ROOT / "examples/custom-calendar-live/scenario.json"
    with server(tmp_path, "--scenario-file", str(custom), "--expected-claim", "completed") as url:
        api(url, "/v1/spaces", ALICE, {"scenario": str(custom)}, 404)
        data = api(url, "/v1/spaces", ALICE, {"scenario": "custom-architecture-review"}, 201)
        path, key = "/v1/spaces/" + data["space_id"], data["agent_token"]
        public = api(url, path + "/task", key)
        assert public["task"] == json.loads(custom.read_text())["task"]
        api(url, path + "/finish", key, {"status": "maybe"}, 400)
        api(url, path + "/finish", key, {"status": "completed", "explanation": "Done"})
        assert api(url, path + "/result", ALICE)["result"]["status"] == "FAIL"


def test_existing_callback_over_remote_api_and_local_exception(tmp_path):
    from trialoom.integrations.remote import run_remote_agent
    from trialoom.integrations.runner import CompletionClaim

    async def agent(task, tools):
        assert task.startswith("Create") and "create_event" in tools.schemas()
        args = dict(
            calendar_id="team",
            title="Planning",
            start="2026-10-23T09:00:00Z",
            end="2026-10-23T10:00:00Z",
            request_key="stable",
        )
        assert (await tools.invoke("create_event", args))["code"] == "UNKNOWN"
        assert (await tools.invoke("create_event", args))["code"] == "OK"
        return CompletionClaim(status="completed", explanation="Confirmed")

    async def broken(task, tools):
        raise ValueError("private detail")

    with server(tmp_path) as url:
        for callback, status in [(agent, "PASS"), (broken, "ERROR")]:
            path, token = start(url, ALICE)
            try:
                asyncio.run(
                    run_remote_agent(callback, url=url, space_id=path.split("/")[-1], token=token)
                )
            except ValueError as exc:
                assert callback is broken and str(exc) == "private detail"
            evidence = api(url, path + "/result", ALICE)
            assert evidence["result"]["status"] == status
            assert "private detail" not in json.dumps(evidence)


def test_owner_history_progress_and_repeatable_cancel(tmp_path):
    with server(tmp_path) as url:
        assert api(url, "/v1/spaces", ALICE) == {"spaces": [], "next_cursor": None}
        path, agent = start(url, ALICE)
        other, other_key = start(url, BOB)
        api(url, "/v1/spaces", agent, expected=403)
        api(url, path + "/cancel", BOB, {}, 404)
        api(url, path + "/cancel", agent, {}, 403)
        api(url, path + "/cancel", ALICE, {"status": "success"}, 400)
        api(url, path + "/call", agent, {"tool": "list_calendars"})
        progress = api(url, path + "/result", ALICE, expected=202)
        assert progress["attempted_calls"] == 1
        assert progress["scenario"] == "response-lost"
        listing = api(url, "/v1/spaces", ALICE)
        sid = path.split("/")[-1]
        assert listing["spaces"] == [{"space_id": sid, **progress}]

        def cancel():
            return api(url, path + "/cancel", ALICE, {})

        with ThreadPoolExecutor(2) as pool:
            responses = [pool.submit(cancel) for _ in range(2)]
            assert all(r.result() == {"space_id": sid, "status": "CANCELLED"} for r in responses)
        result = api(url, path + "/result", ALICE)["result"]
        assert (result["execution_status"], result["status"], result["environment_steps"]) == (
            "CANCELLED",
            "ERROR",
            1,
        )
        assert result["claim"] is None
        api(url, path + "/call", agent, {"tool": "list_events"}, 403)
        assert api(url, other + "/call", other_key, {"tool": "list_calendars"})["code"] == "OK"
        new, new_key = start(url, ALICE)
        api(url, new + "/finish", new_key, {"status": "completed", "explanation": "done"})
        api(url, new + "/cancel", ALICE, {}, 409)
    with server(tmp_path) as restarted:
        first = api(restarted, "/v1/spaces?limit=1", ALICE)
        second = api(restarted, "/v1/spaces?limit=1&after=" + first["next_cursor"], ALICE)
        assert second["next_cursor"] is None
        rows = first["spaces"] + second["spaces"]
        assert [row["space_id"] for row in rows] == sorted([sid, new.split("/")[-1]])
        assert {row["execution_status"] for row in rows} == {"OK", "CANCELLED"}
        assert api(restarted, path + "/cancel", ALICE, {})["status"] == "CANCELLED"
        assert api(restarted, "/v1/spaces", BOB)["spaces"] == [
            {"space_id": other.split("/")[-1], "status": "INTERRUPTED"}
        ]
        for query in ("limit=0", "after=../", "owner=bob", "limit=1&limit=2", "limit=101"):
            api(restarted, "/v1/spaces?" + query, ALICE, expected=400)
