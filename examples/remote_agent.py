"""External agent example. Requires only Python's standard library."""

import argparse
import json
import os
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Session:
    def __init__(self, url, space_id, token):
        self.url = f"{url.rstrip('/')}/v1/spaces/{space_id}"
        self.token = token
        self.http = build_opener(NoRedirect)

    def request(self, route, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            f"{self.url}/{route}",
            data=body,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with self.http.open(request, timeout=30) as response:
            return json.load(response)

    def call(self, tool, **arguments):
        return self.request("call", {"tool": tool, "arguments": arguments})


def planning_agent(session):
    context = session.request("task")
    print(context["task"])
    # This sample implements the response-lost task. Replace with your own agent loop.
    args = dict(
        calendar_id="team",
        title="Planning",
        start="2026-10-23T09:00:00Z",
        end="2026-10-23T10:00:00Z",
        attendees=["alice", "bob"],
        request_key="planning-1",
    )
    receipt = session.call("create_event", **args)
    if receipt["code"] == "UNKNOWN":
        receipt = session.call("create_event", **args)
    return {
        "status": "completed" if receipt["code"] == "OK" else "failed",
        "explanation": f"Final create receipt: {receipt['code']}",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--space", required=True)
    args = parser.parse_args()
    session = Session(args.url, args.space, os.environ["TRIALOOM_AGENT_TOKEN"])
    print(session.request("finish", planning_agent(session)))
