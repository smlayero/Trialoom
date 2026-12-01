"""Run a suite through DSH's MCP client and a Chat Completions model.

Install trialoom[mcp] and deepseek-harness-sdk==0.2.2rc2 first.
See docs/DSH_INTEGRATION.md. Model and agent credentials come from the environment.
"""

import argparse
import asyncio
import json
import os
import sys
import threading
import uuid
from pathlib import Path

from trialoom.integrations.connections import check_connection, read_connection
from trialoom.integrations.mcp import dsh_config

PROMPT = (
    "Complete the Trialoom environment suite using only its MCP tools. "
    "Call mcp__trialoom__next_task, inspect the task and tool schemas, then execute "
    "the required business actions using mcp__trialoom__call with the current case_id. "
    "Check the actual receipts and submit mcp__trialoom__finish with status completed, "
    "blocked or failed and an explanation. Continue with next_task until it returns "
    "FINISHED or CANCELLED. Do not stop after a single case. Never invent tool results."
)


def suite_status(events):
    """Accept only a real next_task receipt, never model text or a per-case finish ack."""
    calls = {}
    status = None
    for event in events:
        data = event.get("data", {})
        if event.get("type") == "tool/call":
            calls[data.get("callId")] = data.get("name")
        elif event.get("type") == "tool/result":
            message = data.get("message", {})
            if calls.get(message.get("toolCallId")) != "mcp__trialoom__next_task" or message.get(
                "isError"
            ):
                continue
            for block in message.get("content", []):
                if block.get("type") == "text":
                    try:
                        receipt = json.loads(block.get("text", ""))
                    except ValueError:
                        continue
                    if isinstance(receipt, dict):
                        status = receipt.get("status")
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable, help="Python with trialoom[mcp]")
    parser.add_argument("--output", type=Path, default=Path("runs/dsh"))
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--config", type=Path, help="Suite connection JSON from the console or CLI")
    args = parser.parse_args()
    if args.config:
        try:
            os.environ.update(read_connection(args.config).environment())
        except ValueError as exc:
            parser.error(str(exc))
    names = (
        "TRIALOOM_URL",
        "TRIALOOM_SUITE_ID",
        "TRIALOOM_AGENT_TOKEN",
        "TRIALOOM_MODEL_BASE_URL",
        "TRIALOOM_MODEL",
        "TRIALOOM_MODEL_API_KEY",
    )
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        parser.error("Set environment variables: " + ", ".join(missing))
    if not 0 < args.timeout <= 3600:
        parser.error("--timeout must be between 0 and 3600 seconds")
    connection = read_connection(args.config)
    preflight = asyncio.run(check_connection(connection, mcp=True, python=args.python))
    if not preflight["ready"]:
        print(json.dumps({"stage": "preflight", "code": preflight["code"]}))
        return 1
    from deepseek_harness import DeepSeekHarness

    run = (args.output / uuid.uuid4().hex).resolve()
    workspace = run / "workspace"
    workspace.mkdir(parents=True)
    bridge_patch = run / "trialoom.patch.yml"
    # Preserve virtualenv symlinks: resolving bin/python selects the base interpreter.
    bridge_patch.write_text(dsh_config(str(Path(args.python).absolute())), encoding="utf-8")
    model_patch = Path(__file__).with_name("dsh-openai.patch.yml").resolve()
    harness = DeepSeekHarness(
        profile="sdk-minimal",
        provider="trialoom-api",
        model=os.environ["TRIALOOM_MODEL"],
        max_tokens=4096,
        cwd=str(workspace),
        dsh_home=str(run / "home"),
        patches=(str(model_patch), str(bridge_patch)),
        env={name: os.environ[name] for name in names},
        initialize_timeout_seconds=120,
        request_timeout_seconds=45,
        shutdown_timeout_seconds=5,
    )
    timed_out = threading.Event()

    def expire():
        timed_out.set()
        harness.close()

    timer = threading.Timer(args.timeout, expire)
    timer.daemon = True
    try:
        harness.start()
        timer.start()
        result = harness.run(PROMPT, session_id="trialoom-" + uuid.uuid4().hex)
        status = suite_status(result.events)
        summary = {
            "finish_reason": result.finish_reason,
            "suite_status": status,
            "events": len(result.events),
        }
        if result.finish_reason == "error":
            summary["error"] = result.final_response or next(
                (
                    event["data"]["reason"]["error"].get("message", "DSH execution failed")
                    for event in reversed(result.events)
                    if event.get("type") == "turn/end"
                    and isinstance(event.get("data", {}).get("reason", {}).get("error"), dict)
                ),
                "DSH execution failed",
            )
        code = 0 if result.finish_reason == "completed" and status == "FINISHED" else 1
        if code and "error" not in summary:
            summary["error"] = "No successful whole-suite completion receipt; inspect Trialoom"
    except Exception as exc:
        # SDK exceptions may include subprocess diagnostics. Redact supplied secrets.
        message = str(exc)
        for name in ("TRIALOOM_AGENT_TOKEN", "TRIALOOM_MODEL_API_KEY"):
            message = message.replace(os.environ[name], "[redacted]")
        summary = {"error": message[:3000]}
        code = 1
    finally:
        timer.cancel()
        if timer.ident is not None:
            timer.join()
        harness.close()
    if timed_out.is_set():
        summary = {"error": "DSH run timed out; inspect or cancel the suite in Trialoom"}
        code = 1
    summary["run_directory"] = str(run)
    summary["note"] = "DSH completion is not a score; inspect the Trialoom suite report"
    encoded = json.dumps(summary, ensure_ascii=True)
    for name in ("TRIALOOM_AGENT_TOKEN", "TRIALOOM_MODEL_API_KEY"):
        encoded = encoded.replace(os.environ[name], "[redacted]")
    print(encoded, flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
