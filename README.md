# Trialoom

English | [简体中文](README.zh-CN.md)

## Goal

Trialoom lets you build your own end-to-end business test environments and use them to test models and business agents before they go live. The goal is to find, reproduce, and fix problems before they affect real operations.

You define the starting data, the tools the model or agent can use, and the conditions that count as success. Trialoom checks the actions taken and the resulting business state against your acceptance criteria. You can then fix the problem and rerun the same case to verify the fix.

## How a business test works

1. **Build an environment.** Start from scratch or copy a template. Add workflows for normal operations, exceptions, and edge cases. Set the initial data, available tools, and acceptance criteria for each workflow.
2. **Run the workflows.** Connect a model through an OpenAI-compatible API with tool calling, or connect your own agent through MCP or Python. Each workflow starts from its configured state.
3. **Inspect the evidence.** The report shows which goals passed, which failed, and why. For a billing case, you can require a successful ticket read before routing, verify that the case is marked for refund review, and check that the original ticket stays intact.
4. **Fix and rerun.** Update the model, prompt, or agent and run the same environment again. Use checkpoints and replay to reproduce a recorded sequence of actions.

See the [support workflow example](examples/environments/support-workflows.json) and the [console guide](docs/CONSOLE.md).

## Quick start

### Start the console with Docker Compose

Run from the repository root. Choose a console login token with at least 24 ASCII characters and no whitespace.

PowerShell 7

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host 'Set a Trialoom login token' -MaskInput
docker compose up --build -d --wait
```

Bash

```bash
read -rsp 'Set a Trialoom login token: ' TRIALOOM_USER_TOKEN
echo
export TRIALOOM_USER_TOKEN
docker compose up --build -d --wait
```

Open the [local console](http://127.0.0.1:7325) and enter the same token. Choose the support example or create an environment, then select a model or agent to test. Docker stores environments and reports in a named volume. See the [Docker guide](docs/DOCKER.md) for setup, updates, and shutdown.

### Try the offline CLI

Use Python 3.12+ and [uv](https://docs.astral.sh/uv/). Run these commands from the repository root.

```bash
uv sync --locked
uv run trialoom --version
uv run trialoom demo response-lost
uv run trialoom regress
```

The demo simulates a successful meeting creation whose response is lost. Retrying with the same request key should leave exactly one meeting. The demo and regression suite use scripted actions and can run offline once dependencies are installed.

## Documentation

Most detailed guides are written in Chinese.

| Task | Guide |
| --- | --- |
| Start the console from source, create a business environment, or share a template within your server | [Console and environment editor](docs/CONSOLE.md) |
| Configure a calendar scenario with the CLI or explore the built-in rules and fault cases | [Custom scenarios](docs/CUSTOM_SCENARIOS.md) · [Calendar contract](docs/CALENDAR_CONTRACT.md) · [Scenario coverage](docs/SCENARIO_COVERAGE.md) |
| Test a model API or connect your own agent | [Compatible model APIs](docs/COMPATIBLE_MODELS.md) · [Remote agents](docs/REMOTE_AGENTS.md) · [DSH and MCP](docs/DSH_INTEGRATION.md) · [Python integration](docs/AGENT_INTEGRATION.md) |
| Set scoring weights, critical goals, and minimum run counts or inspect a run report | [Scoring and acceptance](docs/SCORING.md) · [Agent reports](docs/AGENT_REPORTS.md) |
| Restore state, replay recorded actions, or compare runs against a baseline | [Snapshots](docs/SNAPSHOTS.md) · [Replay](docs/REPLAY.md) · [Baselines](docs/BASELINES.md) |
| Run on Windows with WSL | [WSL setup](docs/WSL.md) |

## Development

```bash
uv sync --locked --extra agent --extra mcp
uv run --extra agent --extra mcp pytest
uv run ruff check src tests examples scripts
uv run mypy
uv build
uv run python scripts/check_distribution.py
```

See the [architecture notes](docs/ARCHITECTURE.md) for the environment, runtime, and persistence design.

## Project status and license

Trialoom is in development. APIs and file formats may change. An open-source license will be selected before the first public release.
