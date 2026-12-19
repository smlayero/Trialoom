"""Build the Compose service and verify a scored report survives container replacement."""

import json
import os
import secrets
import subprocess
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    token = secrets.token_urlsafe(32)
    env = {
        **os.environ,
        "TRIALOOM_USER_TOKEN": token,
        "TRIALOOM_ADMIN_USER": "local",
        "TRIALOOM_COMMUNITY_URL": "https://community.example",
        "TRIALOOM_PORT": "0",
    }
    project = f"trialoom-smoke-{uuid4().hex}"

    def compose(*args: str, capture: bool = False) -> str:
        result = subprocess.run(
            ["docker", "compose", "-p", project, *args],
            cwd=root,
            env=env,
            check=True,
            stdout=subprocess.PIPE if capture else None,
            text=True,
        )
        return (result.stdout or "").strip()

    http = build_opener(ProxyHandler({}))

    def account(*args: str) -> dict:
        return json.loads(
            compose("exec", "-T", "trialoom", "trialoom", "account", *args, capture=True)
        )

    def api(route: str, body: object = None, key: str = token) -> dict:
        request = Request(
            url + route,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        with http.open(request, timeout=10) as response:
            return json.load(response)

    try:
        compose("up", "--build", "-d", "--wait", "--wait-timeout", "90")
        url = "http://" + compose("port", "trialoom", "8765", capture=True)
        with http.open(url, timeout=10) as response:
            page = response.read()
            assert b"Trialoom" in page
            assert b'href="https://community.example/community"' in page
        command = compose(
            "exec",
            "-T",
            "trialoom",
            "trialoom",
            "templates",
            "import-community",
            "--help",
            capture=True,
        )
        assert "--revision" in command
        assert account("whoami")["account"]["administrator"]
        member = account("create", "docker-smoke")["account"]
        assert member in account("list")["accounts"]
        template = json.loads((root / "examples/environments/ticket-triage.json").read_text())
        ref = api("/v1/environments", template)["environment"]
        saved_template = api("/v1/environments/" + ref)
        suite = api("/v1/suites", {"environment": ref})
        route = "/v1/suites/" + suite["suite_id"]
        point = api(route + "/next", {}, suite["agent_token"])
        path = "/v1/spaces/" + point["space_id"]
        api(
            path + "/call",
            {"tool": "assign_queue", "arguments": {"value": "billing"}},
            point["agent_token"],
        )
        api(
            path + "/finish", {"status": "completed", "explanation": "Routed"}, point["agent_token"]
        )
        assert api(route + "/next", {}, suite["agent_token"])["status"] == "FINISHED"
        report = api(route + "/result")
        assert report["score"] == 100 and report["summary"]["decision"] == "MET"
        compose("up", "--force-recreate", "-d", "--wait", "--wait-timeout", "90")
        url = "http://" + compose("port", "trialoom", "8765", capture=True)
        assert api(route + "/result") == report
        assert api("/v1/environments/" + ref) == saved_template
        assert member in account("list")["accounts"]
        print("Docker console, account CLI, scoring and volume persistence passed.")
    finally:
        compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    main()
