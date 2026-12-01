"""Portable suite connection files and read-only client-side preflight checks."""

import asyncio
import json
import os
import sys
from contextlib import suppress
from importlib import import_module
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError

from pydantic import Field, ValidationError

from trialoom.contracts.models import StrictModel
from trialoom.integrations.remote import RemoteHTTP, check_base_url


class Connection(StrictModel):
    version: Literal[1] = 1
    url: str = Field(min_length=1, max_length=2048)
    suite_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    agent_token: str = Field(min_length=1, max_length=4096, repr=False)

    def environment(self) -> dict[str, str]:
        return {
            "TRIALOOM_URL": self.url,
            "TRIALOOM_SUITE_ID": self.suite_id,
            "TRIALOOM_AGENT_TOKEN": self.agent_token,
        }


def read_connection(path: Path | None = None) -> Connection:
    try:
        if path is None:
            value: Any = {
                "url": os.environ.get("TRIALOOM_URL", ""),
                "suite_id": os.environ.get("TRIALOOM_SUITE_ID", ""),
                "agent_token": os.environ.get("TRIALOOM_AGENT_TOKEN", ""),
            }
        else:
            with path.open("rb") as handle:
                raw = handle.read(16385)
            if len(raw) > 16384:
                raise ValueError("Connection file exceeds 16 KiB")
            value = json.loads(raw.decode("utf-8-sig"))
        config = Connection.model_validate(value)
        check_base_url(config.url)
        if not config.agent_token.isascii() or any(c.isspace() for c in config.agent_token):
            raise ValueError("Invalid token")
        return config
    except (OSError, ValueError, ValidationError):
        # Validation errors can include the input secret; never emit their text.
        raise ValueError(
            "Invalid connection configuration; check the file or environment"
        ) from None


def create_suite_connection(
    client: RemoteHTTP, request: dict[str, object], output: Path
) -> Connection:
    """Create a suite and save its agent credential in a new local file."""
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    connection = None
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            result = client.request("v1/suites", request)
            try:
                connection = Connection(
                    url=client.base, suite_id=result["suite_id"], agent_token=result["agent_token"]
                )
            except (KeyError, TypeError, ValidationError):
                raise ValueError("Invalid suite creation response") from None
            handle.write(connection.model_dump_json(indent=2) + "\n")
    except BaseException:
        with suppress(OSError):
            output.unlink()
        if connection is not None:
            with suppress(OSError, ValueError):
                client.request(f"v1/suites/{connection.suite_id}/cancel", {})
        raise
    return connection


async def check_connection(
    config: Connection, *, mcp: bool = False, python: str | None = None
) -> dict[str, Any]:
    client = RemoteHTTP(f"{config.url.rstrip('/')}/v1/suites/{config.suite_id}", config.agent_token)
    try:
        reply = await asyncio.to_thread(client.request, "check", {})
    except HTTPError as exc:
        status = exc.code
        exc.close()
        return {
            "ready": False,
            "code": "CREDENTIAL_REJECTED" if status in {401, 403} else "SERVICE_REJECTED",
            "http_status": status,
        }
    except OSError:
        return {"ready": False, "code": "SERVICE_UNREACHABLE"}
    except ValueError:
        return {"ready": False, "code": "INVALID_SERVICE_RESPONSE"}
    if (
        not isinstance(reply, dict)
        or reply.get("suite_id") != config.suite_id
        or not isinstance(reply.get("ready"), bool)
        or not isinstance(reply.get("tools"), dict)
    ):
        return {"ready": False, "code": "INVALID_SERVICE_RESPONSE"}
    result = {
        **reply,
        "code": "READY" if reply["ready"] else "SUITE_UNAVAILABLE",
        "mcp_check": "not_requested",
    }
    if not mcp or not reply["ready"]:
        return result
    try:
        sdk = import_module("mcp")
        stdio = import_module("mcp.client.stdio")
    except ModuleNotFoundError:
        return {**result, "ready": False, "code": "MCP_NOT_INSTALLED", "mcp_check": "failed"}
    try:
        params = sdk.StdioServerParameters(
            command=python or sys.executable,
            args=["-m", "trialoom", "mcp"],
            env=config.environment(),
        )
        async with asyncio.timeout(90):
            async with (
                stdio.stdio_client(params) as streams,
                sdk.ClientSession(*streams) as session,
            ):
                await session.initialize()
                listed = await session.list_tools()
                if not {"next_task", "call", "finish", "abort"}.issubset(
                    {tool.name for tool in listed.tools}
                ):
                    raise ValueError("Required MCP tools unavailable")
        return {**result, "mcp_check": "passed"}
    except Exception:
        # Protocol exceptions may contain a subprocess's diagnostics or credentials.
        return {**result, "ready": False, "code": "MCP_CHECK_FAILED", "mcp_check": "failed"}
