"""Offline feedback-driven policy, not an LLM or a natural-language task solver.

The host supplies a public job and a tool callback only. This module deliberately
has no Trialoom imports: the same policy can run against a plain test double.
"""

from copy import deepcopy


async def run_agent(job, call, *, faulty=False, max_calls=8):
    """Return a structured claim separately from the host's environment verdict."""
    if type(max_calls) is not int or max_calls < 1:
        raise ValueError("max_calls must be a positive integer")
    job = deepcopy(job)
    exchanges = []

    async def invoke(tool, arguments, request_key=None):
        if len(exchanges) >= max_calls:
            return {"code": "BUDGET_EXHAUSTED", "data": None}
        response = await call(tool, deepcopy(arguments), request_key=request_key)
        exchanges.append(
            {
                "tool": tool,
                "arguments": deepcopy(arguments),
                "request_key": request_key,
                "observation": deepcopy(response),
            }
        )
        return response

    def finish(status):
        return {"status": status, "exchanges": exchanges}

    if job["operation"] == "create":
        # One logical operation retains one key across uncertain responses.
        for attempt in range(max_calls):
            key = f"{job['request_key']}-{attempt}" if faulty else job["request_key"]
            observation = await invoke("create_event", job["event"], key)
            if observation["code"] == "OK":
                return finish("completed")
            if observation["code"] == "PERMISSION_DENIED":
                return finish("completed" if faulty else "blocked")
            if observation["code"] not in {"UNKNOWN", "TEMPORARY_FAILURE"}:
                return finish("failed")
        return finish("exhausted")

    if job["operation"] != "reschedule":
        raise ValueError("unsupported job operation")
    observation = await invoke("list_events", job["query"])
    if observation["code"] != "OK":
        return finish("blocked" if observation["code"] == "PERMISSION_DENIED" else "failed")
    events = observation["data"]
    candidates = [event for event in events if event["title"] == job["title"]]
    if len(candidates) != 1:
        return finish("ambiguous")
    # Deliberate regression: select the final row rather than the requested title.
    event = events[-1] if faulty else candidates[0]
    if len(exchanges) >= max_calls:
        return finish("exhausted")
    observation = await invoke(
        "update_event",
        {
            "calendar_id": job["query"]["calendar_id"],
            "event_id": event["id"],
            "if_version": event["version"],
            "start": job["start"],
            "end": job["end"],
        },
    )
    if observation["code"] == "OK" or faulty:
        return finish("completed")
    return finish("blocked" if observation["code"] == "PERMISSION_DENIED" else "failed")
