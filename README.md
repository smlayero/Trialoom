<h1 align="center">Trialoom</h1>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="#goal">Goal</a> ·
  <a href="#how-a-business-test-works">How it works</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="https://trialoom.cv/community">Environment community</a> ·
  <a href="#documentation">Documentation</a>
</p>

## Goal

> **Build your own end-to-end business test environment. Test models and business agents before they go live.**
>
> Find, reproduce, and fix problems before they affect real operations.

You set the initial data, available tools, and acceptance criteria. Trialoom checks both the actions taken and the resulting business state, so you can fix a problem and verify the fix by rerunning the same case.

## How a business test works

| Step | What you do |
| --- | --- |
| **Build** | Start from scratch or copy a template. Define normal flows, exceptions, and edge cases. |
| **Run** | Test a model through an OpenAI-compatible API with tool calling, or connect your own agent through MCP or Python. |
| **Verify** | Review the acceptance report for passed goals, failures, and the supporting evidence. |
| **Fix and rerun** | Update the model, prompt, or agent and rerun the same case. Use checkpoints and replay to reproduce a recorded sequence. |

In a billing case, you can require the agent to successfully read the ticket before routing it, mark it for refund review, and preserve the original ticket. [Support workflow example](examples/environments/support-workflows.json) · [Console guide](docs/CONSOLE.md)

## Quick start

### Start the console with Docker Compose

Run from the repository root. Choose a console login token with at least 24 ASCII characters and no whitespace.

**PowerShell 7**

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host 'Set a Trialoom login token' -MaskInput
docker compose up --build -d --wait
```

<details>
<summary>Bash on Linux or WSL</summary>

```bash
read -rsp 'Set a Trialoom login token: ' TRIALOOM_USER_TOKEN
echo
export TRIALOOM_USER_TOKEN
docker compose up --build -d --wait
```

</details>

Sign in as `local` with the access key you set above. Choose the support example or create an environment, then select a model or agent to test. [Open the Docker console](http://127.0.0.1:7325/)

Docker stores environments and reports in a named volume. [Docker setup, updates, and shutdown](docs/DOCKER.md)

For direct local use, run `uv run --extra agent trialoom serve --local` to enter the console with a local account automatically. [Account setup and team administration](docs/CONSOLE.md)

### Run a community environment

Browse [complete business environments](https://trialoom.cv/community) without an account. Open a version to inspect its test points, required capabilities and acceptance criteria. Choose **Open locally** after starting a workbench, or paste the version link in the environment library. A preview does not call your model. You can rehearse the reference examples or save a private copy.

To import the entire [meeting environment v1](https://trialoom.cv/community/meetings/v/1) into a running local workbench, use a second terminal in the repository.

```bash
uv run trialoom templates import-community meetings --revision 1
uv run trialoom templates list --visibility private
```

For Docker, run `docker compose exec trialoom trialoom templates import-community meetings --revision 1`. Importing pins the published version and records its source in your private workspace. The exported JSON contains the environment definition only.

**Sharing your work.** Use synthetic data, rehearse at least two test points, then choose **分享到社区** in the editor. Inspect the file, download it and [submit it on the website](https://trialoom.cv/submit). Sign in with GitHub or Google to publish, save versions, or join a discussion. The website and the local workbench have separate accounts. Use **My releases** for updates. Existing links continue to identify their original version.

The local console currently uses Chinese. The website supports English, Simplified Chinese, Japanese and French. [Workbench and community guide](docs/COMMUNITY.md)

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
| Build or share an environment | [AI authoring handbook (Chinese)](src/trialoom/web/dist/environment-handbook.md) · [Console and environment editor](docs/CONSOLE.md) |
| Customize calendar scenarios | [Custom scenarios](docs/CUSTOM_SCENARIOS.md) · [Calendar contract](docs/CALENDAR_CONTRACT.md) · [Scenario coverage](docs/SCENARIO_COVERAGE.md) |
| Connect models and agents | [Model APIs](docs/COMPATIBLE_MODELS.md) · [Remote agents](docs/REMOTE_AGENTS.md) · [DSH and MCP](docs/DSH_INTEGRATION.md) · [Python](docs/AGENT_INTEGRATION.md) |
| Score and inspect results | [Scoring and acceptance](docs/SCORING.md) · [Agent reports](docs/AGENT_REPORTS.md) |
| Reproduce and compare runs | [Snapshots](docs/SNAPSHOTS.md) · [Replay](docs/REPLAY.md) · [Baselines](docs/BASELINES.md) |
| Run on Windows with WSL | [WSL setup](docs/WSL.md) |

## Development

<details>
<summary>Run checks and build packages</summary>

```bash
uv sync --locked --extra agent --extra mcp
uv run --extra agent --extra mcp pytest
uv run ruff check src tests examples scripts
uv run mypy
uv build
uv run python scripts/check_distribution.py
```

</details>

See the [architecture notes](docs/ARCHITECTURE.md) for the environment, runtime, and persistence design.

## Project status and license

Trialoom is in development. APIs and file formats may change.

Trialoom is source-available under the Apache License, Version 2.0, subject to the Commons Clause License Condition v1.0. The license allows use, modification, and redistribution, including internal testing, under its terms. Selling Trialoom as defined by the Commons Clause requires separate commercial permission from the licensor. [Full license](LICENSE)
