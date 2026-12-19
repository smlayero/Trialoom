"""Static console and ephemeral model clients for the locally managed test service."""

import asyncio
import html
import json
import secrets
from importlib import import_module
from importlib.resources import files
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError

from pydantic import Field, JsonValue

from trialoom.community import OFFICIAL_COMMUNITY, community_origin
from trialoom.contracts import Observation
from trialoom.contracts.http import ApiError
from trialoom.contracts.models import StrictModel
from trialoom.integrations.calendar import CalendarTools
from trialoom.integrations.model_test import make_model_callback
from trialoom.integrations.remote import RemoteHTTP, check_base_url

if TYPE_CHECKING:
    from trialoom.remote import Service

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/console": ("index.html", "text/html; charset=utf-8"),
    "/console/": ("index.html", "text/html; charset=utf-8"),
    "/console/fold.svg": ("fold.svg", "image/svg+xml"),
    "/console/landscape.svg": ("landscape.svg", "image/svg+xml"),
    "/console/studies.svg": ("studies.svg", "image/svg+xml"),
    "/console/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/console/instruments.js": ("instruments.js", "text/javascript; charset=utf-8"),
    "/console/test-rig.webp": ("test-rig.webp", "image/webp"),
    "/console/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/console/seed.json": ("seed.json", "application/json"),
    "/console/environment-handbook.md": ("environment-handbook.md", "text/markdown; charset=utf-8"),
}


def asset(path: str) -> tuple[bytes, str] | None:
    item = ASSETS.get(path.partition("?")[0])
    if item is None:
        return None
    name, content_type = item
    data = files("trialoom").joinpath("web", "dist", name).read_bytes()
    if name == "index.html":
        # Keep navigation in the same community that supplies pinned releases.
        try:
            origin = community_origin()
        except ValueError:
            origin = ""  # Invalid settings must not prevent the console from loading.
        if origin:
            data = data.replace(
                f"{OFFICIAL_COMMUNITY}/community".encode(),
                html.escape(origin).encode() + b"/community",
            )
    return data, content_type


class ModelRequest(StrictModel):
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=128)
    api_key: str = Field(min_length=1, max_length=4096, repr=False)
    max_requests: int = Field(default=8, ge=1, le=32)

    def validate_connection(self) -> None:
        check_base_url(self.base_url)
        if self.base_url.rstrip("/").endswith("/chat/completions"):
            raise ValueError("Provide the base URL before /chat/completions")
        if not self.model.strip() or not self.api_key.strip():
            raise ValueError("Model and API key cannot be blank")
        import_module("pydantic_ai")
        import_module("openai")


async def check_model(body: object) -> dict[str, Any]:
    """One bounded provider request with a harmless tool; never allocate a test space."""
    request = ModelRequest.model_validate(body)
    try:
        request.validate_connection()
    except ModuleNotFoundError:
        request.api_key = ""
        return {"ready": False, "code": "ADAPTER_NOT_INSTALLED"}
    nonce = secrets.token_hex(8)
    payload = {
        "model": request.model,
        "messages": [{"role": "user", "content": "Call trialoom_connection_check with the nonce."}],
        "max_tokens": 256,
        "stream": False,
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "trialoom_connection_check",
                    "description": "Harmless connection check; no business operation is performed.",
                    "parameters": {
                        "type": "object",
                        "properties": {"nonce": {"type": "string", "enum": [nonce]}},
                        "required": ["nonce"],
                        "additionalProperties": False,
                    },
                },
            }
        ],
    }
    try:
        client = RemoteHTTP(request.base_url, request.api_key)
        response = await asyncio.to_thread(client.request, "chat/completions", payload)
        for call in response["choices"][0]["message"].get("tool_calls", []):
            function = call["function"]
            if function["name"] == "trialoom_connection_check" and json.loads(
                function["arguments"]
            ) == {"nonce": nonce}:
                return {"ready": True, "code": "READY", "tool_call_check": "passed"}
        return {"ready": False, "code": "TOOL_CALL_NOT_CONFIRMED", "tool_call_check": "unconfirmed"}
    except HTTPError as exc:
        status = exc.code
        exc.close()
        code = (
            "MODEL_CREDENTIAL_REJECTED"
            if status in {401, 403}
            else "MODEL_RATE_LIMITED"
            if status == 429
            else "MODEL_REQUEST_REJECTED"
        )
        return {"ready": False, "code": code, "http_status": status}
    except OSError:
        return {"ready": False, "code": "MODEL_UNREACHABLE"}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {"ready": False, "code": "INVALID_MODEL_RESPONSE"}
    finally:
        request.api_key = ""


