"""Run an existing Trialoom agent callback on the caller's computer over HTTP."""

import asyncio
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    OpenerDirector,
    ProxyHandler,
    Request,
    build_opener,
)

from pydantic import JsonValue

from trialoom.contracts import Observation
from trialoom.contracts.http import MAX_REQUEST_BYTES as MAX_REQUEST_BYTES
from trialoom.contracts.http import encode_request as encode_request
from trialoom.integrations.calendar import CalendarTools
from trialoom.integrations.runner import AgentCallback, CompletionClaim


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:
        return None


def check_base_url(url: str) -> None:
    address = urlsplit(url)
    loopback = address.scheme == "http" and address.hostname in {"localhost", "127.0.0.1", "::1"}
    if not (loopback or address.scheme == "https") or not address.hostname:
        raise ValueError("Use HTTPS or a loopback HTTP address")
    if address.username or address.password or address.query or address.fragment:
        raise ValueError("Use a base URL without credentials, query or fragment")


def public_opener(origin: str) -> OpenerDirector:
    """Use normal HTTPS proxy settings for public data. Keep localhost traffic local."""
    check_base_url(origin)
    address = urlsplit(origin)
    local = address.hostname in {"localhost", "127.0.0.1", "::1"}
    return build_opener(ProxyHandler({}) if local else ProxyHandler(), _NoRedirect())


class RemoteHTTP:
    def __init__(self, base: str, token: str | None):
        check_base_url(base)
        self.base = base.rstrip("/")
        self.headers = {"Content-Type": "application/json"}
        if token is None:
            self.http = build_opener(ProxyHandler({}), _NoRedirect, HTTPCookieProcessor())
        else:
            self.headers["Authorization"] = f"Bearer {token}"
            self.http = build_opener(_NoRedirect)

    def request(self, route: str, payload: object = None) -> dict[str, Any]:
        body = encode_request(payload) if payload is not None else None
        req = Request(
            f"{self.base}/{route}",
            data=body,
            headers=self.headers,
        )
        with self.http.open(req, timeout=30) as response:
            result: dict[str, Any] = json.load(response)
        return result


@contextmanager
def owner_connection(base: str) -> Iterator[RemoteHTTP]:
    token = os.environ.get("TRIALOOM_USER_TOKEN", "").strip()
    if token:
        yield RemoteHTTP(base, token)
        return

    address = urlsplit(base)
    credentials = "Set TRIALOOM_USER_TOKEN in the client environment"
    if (
        address.scheme != "http"
        or address.hostname not in {"127.0.0.1", "localhost"}
        or address.path not in {"", "/"}
    ):
        raise ValueError(credentials)

    client = RemoteHTTP(base, None)
    client.headers["Origin"] = f"http://{address.netloc}"
    try:
        session = client.request("v1/session/local", {})
    except HTTPError as exc:
        with exc:
            if exc.code in (401, 403, 404):
                raise ValueError(
                    f"{credentials}, or start the loopback service with --local"
                ) from exc
            raise
    account = session.get("account")
    if not isinstance(account, dict) or not isinstance(account.get("id"), str):
        raise ValueError("The local service did not return an account")
    client.headers["X-Trialoom-Account"] = account["id"]
    try:
        yield client
    finally:
        with suppress(OSError, ValueError):
            client.request("v1/session/logout", {})


async def run_remote_agent(
    agent: AgentCallback, *, url: str, space_id: str, token: str, include_now: bool = False
) -> CompletionClaim:
    """Execute locally, relay tool calls, then submit the agent's completion claim."""
    if not re.fullmatch("[a-f0-9]{32}", space_id):
        raise ValueError("Invalid space ID")
    request = RemoteHTTP(f"{url.rstrip('/')}/v1/spaces/{space_id}", token).request

    context = await asyncio.to_thread(request, "task")

    async def call(
        tool: str, arguments: dict[str, JsonValue] | None = None, *, request_key: str | None = None
    ) -> Observation:
        args = dict(arguments or {})
        if request_key is not None:
            args["request_key"] = request_key
        reply = await asyncio.to_thread(request, "call", {"tool": tool, "arguments": args})
        return Observation.model_validate(reply)

    catalog = {item["name"]: (item["description"], item["parameters"]) for item in context["tools"]}
    try:
        task = context["task"]
        if include_now:
            task = f"Current time: {context['now']}\nTask: {task}"
        returned = await agent(task, CalendarTools(call, catalog=catalog))
        claim = CompletionClaim.model_validate(
            returned.model_dump() if isinstance(returned, CompletionClaim) else returned
        )
    except Exception:
        # Preserve the local exception even if the space has expired or the network is down.
        try:
            await asyncio.to_thread(request, "abort", {})
        except OSError:
            pass
        raise
    await asyncio.to_thread(request, "finish", claim.model_dump())
    return claim


async def run_remote_suite(
    agent: AgentCallback, *, url: str, suite_id: str, token: str, stop_on_error: bool = False
) -> list[dict[str, Any]]:
    """Connect once and run every isolated point in the selected environment test."""
    if not re.fullmatch("[a-f0-9]{32}", suite_id):
        raise ValueError("Invalid environment test ID")
    request = RemoteHTTP(f"{url.rstrip('/')}/v1/suites/{suite_id}", token).request
    results: list[dict[str, Any]] = []
    while True:
        point = await asyncio.to_thread(request, "next", {})
        if point["status"] != "RUNNING":
            return results
        try:
            claim = await run_remote_agent(
                agent,
                url=url,
                space_id=point["space_id"],
                token=point["agent_token"],
                include_now=True,
            )
            results.append({"environment": point["environment"], "claim": claim.model_dump()})
        except Exception as exc:
            results.append({"environment": point["environment"], "error_type": type(exc).__name__})
            if stop_on_error:
                return results
