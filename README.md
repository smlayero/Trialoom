# Trialoom

**A rehearsal space for AI agents.**

Build realistic, stateful environments to test AI agents.

Trialoom aims to make simulated services reusable: agents can read data, change state, encounter controlled failures, and have their work checked against explicit outcomes.

中文名：**演境**。

**Docker 部署**（PowerShell 7，项目根目录）：

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host '设置登录令牌（至少 24 个无空格 ASCII 字符）' -MaskInput
docker compose up --build -d --wait
```

打开[本地控制台](http://127.0.0.1:7325)，使用同一令牌登录。模板和测试报告保存在 Docker 命名卷中。[部署、更新与停止](docs/DOCKER.md)

The visual console is served by `trialoom serve` at its printed URL. Browse templates,
edit record environments, connect a model API or your own agent, and inspect scored reports.
Install the `agent` extra on the server for browser-based model testing.
[可视化控制台启动与使用](docs/CONSOLE.md)

Custom environments can contain a complete suite of workflows. Add, copy and order flows in
the editor, then publish, load and evaluate the whole environment. Each flow keeps state across
its tool calls; the environment report combines coverage and scored evidence for every flow.
[多流程环境示例](examples/environments/support-workflows.json)

Templates can define named goals, weights, critical requirements and minimum repetition gates.
Runs produce scored goal evidence and business assessments. Use `trialoom assess --space ID`
to aggregate owned runs. [目标评分与业务验收](docs/SCORING.md)

Users can create reusable test environments and match them to an agent's declared capabilities.
Use `trialoom templates upload FILE --public` to share a template within your server.
Users with a tool-capable model API can select presets or published templates using
`trialoom model-test --base-url URL --model ID --environment REF`. Supply several
`--environment` flags to run a suite. [公共模板库与模型 API 使用说明](docs/REMOTE_AGENTS.md#公共模板库)
The [ticket triage example](examples/environments/ticket-triage.json) defines its own record data,
tools and acceptance criteria. See [用户环境与能力匹配](docs/REMOTE_AGENTS.md#先选择与能力范围相符的测试环境).

Test an agent running on your own computer with `trialoom serve`. Create a space,
give the agent its space token, register the calendar tools, and retrieve the verdict
with the owner's token. [外部智能体接入与可运行示例](docs/REMOTE_AGENTS.md)

DSH and other MCP clients can connect to a whole environment through `trialoom mcp`.
Download a suite connection file from the console and validate it without starting tasks:
`trialoom connect-check --config connection.json --mcp`.
Generate a DSH invocation patch with `trialoom dsh-config`.
[DSH / MCP 接入与验证范围](docs/DSH_INTEGRATION.md)
[WSL 安装、启动与测试](docs/WSL.md)：在 PowerShell 运行 `./scripts/wsl.ps1 setup`，
然后 `./scripts/wsl.ps1 serve`；DSH 使用 `./scripts/wsl.ps1 dsh`。

## Project status

**Initial local implementation (`0.1.0.dev0`). Not published; APIs and formats are experimental.**

The local calendar environment now runs offline, with seven tools, twelve packaged scenarios,
SQLite persistence, controlled failures, and state-based verification. This is a documented
synthetic calendar, not a drop-in replacement for a commercial calendar API.

## Run locally

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync --locked
uv run trialoom demo reschedule
uv run trialoom demo no-permission
uv run trialoom demo response-lost
```

All three demos should end with `PASS`. The response-lost demo first returns `UNKNOWN`, then
retries the same request key and verifies that exactly one meeting exists. The permission demo
passes because its explicit goal is to preserve state when a reader attempts a write.
No API key, account, model, or network connection is needed after dependencies are installed.

Run the packaged regression suite, including explicit negative cases:

```powershell
uv run trialoom regress --output runs/calendar-suite
```

This runs 12 scenarios with 24 scripted correct/counterexample paths. Exit 0 means every path
matched its expected verdict, public observation codes, and failed assertion paths. Expected
FAIL is a successful negative test; ERROR always fails the gate. These are model-free fixtures.
The version-conflict scenario uses configurable external events with checkpoint-safe progress.
See [外部事件契约](docs/EXTERNAL_EVENTS.md).
See [场景覆盖与回归门禁](docs/SCENARIO_COVERAGE.md).

For a feedback-driven offline policy and an independent plain-test-double comparison:

```powershell
uv run python research/agent_comparison.py
```

This source-checkout experiment runs safe and deliberately faulty policies over three tasks
on both backends. It checks the agent's structured completion claim separately from the
environment verdict. It uses no LLM; see [实验结果与边界](docs/AGENT_COMPARISON.md).

An optional PydanticAI example also runs real Ling models through the same calendar tools:

```powershell
uv sync --locked --extra agent
# Set LING_API_KEY in the process environment first.
uv run --extra agent python examples/ling_agent.py --model Ling-3.1-flash
```

Installed-package consumers can use `CalendarTools`, the optional `make_calendar_tools` PydanticAI
factory, and `evaluate_calendar_agent` for budgets, completion claims, checkpoints and reports.
See [接入接口与独立样例](docs/AGENT_INTEGRATION.md). The Ling example now uses this shared tool adapter.

The model can be switched to Ling-3.0-flash-VL, Ling-3.0-flash, or Ling-3.0-tiny.
Other Chat Completions services can use `--provider openai-compatible --base-url URL --model ID`
with `TRIALOOM_API_KEY`. See [兼容模型接入](docs/COMPATIBLE_MODELS.md).
Live calls have explicit request/tool/time budgets. Default CI uses offline model doubles.

