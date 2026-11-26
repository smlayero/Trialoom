"""Portable checkpoint files contain host evidence and must not be exposed to agents."""

import os
from pathlib import Path

from trialoom.contracts.models import Checkpoint


def load_checkpoint(path: str | Path) -> Checkpoint:
    return Checkpoint.model_validate_json(Path(path).read_text(encoding="utf-8"))


def write_checkpoint(path: str | Path, checkpoint: Checkpoint) -> None:
    validated = Checkpoint.model_validate(checkpoint.model_dump(mode="json"))
    content = validated.model_dump_json(indent=2) + "\n"
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation never overwrites a previous checkpoint. A truncated export is
    # rejected on import; it cannot become an apparently valid restored run.
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
