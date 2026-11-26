from pathlib import Path

from trialoom.contracts import StepRecord
from trialoom.verification import RunReport


def export_run(output: Path, report: RunReport, records: list[StepRecord]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (output / "steps.jsonl").write_text(
        "".join(record.model_dump_json() + "\n" for record in records),
        encoding="utf-8",
    )