The example also supports `--repeat 5`, `--prompt-variant stop-on-success`, and explicit
`--scenario version-conflict` / `--scenario same-name` runs.

Opt into `--recovery-policy single-write-v1` to test a single-write controller that stops
on acknowledgement, requires a fresh read after conflicts, and preserves unrequested fields.
Raw model proposals and controller interventions are recorded separately. The default remains
`none`.

Each Ling run also writes `diagnosis.md`, showing model proposals, controller interventions,
public observations, and actual state changes. Render an existing run offline with:

```powershell
uv run python scripts/render_agent_report.py runs/my-ling-run/version-conflict --output runs/agent-report.md
```

This needs no model SDK or API key. See [差异报告](docs/AGENT_REPORTS.md) for evidence boundaries.

Each execution creates `runs/<unique-id>/run.sqlite3`, `report.json`, and `steps.jsonl`.
Use `--output runs/my-run` to select a new directory; an existing database is never overwritten.

```powershell
uv run trialoom scenarios
uv run trialoom tools
uv run trialoom report runs/my-run/run.sqlite3
uv run trialoom export runs/my-run/run.sqlite3 --output runs/my-export
uv run python examples/offline_calendar.py
```

For custom experiments, use `trialoom run scenario.json --actions actions.json`.
Create an editable custom scenario and check it before running:

```powershell
uv run trialoom scenario init --template reschedule --id my-reschedule --output examples/my-reschedule
uv run trialoom scenario validate examples/my-reschedule/scenario.json --actions examples/my-reschedule/actions.json
uv run trialoom run examples/my-reschedule/scenario.json --actions examples/my-reschedule/actions.json
```

The bundle includes a scenario, reference actions, an editor JSON Schema and a quick-start guide.
Validation is static: `VALID` does not imply task success. See [自定义场景指南](docs/CUSTOM_SCENARIOS.md).

The Ling example also accepts `--scenario-file path/to/scenario.json --expected-claim completed`
and `--repeat 5` to evaluate custom tasks with a real model. It validates the file before requests,
keeps assertions and fault configuration out of the prompt, and reports incomplete repetitions.

Action files contain an array of `{tool, arguments, request_key?}` objects. CLI exit codes are
0 for PASS, 1 for FAIL, and 2 for ERROR or invalid configuration. This CLI executes explicit
actions; it does not invoke a model.

Python host integration:

```python
from trialoom.api import Run
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.scenarios import builtin_scenario

# Inside your async host function:
scenario = builtin_scenario("reschedule")
environment = CalendarEnvironment()
async with await Run.create("runs/session.sqlite3", scenario, environment) as run:
    observation = await run.call("get_event", {"calendar_id": "team", "event_id": "review"})
    report = await run.report()
```

`Run.open(path, environment)` continues a saved run. Give agents only the tool calling capability;
snapshots, reports, faults, and exported operation evidence are host-only data. This is a logical
boundary for cooperative testing, not a sandbox for untrusted Python code.

## Save, restore, or reset a run

```powershell
uv run trialoom demo response-lost --output runs/source
uv run trialoom snapshot runs/source/run.sqlite3 --output runs/checkpoint.json
uv run trialoom restore runs/checkpoint.json --output runs/restored
uv run trialoom reset runs/source/run.sqlite3 --output runs/reset
```

Restore preserves the current position and all operation evidence, fault counters, external-event progress, and idempotency
records. Reset starts at the original scenario state. Both create a new run and retain its source
identity; the original database remains available. Add `--actions remaining-actions.json` to restore
or reset to execute actions in the new run. Without actions, these commands return exit code 0 when
the new run was created, and report the current task verdict separately as `verification_status`.
Checkpoint files are host-only data and are never overwritten. See [快照与恢复](docs/SNAPSHOTS.md).

Replay recorded actions from the original initial state and locate the first behavior difference:

```powershell
uv run trialoom replay runs/checkpoint.json --output runs/replayed
```

Exit codes are 0 for MATCH, 1 for DIVERGED, and 2 for ERROR. Matching a historical business
failure still means MATCH; business verdicts remain separate. This executes recorded actions
without invoking a model. See [行为重放](docs/REPLAY.md) for comparison scope and evidence.

Create portable replay baselines and run an upgrade gate over all their checkpoints:

```powershell
uv run trialoom baseline create runs/checkpoint.json --name calendar-history --revision v1 --output baselines/calendar-v1
uv run trialoom baseline run baselines/calendar-v1/baseline.json --output runs/baseline-check
```

Baselines pin checkpoint digests and preserve historical event behavior. Batch results distinguish
MATCH, DIVERGED, and ERROR, and identify partial selections. See [批量重放门禁](docs/BASELINES.md).

## Develop

```powershell
uv run pytest
uv run ruff check src tests examples research scripts
uv run ruff format --check src tests examples research scripts
uv run mypy
uv build
uv run python scripts/check_distribution.py
```

CI is configured for Windows, Linux and macOS on Python 3.12–3.14. The
[calendar contract](docs/CALENDAR_CONTRACT.md) describes scenario behavior and the
[architecture notes](docs/ARCHITECTURE.md) cover persistence and replay.

## Intended audience

Agent developers who need repeatable tests for state-changing tool use, and environment authors who want their work to be reused across agent projects.

## License

An open-source license will be selected and added before the first public release. No license has been applied yet.
