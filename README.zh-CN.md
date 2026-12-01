<h1 align="center">Trialoom · 演境</h1>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <a href="#项目目标">项目目标</a> ·
  <a href="#一次业务测试怎么跑">测试流程</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#文档">文档</a>
</p>

## 项目目标

> **自己搭建有完整业务和验收闭环的测试环境，在正式上线前验证模型和业务智能体。**
>
> 在问题影响真实业务前，尽可能发现、复现并修复它们。

你可以定义业务初态、可用工具和验收条件。Trialoom 根据实际操作与结果状态验收。发现问题后，用同一场景复测，确认修复是否有效，完成从搭建环境到验收的闭环。

## 一次业务测试怎么跑

| 步骤 | 操作 |
| --- | --- |
| **搭建环境** | 从空白开始或复制模板，配置正常流程、异常分支和边界样例。 |
| **执行流程** | 通过支持工具调用的 OpenAI 兼容 API 测试模型，或通过 MCP、Python 接入自己的业务智能体。 |
| **查看证据** | 在验收报告里查看通过项、失败项和判定依据。 |
| **修复并复测** | 调整模型、提示词或智能体后，复测同一场景。用快照和回放复现已经记录的操作。 |

以账单工单为例，可以要求智能体先成功读取工单再分流，标记为待退款复核，并保持原始工单完整。[客服工作流示例](examples/environments/support-workflows.json) · [控制台指南](docs/CONSOLE.md)

## 快速开始

### 用 Docker Compose 启动控制台

在项目根目录运行。登录令牌至少需要 24 个 ASCII 字符，且不能包含空白字符。

**PowerShell 7**

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host '设置 Trialoom 登录令牌' -MaskInput
docker compose up --build -d --wait
```

<details>
<summary>Linux 或 WSL 下的 Bash</summary>

```bash
read -rsp '设置 Trialoom 登录令牌: ' TRIALOOM_USER_TOKEN
echo
export TRIALOOM_USER_TOKEN
docker compose up --build -d --wait
```

</details>

用账号名 `local` 和启动时设置的访问密钥登录。选择客服示例或创建自己的环境，再选择要测试的模型或智能体。 [打开 Docker 控制台](http://127.0.0.1:7325/)

Docker 将环境和报告保存在命名卷中。[Docker 安装、更新与停止](docs/DOCKER.md)

本机直接运行时，用 `uv run --extra agent trialoom serve --local` 启动即可自动进入本机账户。 [本机账户与团队管理](docs/CONSOLE.md)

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
| 搭建或共享业务环境 | [AI 环境搭建手册](src/trialoom/web/dist/environment-handbook.md) · [控制台与环境编辑器](docs/CONSOLE.md) |
| 自定义日历场景 | [自定义场景](docs/CUSTOM_SCENARIOS.md) · [日历行为契约](docs/CALENDAR_CONTRACT.md) · [场景覆盖](docs/SCENARIO_COVERAGE.md) |
| 接入模型和智能体 | [模型 API](docs/COMPATIBLE_MODELS.md) · [远程智能体](docs/REMOTE_AGENTS.md) · [DSH 与 MCP](docs/DSH_INTEGRATION.md) · [Python 接入](docs/AGENT_INTEGRATION.md) |
| 评分和检查验收结果 | [评分与验收](docs/SCORING.md) · [智能体报告](docs/AGENT_REPORTS.md) |
| 复现和对比运行 | [快照](docs/SNAPSHOTS.md) · [回放](docs/REPLAY.md) · [基线](docs/BASELINES.md) |
| 在 Windows 上通过 WSL 运行 | [WSL 安装与运行](docs/WSL.md) |

## 开发

<details>
<summary>运行检查与构建安装包</summary>

```bash
uv sync --locked --extra agent --extra mcp
uv run --extra agent --extra mcp pytest
uv run ruff check src tests examples scripts
uv run mypy
uv build
uv run python scripts/check_distribution.py
```

</details>

[架构说明](docs/ARCHITECTURE.md)介绍环境、运行时和持久化设计。

## 项目状态与许可

Trialoom 仍在开发中，API 和文件格式可能变化。

Trialoom 采用源码可见授权，适用 Apache License 2.0 附加 Commons Clause License Condition v1.0。用户可按条款使用、修改和再分发，包括在企业内部搭建测试环境。对外收费提供价值全部或主要来自 Trialoom 功能的产品或服务，需要另行取得商业许可。 [完整许可证](LICENSE)
