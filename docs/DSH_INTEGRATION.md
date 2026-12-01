# DSH 与 MCP 接入

Windows 用户目前使用 [WSL 启动入口](WSL.md)：依赖安装、控制台和 DSH 均在 WSL 中运行。

Trialoom 提供按整套环境授权的 stdio MCP 服务。DSH 或其他 MCP 客户端负责驱动智能体，
Trialoom 负责各流程的独立状态、工具执行、目标校验和整套评分。
智能体继续在用户自己的机器或运行平台中执行。

## 创建连接

如果要从业务描述开始，可把搭建手册交给 AI 生成整套 JSON。CLI 的 `templates validate` 可离线校验，`templates upload` 可保存为私有环境，`suite-connect` 使用环境引用创建与网页下载相同格式的连接文件。 [AI 环境搭建手册](../src/trialoom/web/dist/environment-handbook.md)

工作台可选择 DSH、其他 MCP 智能体或自己的 Python 智能体，分别显示接入命令。
推荐下载连接 JSON，并先执行只读检查：

```bash
python -m trialoom connect-check --config ./trialoom-connection-xxxxxxxx.json --mcp
python examples/dsh_agent.py --config ./trialoom-connection-xxxxxxxx.json --timeout 300
```

第二条命令仍需配置下文的模型环境变量。Windows 用户使用 [WSL 的 ConnectionFile 入口](WSL.md#接入-dsh)。
连接文件包含 version、url、suite_id、agent_token；只保存本次套件凭据，不含模型密钥或用户登录令牌。
不传 `--config` 时从原有三个环境变量读取。文件格式错误不会在报错中回显凭据。

检查先验证服务和令牌，再启动本地 MCP 子进程进行握手及工具发现，MCP 阶段上限为 90 秒。
整个检查不调用 next_task、不创建业务空间；退出码 0 表示连接可用，实际业务能力仍需执行测试。
DSH 示例在启动 SDK 前自动执行此检查。网页「检查服务与凭据」只检查服务端部分，
不能替代用户客户端的 `--mcp` 检查。已取消或已完成的套件不能重新开始。

在网页选择环境 →「自己的智能体」→「创建连接信息」。把返回的三项设置为智能体进程的环境变量：

```text
TRIALOOM_URL=http://127.0.0.1:7323
TRIALOOM_SUITE_ID=<本次套件 ID>
TRIALOOM_AGENT_TOKEN=<本次套件令牌>
```

URL 使用实际服务地址。这是本次套件的智能体令牌，不是用户登录令牌。
令牌在创建连接时显示；不要提交到代码库或粘贴到模型提示词中。

在启动 MCP 子进程的 Python 环境中安装可选依赖：

```powershell
# 在项目根目录开发
uv sync --locked --extra agent --extra mcp
.venv/Scripts/python.exe -m trialoom dsh-config > trialoom-dsh.yml
```

已安装项目的用户可安装 `.[mcp]`，使用 `python -m trialoom dsh-config`。
生成文件记录当前 Python 的绝对路径，移动虚拟环境后需重新生成；也可用 `--python PATH` 指定。
补丁中的令牌是环境变量引用，不包含实际值。使用 UTF-8 保存输出文件。

## 已有 DSH 智能体

加载生成的补丁，保留用户自己的模型和智能体配置：

```powershell
dsh --profile tui --patch ./trialoom-dsh.yml
```

DSH Python SDK 可通过 `patches=("补丁绝对路径",)` 加载。
每个独立测试使用新的 Session；并发用户使用不同套件令牌和独立 DSH home/工作目录。

建议提示词：

> 调用 mcp__trialoom__next_task 领取任务和工具定义，使用 mcp__trialoom__call
> 执行任务。根据真实工具结果调用 mcp__trialoom__finish，然后继续领取下一项，
> 直到 next_task 返回 FINISHED 或 CANCELLED。不要在完成第一个流程后停止。

其他 MCP 客户端的 stdio 服务命令为 `python -m trialoom mcp`，将上面三个变量传给子进程即可。
MCP 握手和工具发现不会领取任务，兼容 DSH 启动时的临时协议探测进程。

## Chat Completions 示例

可运行示例：[dsh_agent.py](../examples/dsh_agent.py)，配置补丁
[dsh-openai.patch.yml](../examples/dsh-openai.patch.yml)。示例按 DSH SDK **0.2.2rc2** 编写，
SDK 已纳入 `dsh` 可选依赖和锁文件，不增加 Trialoom 核心安装体积。
WSL 用户运行 `./scripts/wsl.ps1 setup` 即可；其他环境在项目根目录安装：

```powershell
uv sync --locked --extra agent --extra dsh
```

除了三项连接变量，再设置 `TRIALOOM_MODEL_BASE_URL`、`TRIALOOM_MODEL`、
`TRIALOOM_MODEL_API_KEY`。使用模型服务商提供的基础地址和模型 ID，并通过进程环境传入密钥。然后执行：

```powershell
.venv/Scripts/python.exe examples/dsh_agent.py --timeout 300
```

示例使用 `sdk-minimal`，每次生成独立工作目录、home 和 Session，关闭本地 shell/文件工具、
会话日志上传和插件清单上报，只通过 MCP 操作环境。调用超时后关闭本次 DSH 运行。
关闭 DSH 不会自动取消服务端套件，可在网页取消或使用用户令牌调用套件取消接口。
示例输出是驱动执行状态，实际分数以 Trialoom 报告为准。
示例只有收到真实 next_task 的 FINISHED 回执才退出 0；模型文字或单项 finish 回执不会算成整套完成。
MCP 冷启动预算为 90 秒，SDK 初始化预算为 120 秒，适用于 WSL 挂载盘上的较慢启动。

DSH 默认的 `deepseek-official` 使用 Messages 协议。Chat Completions 网关需使用
`dsh-llm-pi-ai` 的 `openai-completions` 配置；仅替换默认路由的 base URL 不够。
示例中的上下文和输出上限是本示例的保守配置，不代表网关的实测容量。

## 协议与恢复

| 工具 | 用途 |
| --- | --- |
| `next_task()` | 领取或恢复当前流程，返回 case_id、任务、时钟和工具定义 |
| `call(case_id, tool, arguments)` | 在当前流程状态中执行一个工具 |
| `finish(case_id, status, explanation)` | 提交 completed / blocked / failed 声明 |
| `abort(case_id)` | 以执行错误结束当前流程 |

同一活动流程重复领取会返回相同 case_id。桥接进程内重复提交相同的 finish/abort 会返回已保存回执；
相互冲突的完成声明会被拒绝。重连后先用 next_task 查询当前流程，不向旧流程盲目重复写操作。
业务工具不会被桥接器自动重试，网络超时不能证明写操作未生效。

同一桥接进程串行处理操作；取消等待会先让已提交的 HTTP 操作结束，避免后续操作与它重叠。
HTTP 请求有 30 秒超时，DSH MCP 单次调用默认 60 秒。业务执行预算仍由 Trialoom 控制。
过期或已取消的空间拒绝后续操作；需要时由用户取消整个套件。

智能体只获得任务和工具结果，评分规则、预期状态和用户管理令牌不会通过 MCP 返回。
`finish` 的 FINISHED 是提交回执；最终目标是否达到、分数和业务门槛由服务端根据证据判定。

## 验证范围与限制

自动测试覆盖真实 MCP stdio 握手、三流程完整执行与评分、两用户隔离、错误令牌、
重复领取/提交、重连、过期和取消。CI 的可选依赖任务也执行 MCP 测试。

当前 Windows 上 DSH 0.2.2rc2 已完成 MCP 工具发现，但运行时遇到
`@koromix/koffi-win32-x64 ... koffi.node` 原生模块加载错误，发生在领取任务之前。
此错误属于本次验证的 DSH 运行包问题，不能据此判定模型或业务目标失败。

当前建议在 WSL 内运行本示例，安装命令与 Windows 相同但 Python 路径使用 `.venv/bin/python`；
WSL 与 Windows 的虚拟环境需要分别创建。如果服务也运行在同一 WSL 中，可直接使用其打印的本地 URL。

Trialoom 的隔离目前是令牌、流程状态和预算隔离；独立目录不等于操作系统沙箱。
DSH 是可选驱动，用户自有智能体的宿主权限仍由其运行平台管理。

官方参考：[MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)、
[Python SDK](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md)、
[兼容模型适配器](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm-pi-ai/README.md)。
