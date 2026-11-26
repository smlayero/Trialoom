"""Bounded raw-HTTP diagnostics for the existing synthetic calendar runs.

Uses private SDK response parsing only for diagnostics; never executes returned tools.
"""

import argparse
import asyncio
import hashlib
import json
import os
import runpy
import time
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import httpx2
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion
from pydantic_ai.messages import ModelMessagesTypeAdapter, ToolCallPart
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = runpy.run_path(str(ROOT / "examples/ling_agent.py"))


def fetch(request):
    with urlopen(request, timeout=45) as response:
        return response.status, response.headers.get("x-request-id"), response.read()


def arguments_report(body):
    rows = []
    for choice in body.get("choices", []):
        for call in choice.get("message", {}).get("tool_calls", []) or []:
            function = call.get("function", {})
            args = function.get("arguments")
            row = {"name": function.get("name"), "finish_reason": choice.get("finish_reason")}
            row["contains_markup"] = isinstance(args, str) and (
                "DSML" in args or "</parameter>" in args
            )
            try:
                parsed = json.loads(args) if isinstance(args, str) else None
                row["valid_json_object"] = isinstance(parsed, dict)
            except json.JSONDecodeError as exc:
                row["valid_json_object"] = False
                row["json_error_offset"] = exc.pos
            rows.append(row)
    return rows


async def reconstruct(source, model_name, base_url):
    """Reconstruct outbound payload with the installed agent/SDK, without networking."""
    captured = []

    def capture(request):
        captured.append(json.loads(request.content))
        return httpx2.Response(503, json={"error": {"message": "offline capture"}})

    async def no_tools(*args, **kwargs):
        raise AssertionError("Diagnostic capture must not execute tools")

    history = ModelMessagesTypeAdapter.validate_json((source / "messages.json").read_bytes())
    last = max(i for i, message in enumerate(history) if message.kind == "response")
    settings = json.loads((source / "result.json").read_text())["model_settings"]
    async with AsyncOpenAI(
        api_key="offline-placeholder",
        base_url=base_url,
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(capture)),
    ) as client:
        model = OpenAIChatModel(
            model_name,
            provider=OpenAIProvider(openai_client=client),
            profile=OpenAIModelProfile(openai_supports_strict_tool_definition=False),
        )
        agent = EXAMPLE["make_agent"](model, no_tools)
        try:
            await agent.run(message_history=history[:last], model_settings=settings)
        except Exception:
            if len(captured) != 1:
                raise
    if len(captured) != 1:
        raise RuntimeError("Expected one captured outbound request")
    return captured[0]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--source", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument(
        "--case", choices=("minimal", "conflict-context", "finish-context", "finish-context-4096")
    )
    args = parser.parse_args()
    args.provider = "openai-compatible"
    base_url, _ = EXAMPLE["provider_config"](args)
    if len(args.source) != 2:
        parser.error("Provide exactly two source runs (four diagnostic requests maximum)")
    key = os.environ.get("TRIALOOM_API_KEY", "")
    if not args.prepare_only and not key:
        parser.error("Set TRIALOOM_API_KEY")
    payloads = [
        {
            "model": args.model,
            "temperature": 0,
            "max_tokens": 2048,
            "parallel_tool_calls": False,
            "messages": [{"role": "user", "content": "Call get_event for event_id review once."}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "get_event",
                        "description": "Read an event.",
                        "parameters": {
                            "type": "object",
                            "properties": {"event_id": {"type": "string"}},
                            "required": ["event_id"],
                            "additionalProperties": False,
                        },
                    },
                }
            ],
        }
    ]
    for source in args.source:
        payloads.append(await reconstruct(source, args.model, base_url))
    limit_field = (
        "max_completion_tokens" if "max_completion_tokens" in payloads[-1] else "max_tokens"
    )
    payloads.append({**payloads[-1], limit_field: 4096})
    args.output.mkdir(parents=True, exist_ok=False)
    names = ["minimal", "conflict-context", "finish-context", "finish-context-4096"]
    summary = {
        "endpoint": base_url + "/chat/completions",
        "model": args.model,
        "versions": {p: version(p) for p in ("pydantic-ai-slim", "openai", "httpx2")},
        "sources": [str(p) for p in args.source],
        "results": [],
    }
    for name, payload in zip(names, payloads, strict=True):
        (args.output / f"{name}.request.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if args.prepare_only:
        print("Prepared four request bodies offline; no live requests")
        return
    async with AsyncOpenAI(api_key="offline-parser-only", base_url=base_url) as client:
        adapter = OpenAIChatModel(args.model, provider=OpenAIProvider(openai_client=client))
        for name, payload in zip(names, payloads, strict=True):
            if args.case and args.case != name:
                continue
            started = time.monotonic()
            row = {"case": name}
            request = Request(
                summary["endpoint"],
                data=json.dumps(payload).encode(),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                method="POST",
            )
            try:
                row["http_status"], row["request_id"], raw = await asyncio.to_thread(fetch, request)
            except HTTPError as exc:
                row["http_status"] = exc.code
                raw = exc.read()
            except (URLError, TimeoutError) as exc:
                row["error_type"] = type(exc).__name__
                raw = b""
            row["elapsed_seconds"] = round(time.monotonic() - started, 3)
            row["raw_sha256"] = hashlib.sha256(raw).hexdigest()
            safe_raw = raw.replace(key.encode(), b"[REDACTED]")
            row["credential_redacted"] = safe_raw != raw
            (args.output / f"{name}.response.json").write_bytes(safe_raw)
            try:
                body = json.loads(safe_raw)
                row["response_id"] = body.get("id")
                row["response_model"] = body.get("model")
                row["usage"] = body.get("usage")
                row["tools"] = arguments_report(body)
                completion = ChatCompletion.model_validate(body)
                parsed = adapter._process_response(completion)
                original = [
                    c.function.arguments for c in completion.choices[0].message.tool_calls or []
                ]
                processed = [p.args for p in parsed.parts if isinstance(p, ToolCallPart)]
                raw_args = [
                    c["function"]["arguments"]
                    for c in body["choices"][0]["message"].get("tool_calls", []) or []
                ]
                row["sdk_preserved_arguments"] = raw_args == original == processed
            except Exception as exc:
                row["parse_error_type"] = type(exc).__name__
            summary["results"].append(row)
            (args.output / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(json.dumps(row, ensure_ascii=True), flush=True)
            if row.get("http_status") != 200:
                break


if __name__ == "__main__":
    asyncio.run(main())
