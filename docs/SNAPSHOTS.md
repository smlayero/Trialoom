# 完整快照、恢复和重置

保留快照格式 1，带外部事件的场景使用格式 2。适用于合作式开发测试，所有快照均为宿主产物。

## 三种不同操作

| 操作 | 接口 | 状态和步骤 | 运行身份 |
| --- | --- | --- | --- |
| 打开现有运行 | Run.open(database, environment) | 继续同一数据库的当前位置 | 保持 run_id |
| 从完整快照恢复 | Run.restore(new_database, checkpoint, environment) | 保留快照状态、步骤、证据、故障进度、外部事件进度和幂等记录 | 新 run_id，记录来源 |
| 重置为初始场景 | source.reset(new_database) | 业务状态、ID 计数器、调用计数、故障、外部事件和幂等记录恢复初态；步骤从 0 开始 | 新 run_id，记录来源 |

恢复和重置都要求新的数据库路径。原运行可以继续使用，历史证据不会被覆盖。重置表示开始新的实验，不会抹去原运行的失败。

## CLI

`report`、`export`、`snapshot`、`restore`、`reset` 和 `replay` 都会根据原场景的环境 ID 和行为版本选择日历或记录引擎。Python 宿主可用 `await Run.open(path)` 自动选择内置引擎，也可显式传入已匹配的环境实例。

```powershell
uv run trialoom demo response-lost --output runs/source
uv run trialoom snapshot runs/source/run.sqlite3 --output runs/checkpoint.json
uv run trialoom restore runs/checkpoint.json --output runs/restored
uv run trialoom reset runs/source/run.sqlite3 --output runs/reset
```

restore/reset 可加 `--actions remaining-actions.json`，在新运行上继续执行显式动作：

```powershell
uv run trialoom restore runs/checkpoint.json --output runs/continued --actions remaining-actions.json
```

快照与目标数据库均不覆盖已有文件。snapshot 成功返回 SNAPSHOT_SAVED；restore/reset 不带动作文件时，成功创建运行返回 RESTORED/RESET 和退出码 0，另外以 verification_status 展示当前位置的验证结果。尚未完成目标的快照可能是 FAIL，这不代表恢复失败。带动作文件时，退出码遵循 PASS=0、FAIL=1、ERROR=2。配置或文件操作出错返回 2。

report.json 和 steps.jsonl 是报告与证据导出；只有 snapshot 命令生成的完整 JSON 文件可以交给 restore。

## Python

```python
from trialoom.api import Run
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.snapshots import load_checkpoint

# Inside an async host function, after creating a source run:
checkpoint = await source.save_checkpoint("runs/checkpoint.json")
checkpoint = load_checkpoint("runs/checkpoint.json")
async with await Run.restore("runs/restored.sqlite3", checkpoint, CalendarEnvironment()) as resumed:
    result = await resumed.call("create_event", arguments, request_key="original-request-key")
    report = await resumed.report()

async with await source.reset("runs/reset.sqlite3") as fresh:
    assert (await fresh.snapshot()).step == 0
```

也可以用 `await source.checkpoint()` 获取内存中的完整快照；`await source.snapshot()` 仍是原有的运行状态查看接口，不包含完整步骤证据。

## 一致性与来源

CLI 与 `trialoom serve` 启动的任务在快照和运行报告中记录 `implementation`。从 Git 源码运行时优先记录提交哈希，本地有未提交改动时追加 `-dirty`。安装包可通过 `TRIALOOM_BUILD_REVISION` 声明完整的 40 或 64 位十六进制提交哈希，记录为 `build:<哈希>`。缺少可用标识时记录 `version-only:<版本>`。声明的哈希需由构建方核实，带本地改动的哈希不能唯一确定实际源码。

一次 SQLite 读取事务同时取得运行状态与全部步骤，避免在不同时间分别读取到状态和证据。文件保存场景、固定时间、当前业务状态、ID 计数器、工具调用计数、已触发故障、幂等记录，以及每一步真实结果和 agent 观察。

文件带 SHA-256 内容摘要。加载和恢复会检查格式、场景摘要、步骤连续性、状态衔接、执行者、调用计数、故障记录和幂等证据；环境及其行为版本必须匹配。截断、摘要错误或状态链不完整的文件不能创建有效的新运行。

文件写入采用独占创建；进程在写入时退出可能留下不完整文件，加载时会拒绝它。完整快照并不等于已签名或防伪的证据，不能把摘要当作恶意篡改隔离。

新运行与报告中的 origin 记录操作类型、来源 run_id、来源 step、来源快照摘要及软件/实现标识。原有格式 1 的运行仍可读取；origin 是新增的可选元数据。

从快照恢复只加载已保存的业务结果，不重放旧的业务写入。因此在“写入成功但响应丢失”后恢复，相同 request_key 仍返回原成功结果，不会创建第二个会议；后续故障继续按原来的工具调用序号触发。

恢复时会重新做数据校验与已成功请求的参数规范化，不重新执行历史 transition。状态等价性由测试验证；没有匹配源码身份时，不声称严格源码重放。模型会话、提示历史和客户端传输状态需要调用方自行管理，不包含在环境快照内。

若需重新执行历史动作以检查行为变化，使用独立的 [trialoom replay](REPLAY.md)。它从原始初态运行并比较证据，不延续快照当前位置。


格式 2 会保存并验证外部事件的计划、已执行 ID、顺序与中间状态；恢复后不重复执行，reset 清空进度。
格式 1 省略新增空字段以保留旧摘要。详见 [EXTERNAL_EVENTS.md](EXTERNAL_EVENTS.md)。
