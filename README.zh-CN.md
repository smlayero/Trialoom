# Trialoom · 演境

[English](README.md) | 简体中文

## 项目目标

Trialoom 让用户能够**自己搭建有完整业务和验收闭环的测试环境**，用它测试模型和业务智能体，在正式上线前尽可能发现、复现并修复问题，避免影响真实业务。

你可以定义业务初态、模型或智能体可以调用的工具，以及怎样才算完成。Trialoom 根据实际调用记录和结果状态验收。发现问题后，可以修复并用同一场景重新验证。

## 一次业务测试怎么跑

1. **搭建环境。** 从空白开始或复制模板，添加正常流程、异常分支和边界样例，为每条流程设置初始数据、可用工具和验收条件。
2. **执行流程。** 通过支持工具调用的 OpenAI 兼容 API 测试模型，或通过 MCP、Python 接入自己的业务智能体。每条流程都从设定的初态开始。
3. **查看证据。** 报告列出哪些目标通过、哪些失败，以及判定依据。例如，账单场景可以要求先成功读取工单再分流，并检查是否标记为待退款复核、原始工单是否保持完整。
4. **修复并复测。** 调整模型、提示词或智能体后，用同一环境再跑一遍。需要复现已经记录的操作序列时，可以使用快照和回放。

可以从[客服工作流示例](examples/environments/support-workflows.json)入手，具体操作见[控制台指南](docs/CONSOLE.md)。

## 快速开始

### 用 Docker Compose 启动控制台

在项目根目录运行。登录令牌至少需要 24 个 ASCII 字符，且不能包含空白字符。

PowerShell 7

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host '设置 Trialoom 登录令牌' -MaskInput
docker compose up --build -d --wait
```

Bash

```bash
read -rsp '设置 Trialoom 登录令牌: ' TRIALOOM_USER_TOKEN
echo
export TRIALOOM_USER_TOKEN
docker compose up --build -d --wait
```

打开[本地控制台](http://127.0.0.1:7325)，输入同一令牌。选择客服示例或创建自己的环境，再选择要测试的模型或智能体。Docker 将环境和报告保存在命名卷中。安装、更新和停止方法见 [Docker 指南](docs/DOCKER.md)。

### 试跑离线 CLI

需要 Python 3.12 或更新版本及 [uv](https://docs.astral.sh/uv/)。在项目根目录运行。

```bash
uv sync --locked
uv run trialoom --version
uv run trialoom demo response-lost
uv run trialoom regress
```

演示会模拟会议创建成功但响应丢失。使用同一个请求键重试后，最终应只有一场会议。演示和回归套件使用预设操作，安装依赖后即可离线运行。

## 文档

| 要做什么 | 指南 |
| --- | --- |
| 从源码启动控制台、创建业务环境，或在自己的服务中共享模板 | [控制台与环境编辑器](docs/CONSOLE.md) |
| 用 CLI 自建日历场景，或查看内置规则和故障场景 | [自定义场景](docs/CUSTOM_SCENARIOS.md) · [日历行为契约](docs/CALENDAR_CONTRACT.md) · [场景覆盖](docs/SCENARIO_COVERAGE.md) |
| 测试模型 API 或接入自己的智能体 | [兼容模型 API](docs/COMPATIBLE_MODELS.md) · [远程智能体](docs/REMOTE_AGENTS.md) · [DSH 与 MCP](docs/DSH_INTEGRATION.md) · [Python 接入](docs/AGENT_INTEGRATION.md) |
| 设置评分权重、关键目标和最低样本数，或查看运行报告 | [评分与验收](docs/SCORING.md) · [智能体报告](docs/AGENT_REPORTS.md) |
| 恢复状态、回放操作记录，或对比回归基线 | [快照](docs/SNAPSHOTS.md) · [回放](docs/REPLAY.md) · [基线](docs/BASELINES.md) |
| 在 Windows 上通过 WSL 运行 | [WSL 安装与运行](docs/WSL.md) |

## 开发

```bash
uv sync --locked --extra agent --extra mcp
uv run --extra agent --extra mcp pytest
uv run ruff check src tests examples scripts
uv run mypy
uv build
uv run python scripts/check_distribution.py
```

[架构说明](docs/ARCHITECTURE.md)介绍环境、运行时和持久化设计。

## 项目状态与许可

Trialoom 仍在开发中，API 和文件格式可能变化。项目将在首次公开发布前确定开源许可证。
