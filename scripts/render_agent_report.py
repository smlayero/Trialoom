"""Render a saved Ling run without credentials, model requests, or database writes."""

import argparse
import json
from pathlib import Path

from trialoom.contracts.models import StepRecord
from trialoom.reporting.agent import render_agent_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Directory containing result.json and steps.jsonl")
    parser.add_argument("--output", type=Path, required=True, help="New Markdown output file")
    args = parser.parse_args()
    try:
        summary = json.loads((args.run / "result.json").read_text(encoding="utf-8"))
        if not isinstance(summary, dict):
            raise ValueError("result.json must contain an object")
        records = [
            StepRecord.model_validate_json(line)
            for line in (args.run / "steps.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        rendered = render_agent_report(summary, records)
        with args.output.open("x", encoding="utf-8") as target:
            target.write(rendered)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Cannot render report: {type(exc).__name__}\n")
    print(args.output.resolve())


if __name__ == "__main__":
    main()
