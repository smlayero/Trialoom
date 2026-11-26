# 独立 agent 接入

用户在自己的进程运行 agent 时，可通过 HTTP 接入，现有异步回调可使用 `run_remote_agent`。[外部智能体接入指南](REMOTE_AGENTS.md)

更新：2026-10-26。新增可安装的日历接入组件与独立消费方样例，减少调用方手写工具封装和证据导出的工作。
这是项目自建消费方的接入验证，尚无独立外部用户采用的数据。

## 接入接口

已有异步 agent 实现 `async agent(task, tools) -> CompletionClaim`。
task 是宿主显式提供的公开任务，tools 提供日历工具元数据和调用入口；
场景、故障、断言、预期声明与报告不作为参数传入 agent。

```python
from pathlib import Path
from trialoom.integrations.runner import CompletionClaim, evaluate_calendar_agent
from trialoom.scenarios import builtin_scenario

async def my_agent(task, tools):
    schemas = tools.schemas()  # Register with your agent's existing tool loop.
    observation = await tools.invoke("list_calendars", {})
    return CompletionClaim(status="failed", explanation="Read-only example; task not completed.")

# Inside your async host:
result = await evaluate_calendar_agent(
    my_agent, builtin_scenario("version-conflict"), Path("runs/my-agent"),
    task="Move Design review to 11:00-12:00 UTC on October 23; preserve other fields.",
    expected_claim="completed",
)
```

这段只读示例预期为 FAIL。完整正反例见 [consumer_calendar.py](../examples/consumer_calendar.py)。
它只依赖已安装的 Trialoom 和标准库，按公开回执处理响应丢失、版本冲突和权限拒绝，无需模型或网络。

```powershell
python consumer_calendar.py --output consumer-run
python consumer_calendar.py --faulty --output faulty-consumer-run
```

正常模式三个任务均 PASS；faulty 模式故意换创建键、覆盖旧参会人或错误声明完成，三个均 FAIL。
两种模式的轨迹都能 MATCH 重放：任务正确性与历史行为一致性分别判定。
输出包含三个运行、完整快照、baseline 和批量重放报告。

## PydanticAI 和 Ling

安装 `trialoom[agent]` 后，可使用包内适配器：

```python
from pydantic_ai import Agent, ToolOutput
from trialoom.integrations.pydantic_ai import make_calendar_tools
from trialoom.integrations.runner import CompletionClaim

async def callback(task, tools):
    agent = Agent(
        my_model,  # Caller-supplied model and credentials.
        tools=make_calendar_tools(tools),
        output_type=ToolOutput(CompletionClaim, name="finish_task"),
        retries=0,
    )
    return (await agent.run(task)).output
```

适配器保留七个工具名称与参数契约，create_event 将 request_key 从模型参数移到调用封装中。
PydanticAI 工具使用 sequential=True。核心导入不加载 SDK，仅调用工厂时需要 agent 可选依赖。
make_calendar_tools 也接受 Run.call 或现有恢复策略的 call。

Ling 示例已移除本地重复工具封装，使用相同工厂；保留模型请求预算、控制器审计、消息导出和
provider 错误分类，新增自动保存 checkpoint.json。新运行器的通用错误类型不替代 provider 专用诊断。
真实 PydanticAI FunctionModel 测试覆盖工厂、运行器及调用预算组合；本轮没有新增在线模型请求。

## 判定、预算和生命周期

输出目录必须尚不存在。execution_status、environment_status、claim_matches 分别记录：
执行错误或环境 ERROR 优先产生 ERROR；环境 PASS 且声明状态与宿主 expected_claim 相同才是 PASS，
其余为 FAIL。声明解释文本不做语义评分。预期声明与 task 均由宿主显式提供，不从隐藏故障或断言生成。

默认 `AgentBudget(max_calls=12, timeout_seconds=180.0)`。
每次调用工具适配器均计一次尝试，包括未知工具和封装错误；超额尝试不提交环境。
attempted_calls 与 environment_steps 分开。agent 捕获超额异常后返回也会判定预算耗尽。
框架在调用适配器之前拒绝的模型参数不计数；模型请求和 token 预算仍由调用方框架设置。

超时后已接受的环境调用会完成原子提交，再保存证据，因此 timeout 不是撤销操作，
总墙钟时间可能长于配置值。agent 返回后，保留的工具引用不能继续写入。
这是 asyncio 协作式超时，不是阻止恶意 Python 代码或阻塞 CPU 的进程沙箱。
外部主动取消会传播，不生成完成结果；接受过的操作仍保留在数据库中。

公开工具只返回 code/data/message；没有 snapshot/report/reset 接口。
这是合作式能力边界，不能抵抗 Python 内省，调用方需自行隔离不可信代码。

## 证据与验证边界

正常收尾会生成 result.json、report.json、steps.jsonl、diagnosis.md 和 checkpoint.json；
回调异常、输出无效、预算耗尽或超时也保留已提交证据。回调异常仅保存类型，不保存消息或请求体。
持久化失败可能留下部分文件，函数会抛出异常，缺失结果不能算通过。
运行器不采集模型对话、密钥或控制器内存；这些仍由应用宿主负责。

checkpoint 可直接用于 replay 或 baseline create/run。恢复模型和控制器状态仍由宿主负责。
样例验证了反馈策略正反例、包内工具到真实框架的连接，以及独立安装后的证据流程。
它没有证明任意外部项目零改动接入，也没有扩展为通用环境插件协议或 MCP。