async def run_model(service: "Service", sid: str, request: ModelRequest) -> None:
    space = service.spaces.get(sid)
    job = service.jobs.get(sid)
    task: asyncio.Task[Any] | None = None
    try:
        if space is None or job is None:
            return
        openai = import_module("openai")
        model_class = import_module("pydantic_ai.models.openai").OpenAIChatModel
        provider = import_module("pydantic_ai.providers.openai").OpenAIProvider
        profile = import_module("pydantic_ai.profiles.openai").OpenAIModelProfile
        async with openai.AsyncOpenAI(
            api_key=request.api_key, base_url=request.base_url, max_retries=0, timeout=45
        ) as client:
            model = model_class(
                request.model,
                provider=provider(openai_client=client),
                profile=profile(openai_supports_strict_tool_definition=False),
            )
            callback = make_model_callback(model, request.max_requests)
            if space.tools is None:
                return
            tools = space.tools

            async def invoke(
                tool: str,
                arguments: dict[str, JsonValue] | None = None,
                *,
                request_key: str | None = None,
            ) -> Observation:
                async with space.lock:
                    if space.tools is None or space.completion.done():
                        raise RuntimeError("Space closed")
                    space.attempted_calls += 1
                    args = dict(arguments or {})
                    if request_key is not None:
                        args["request_key"] = request_key
                    return Observation.model_validate(await tools.invoke(tool, args))

            guarded_tools = CalendarTools(
                invoke,
                catalog={
                    name: (tools.descriptions()[name], schema)
                    for name, schema in tools.schemas().items()
                },
            )
            public_task = f"Current time: {space.task.scenario.now}\nTask: {space.task.public}"
            task = asyncio.create_task(callback(public_task, guarded_tools))
            done, _ = await asyncio.wait({task, job}, return_when=asyncio.FIRST_COMPLETED)
            if job in done:
                return
            claim = task.result()
            async with space.lock:
                if space.tools is not None and not space.completion.done():
                    space.completion.set_result(claim)
            await asyncio.shield(job)
    except Exception as exc:
        if space is not None and job is not None:
            async with space.lock:
                if space.tools is not None and not space.completion.done():
                    space.completion.set_exception(exc)
            await asyncio.gather(job, return_exceptions=True)
    finally:
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        service.model_jobs.pop(sid, None)
        request.api_key = ""


async def start_model(service: "Service", owner: str, sid: str, body: object) -> dict[str, str]:
    space = service.spaces.get(sid)
    if space is None or space.owner != owner:
        raise ApiError(404, "Unknown active space")
    request = ModelRequest.model_validate(body)
    try:
        request.validate_connection()
    except ModuleNotFoundError as exc:
        raise ApiError(503, "Install trialoom[agent] to use model API testing") from exc
    async with space.lock:
        if service.stopping:
            raise ApiError(503, "Service is shutting down")
        if sid in service.model_jobs or space.completion.done() or space.tools is None:
            raise ApiError(409, "Model execution already started or space closed")
        if space.attempted_calls:
            raise ApiError(409, "Start the model in a fresh space")
        service.model_jobs[sid] = asyncio.create_task(run_model(service, sid, request))
    return {"status": "RUNNING"}
