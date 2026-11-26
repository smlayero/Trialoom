# 创建自己的日历场景

更新：2026-10-28。支持离线创建、编辑、静态校验和运行，不需要模型密钥。
本页的命令用于合成日历。用户也可通过远程环境目录用 JSON 定义记录读取、分类和字段写入任务。[创建环境与匹配能力](REMOTE_AGENTS.md#先选择与能力范围相符的测试环境)

## 从模板开始

在已安装 Trialoom 的环境使用 `trialoom`；在源码目录可以使用下面的 `uv run trialoom`。

```powershell
uv run trialoom scenarios
uv run trialoom scenario init --template reschedule --id my-reschedule --output examples/my-reschedule
```

`--template` 支持全部 12 个内置场景，默认 reschedule；`--id` 是自定义场景名称。
输出目录必须尚不存在，避免覆盖已有编辑。生成四个文件：

| 文件 | 用途 |
| --- | --- |
| scenario.json | 初始数据、执行身份、任务、故障、外部事件和验收条件 |
| actions.json | 从模板复制的参考工具调用序列，用于离线试跑 |
| scenario.schema.json | 编辑器字段补全和结构检查 |
| README.md | 在该目录运行的命令和注意事项 |

模板中的数据和动作会保留，只有 scenario_id 改为提供的 ID。
模板是可运行的起点，修改任务之后需要同步调整验收条件与参考动作。

## 一个实际修改：改成下午开会

打开生成的 scenario.json，将 task 改为：

> 把 Design review 改到 2026-10-23 的 14:00–15:00 UTC，其他会议不变。

修改 assertions 中对应的两项，保留数量和 unchanged 检查：

```json
[
  {"kind": "equals", "path": "/events/review/start", "value": "2026-10-23T14:00:00Z"},
  {"kind": "equals", "path": "/events/review/end", "value": "2026-10-23T15:00:00Z"}
]
```

以上只展示需要修改的两个条目，不要用它们替换整个 assertions 数组。
再修改 actions.json 中 update_event 的 start 和 end 为相同时间。
初始会议仍保留上午时间，这样才能检验改期行为。

task 只是任务说明，验证器不会根据自然语言自动生成验收条件。
如果只修改 task 而保留旧 assertions，实际检查的仍然是旧目标。

```powershell
uv run trialoom scenario validate examples/my-reschedule/scenario.json --actions examples/my-reschedule/actions.json
uv run trialoom run examples/my-reschedule/scenario.json --actions examples/my-reschedule/actions.json --output runs/my-reschedule
```

第二条命令执行参考动作，不调用模型。输出逐步回执以及最终 PASS / FAIL / ERROR，
并保存 run.sqlite3、report.json 和 steps.jsonl。重新试跑请使用新的输出目录。

## 可配置字段

| 字段 | 含义与约束 |
| --- | --- |
| format_version | 无外部事件可用 1；使用 events 必须为 2 |
| environment_id / behavior_version | 当前为 calendar / 0.1 |
| scenario_id | 场景 ID，不能为空 |
| actor_id | agent 的执行身份，必须属于 initial_state.users |
| now | 固定场景时间，UTC 整秒，例如 2026-10-22T00:00:00Z |
| task | 提供给 agent 的公开任务说明 |
| initial_state | 用户、日历、权限、会议、next_event_id；状态自身 format_version 仍为 1 |
| faults | 指定工具的第几次调用在 before 或 after 阶段触发故障 |
| events | 在指定工具调用前，由另一个执行者运行一次工具操作 |
| assertions | 至少一条验收规则，支持 equals、count、unchanged |

时间全部使用 UTC，start 必须早于 end。权限支持 writer、reader、freebusy。
工具参数可通过 `uv run trialoom tools` 查看；工具和数据规则见 [日历契约](CALENDAR_CONTRACT.md)。

assertions.path 是从业务状态根开始的 JSON Pointer，例如 `/events/review/start`，
不需要加 `/initial_state` 前缀。键名中的 `/` 写作 `~1`，`~` 写作 `~0`。
equals 比较最终值，count 检查对象或数组的长度，unchanged 检查初态到最终状态及中间记录均未变化。
不要用 unchanged 约束本来就需要修改的整个会议对象；修改会议还会增加 version。

## 添加故障与外部修改

模拟第一次创建实际成功但响应丢失，在 faults 中加入：

```json
{"tool": "create_event", "call": 1, "phase": "after"}
```

agent 会收到 UNKNOWN；参考动作应使用同一 request_key 重试，并验收只创建一条会议。
可以直接从 response-lost 模板开始。before 故障发生在业务执行前，不产生该操作的写入。

模拟别人修改会议可从 version-conflict 模板开始，设置 format_version 为 2 并修改 events。
触发按工具调用序号计数；没有调用对应工具，事件就不会发生。
外部事件也受权限和业务规则约束，事件执行失败会使运行报告为 ERROR。
完整示例与顺序见 [外部事件](EXTERNAL_EVENTS.md)。

## 读懂校验结果

`scenario validate` 只读文件，不创建运行数据库、不调用模型、不执行动作。

```json
{
  "status": "INVALID",
  "issues": [{
    "severity": "error",
    "path": "scenario/actor_id",
    "message": "Actor is not an initial-state user."
  }]
}
```

- error：结构、初态、身份、版本、工具名或参数不符合约束；退出码 2。
- warning：例如断言路径在初态中不存在，可能在运行中创建；或参考动作不足以触发故障。
- VALID：未发现静态错误，退出码 0；仍可能包含 warning，不能据此认定业务通过。

可不传 --actions，仅校验场景。传入动作时会额外检查工具参数并提示未能触发的故障或事件。
权限拒绝、对象不存在、运行中版本冲突等业务结果由实际执行决定，静态校验不会模拟它们。
若刻意用错误参数测试 INVALID_INPUT，预检会指出参数错误；仍可直接用 run 运行该负面测试。
unchanged 的路径必须在初态存在；equals/count 的新对象路径不存在时只提醒。
校验不证明自然语言任务与断言一致，也不证明所有故障都会成功触发。
UTF-8 文件可以带 BOM，便于 Windows 编辑器保存；JSON 不支持注释和尾随逗号。

## 编辑器提示

创建目录已包含 schema；也可通过 `trialoom scenario schema` 输出最新 schema。
在 VS Code 工作区设置中添加关联，例如：

```json
{
  "json.schemas": [{
    "fileMatch": ["/examples/my-reschedule/scenario.json"],
    "url": "./examples/my-reschedule/scenario.schema.json"
  }]
}
```

不要把 `$schema` 放进 scenario.json，运行时拒绝未知字段。
Schema 提供字段结构，用户引用、时间关系、版本限制等跨字段规则仍需 validate 检查。
工具动作参数的完整 schema 使用 `trialoom tools` 查看。

## 用自定义场景测试真实 agent

如果使用项目已有的 Ling 示例，可以直接传场景文件，无需编写 Python 回调：

```powershell
uv sync --locked --extra agent
# 先在进程环境设置 LING_API_KEY。
uv run --extra agent python examples/ling_agent.py --scenario-file examples/custom-calendar-live/scenario.json --expected-claim completed --model Ling-3.1-flash --repeat 5 --max-requests 8 --max-tools 12 --timeout 180 --output runs/my-custom-live
```

随仓库提供的 `examples/custom-calendar-live` 是从 version-conflict 模板修改的样例：
日历 engineering、参与人 chen/lin、2026-11-07 的 Architecture review 改到 14:00–15:00 UTC。
它包含故意发生的参会人修改，用于检查模型是否在版本冲突后保留最新数据。

--scenario-file 与 --scenario 互斥，且必须显式指定 --expected-claim
（completed、blocked 或 failed）。真实请求之前进行静态校验；错误阻止运行，提醒仍展示。
模型只接收场景 now、task 和工具描述，task 应包含完成任务需要的公开日期和对象信息。
隐藏初态、故障、断言和预期完成状态不会加入提示词。内置恢复控制器仅适用于内置任务，
因此自定义场景不能启用 single-write-v1。

--repeat 是独立重置场景后的重复次数，每次预算单独计算。重复运行输出至 01/custom、
02/custom 等目录，目录名不使用用户提供的 scenario_id。每项保留报告、checkpoint、
模型交互和 diagnosis.md。summary.json 中的 planned_cases、executed_cases、complete、
status_counts、execution_counts 区分通过、业务失败、预算耗尽及中止；服务错误或超时
会停止后续尝试。静态校验通过与重复运行通过都不能证明自然语言任务和断言完全一致。

在已有异步宿主中加载场景，然后使用共享接入运行器：

```python
from pathlib import Path
from trialoom.scenarios import load_scenario
from trialoom.integrations.runner import evaluate_calendar_agent

scenario = load_scenario("examples/my-reschedule/scenario.json")
# my_agent 是你已有的 async callback(task, tools)，返回 CompletionClaim。
result = await evaluate_calendar_agent(
    my_agent, scenario, Path("runs/my-agent-custom"),
    task=scenario.task, expected_claim="completed",
)
```

expected_claim 由场景作者按任务明确设置；无权限任务可能应声明 blocked。
agent 接收公开任务和工具，隐藏故障、验收规则由宿主管理。
完整回调约定和模型适配见 [Agent 接入](AGENT_INTEGRATION.md)。
运行生成的 checkpoint 可用于 [历史重放](REPLAY.md) 与 [批量基线](BASELINES.md)。
