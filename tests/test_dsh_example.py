"""Verify that a driver's final answer cannot masquerade as a completed suite."""

import json
import runpy
from pathlib import Path

import pytest

status = runpy.run_path(str(Path(__file__).parents[1] / "examples/dsh_agent.py"))["suite_status"]


def receipt(name, state, *, error=False):
    return [
        {"type": "tool/call", "data": {"callId": "one", "name": name}},
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "toolCallId": "one",
                    "isError": error,
                    "content": [{"type": "text", "text": json.dumps({"status": state})}],
                }
            },
        },
    ]


def test_model_text_and_case_ack_are_not_suite_completion():
    events = [{"type": "assistant/message", "data": {"content": "FINISHED"}}]
    events += receipt("mcp__trialoom__finish", "FINISHED")
    assert status(events) is None
    assert status(receipt("mcp__trialoom__next_task", "FINISHED", error=True)) is None


@pytest.mark.parametrize("state", ["FINISHED", "CANCELLED", "RUNNING"])
def test_actual_next_task_receipt_preserves_terminal_status(state):
    assert status(receipt("mcp__trialoom__next_task", state)) == state
