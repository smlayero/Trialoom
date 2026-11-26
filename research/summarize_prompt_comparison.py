"""Summarize complete, matched Ling experiment suites without model calls."""

import argparse
import json
from collections import Counter
from pathlib import Path


def summarize(baseline, candidate, dimension="prompt"):
    if dimension not in {"prompt", "policy"}:
        raise ValueError("unknown comparison dimension")
    suites = [baseline, candidate]
    controls = []
    groups = []
    for suite in suites:
        scenarios = suite["requested_scenarios"]
        count = suite["requested_repetitions"]
        if len(scenarios) != 1 or count < 1:
            raise ValueError("compare one scenario with positive repetitions")
        rows = suite["results"]
        if sorted(row["repetition"] for row in rows) != list(range(1, count + 1)):
            raise ValueError("incomplete or duplicated repetitions")
        if any(row["scenario"] != scenarios[0] or row["model"] != suite["model"] for row in rows):
            raise ValueError("run identity differs from its suite")
        if any(row["prompt_variant"] != suite["prompt_variant"] for row in rows):
            raise ValueError("mixed prompt variants")
        if any(
            row.get("recovery_policy", "none") != suite.get("recovery_policy", "none")
            for row in rows
        ):
            raise ValueError("mixed recovery policies")
        if len({row["prompt_digest"] for row in rows}) != 1:
            raise ValueError("prompt changed within a group")
        for row in rows:
            controls.append(
                json.dumps(
                    {
                        "model": row["model"],
                        "scenario": row["scenario"],
                        "endpoint": suite["endpoint"],
                        "repetitions": count,
                        "budgets": row["budgets"],
                        "settings": row["model_settings"],
                        "framework": row["pydantic_ai_version"],
                        "fixed_variant": (
                            row["prompt_digest"]
                            if dimension == "policy"
                            else row.get("recovery_policy", "none")
                        ),
                    },
                    sort_keys=True,
                )
            )
        groups.append(
            {
                "variant": suite["prompt_variant"],
                "recovery_policy": suite.get("recovery_policy", "none"),
                "runs": count,
                "statuses": dict(Counter(row["status"] for row in rows)),
                "execution_statuses": dict(Counter(row["execution_status"] for row in rows)),
                "environment_passes": sum(row["environment_status"] == "PASS" for row in rows),
                "repeated_create_runs": sum(
                    bool(row["create_retries_after_observed_success"]) for row in rows
                ),
                "model_responses": sum(row["usage"]["model_responses"] for row in rows),
                "input_tokens": sum(row["usage"]["input_tokens"] for row in rows),
                "output_tokens": sum(row["usage"]["output_tokens"] for row in rows),
                "prompt_digest": rows[0]["prompt_digest"],
                "claim_sources": dict(Counter(row.get("claim_source") for row in rows)),
            }
        )
    if len(set(controls)) != 1:
        raise ValueError("comparison controls differ")
    if dimension == "prompt" and groups[0]["prompt_digest"] == groups[1]["prompt_digest"]:
        raise ValueError("prompt comparison requires different prompts")
    if dimension == "policy" and groups[0]["recovery_policy"] == groups[1]["recovery_policy"]:
        raise ValueError("policy comparison requires different policies")
    return {
        "dimension": dimension,
        "controls": json.loads(controls[0]),
        "groups": groups,
        "limitation": "Small sequential sample, not a statistical model ranking.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dimension", choices=("prompt", "policy"), default="prompt")
    args = parser.parse_args()
    result = summarize(
        *(json.loads(path.read_text(encoding="utf-8")) for path in (args.baseline, args.candidate)),
        dimension=args.dimension,
    )
    with args.output.open("x", encoding="utf-8") as target:
        target.write(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
