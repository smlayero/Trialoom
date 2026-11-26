# 离线行为重放

更新：2026-10-23。重放从原场景初始状态创建新运行，按历史顺序重新执行已记录的动作，
比较每步证据及最终运行状态。不调用模型，不写入原运行。

## 使用

从已有数据库导出完整快照，再重放：

```powershell
uv run trialoom snapshot runs/my-run/run.sqlite3 --output runs/replay-source.json
uv run trialoom replay runs/replay-source.json --output runs/replayed
```

输入必须是完整 checkpoint，不能只提供 report.json 或 steps.jsonl。
输出目录必须尚不存在；拒绝复用已有目录，防止覆盖证据。
版本 1 和带原生外部事件的版本 2 均支持。环境 ID 和行为版本必须与当前环境一致；
本命令不负责迁移不兼容的环境契约。

Python 宿主可显式传入待比较的环境实现：

```python
from pathlib import Path
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.replay import replay_checkpoint
from trialoom.snapshots import load_checkpoint

# Inside an async host function:
result = await replay_checkpoint(
    load_checkpoint("runs/replay-source.json"),
    Path("runs/replayed"),
    CalendarEnvironment(),
    implementation="my-candidate-build",
)
```

## 判定与比较范围

| 退出码 / status | 含义 |
| --- | --- |
| 0 / MATCH | 已记录动作的所有步骤和最终运行状态一致 |
| 1 / DIVERGED | 检出行为差异，保存首个分歧后停止 |
| 2 / ERROR | 原记录或重放存在内部执行错误，或输入、文件操作、持久化检查失败 |

每步比较执行者、动作、真实结果、公开回执、故障阶段、前后状态及完整外部事件记录。
数组按整体值比较，对象字段递归比较；使用 JSON Pointer 定位，区分缺失、null 和 JSON 类型。
公开 UNKNOWN 即使完全一致，隐藏的真实结果或状态发生变化也会被检出。
事件使用原计划重新触发，不从历史直接复制结果。request_key 保留原值，幂等缓存从空开始重建。

所有步骤一致后，再检查最终状态、步数、工具计数、故障进度、事件进度和幂等缓存。
该项分歧标记为 scope=runtime、step=最终步数；它只表示结束时发现运行状态差异，
不能据此断言某个中间步骤首次改变了缓存。逐步分歧标记为 scope=step。

比较忽略新 run_id、origin、软件/实现标识和宿主异常诊断文本；这些属于运行身份或诊断。
原始诊断仍留在步骤证据中，ERROR 即使被相同地重现也不会判为 MATCH。
包版本与实现标识分列在重放报告中，不要求两者相同，以便比较同一行为契约下的实现变化。

只重放输入快照中已经发生的动作。空历史可返回 MATCH、executed_steps=0；
未完成任务的历史前缀也可 MATCH。报告分别列出原业务判定和重放当前位置的业务判定。
业务 FAIL 能被一致重现，因此 MATCH 不表示 agent 完成任务。
首个分歧或执行错误之后的动作不再执行，也不声称它们已被验证。

## 产物和完整性

新目录包含：

- source-checkpoint.json：原始输入副本，摘要和历史身份保留。
- run.sqlite3、steps.jsonl、report.json：重新执行的环境证据及当前位置业务判定。
- checkpoint.json：重放结果的完整快照；内部不一致导致验证失败时可能缺失。
- replay.json、replay.md：结构化与可读比较报告，含步骤数、身份、输入摘要和首个分歧。

输入先做摘要、步骤连续性、事件计划和状态链检查。不会使用当前实现的 prepare
预先验证旧写入是否仍被接受，否则参数校验规则的变化会在执行前被遮蔽。
源缓存与最终状态通过实际重放比较；结构自洽不等于来源真实，摘要不是签名。

文件或 SQLite 写入异常会返回 CLI ERROR/退出码 2，可能只留下部分输出；
没有完整 replay.json 的目录不能被算作 MATCH。取消或进程中断也没有完成判定。
已接受调用仍遵循运行器原有的原子提交与取消语义。

本功能检验环境的动作轨迹，不重跑模型、恢复控制器或网络传输。
它也不比较旧版验证器输出、任意真实服务状态或不同环境行为版本。
没有精确源码身份时，只能声称当前实现重现了输入记录的行为，不能声称重现了原软件构建。
所有产物含宿主隐藏信息，不应重新提供给模型。

## 验证

专项测试覆盖全部 24 条标准正反例、空与未完成前缀、格式 1 历史快照、
公开/隐藏回执和状态分歧、原生外部事件、输入验证行为变化、最终幂等缓存比较、
内部错误重现、输入摘要、环境版本及已有目录保护，以及 CLI 的三类退出码。
CI 配置在独立 wheel 安装后追加版本冲突重放烟测；远程矩阵尚未执行。

多条历史记录可通过 [baseline create/run](BASELINES.md) 固定内容摘要并批量比较，汇总升级门禁结果。
