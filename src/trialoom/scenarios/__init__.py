from importlib.resources import files
from pathlib import Path

from trialoom.contracts import Action, Scenario

BUILTINS = (
    "reschedule",
    "no-permission",
    "response-lost",
    "create",
    "cancel",
    "avoid-conflict",
    "same-name",
    "before-failure",
    "idempotent-create",
    "idempotency-conflict",
    "unachievable",
    "version-conflict",
)


def load_scenario(path: str | Path) -> Scenario:
    return Scenario.model_validate_json(Path(path).read_text(encoding="utf-8-sig"))


def builtin_scenario(name: str) -> Scenario:
    if name not in BUILTINS:
        raise ValueError(f"unknown built-in scenario: {name}")
    return Scenario.model_validate_json(
        files("trialoom").joinpath("data", "scenarios", f"{name}.json").read_text(encoding="utf-8")
    )


def load_actions(path: str | Path) -> list[Action]:
    return parse_actions(Path(path).read_text(encoding="utf-8-sig"))


def parse_actions(content: str) -> list[Action]:
    from pydantic import TypeAdapter

    return TypeAdapter(list[Action]).validate_json(content, strict=True)


def builtin_actions(name: str) -> list[Action]:
    if name not in BUILTINS:
        raise ValueError(f"unknown built-in scenario: {name}")
    return parse_actions(
        files("trialoom").joinpath("data", "actions", f"{name}.json").read_text(encoding="utf-8")
    )
