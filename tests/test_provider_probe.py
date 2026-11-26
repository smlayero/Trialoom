import json
import runpy
from pathlib import Path

import pytest

pytest.importorskip("pydantic_ai")

probe = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/probe_compatible_tools.py")
)


@pytest.mark.parametrize(
    "arguments,valid",
    [
        ('{"event_id":"review"}', True),
        ('{"status">completed</parameter>\n<｜DSML｜', False),
        ('{"status":"completed"', False),
    ],
)
async def test_raw_arguments_survive_both_sdk_layers(arguments, valid):
    from openai import AsyncOpenAI
    from openai.types.chat import ChatCompletion
    from pydantic_ai.messages import ToolCallPart
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    body = {
        "id": "offline",
        "created": 1,
        "object": "chat.completion",
        "model": "test",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "finish_task", "arguments": arguments},
                        }
                    ],
                },
            }
        ],
    }
    assert probe["arguments_report"](body)[0]["valid_json_object"] is valid
    async with AsyncOpenAI(api_key="offline", base_url="https://example.invalid/v1") as client:
        adapter = OpenAIChatModel("test", provider=OpenAIProvider(openai_client=client))
        parsed = adapter._process_response(ChatCompletion.model_validate_json(json.dumps(body)))
    assert [part.args for part in parsed.parts if isinstance(part, ToolCallPart)] == [arguments]
