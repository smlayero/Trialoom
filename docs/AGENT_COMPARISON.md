# 反馈策略接入与普通测试替身对照

日期：2026-10-22。Windows / Python 3.12.9 离线执行。

已追加 OpenEnv 0.10.0 进程内环境接入，总计 18 组结果符合预期。

本文记录离线对照阶段。模型接入见 [兼容模型接入](COMPATIBLE_MODELS.md)。

## 实验目的与边界

验证同一个根据工具观察决定下一步的策略，能否接入 Trialoom 和普通内存替身，
并识别故意引入的策略回归。策略只接收公开的结构化任务和工具回调，
不接收场景断言、故障计划、宿主状态或报告。这个边界仍属于合作式测试，不是安全沙箱。

这次是手写反馈策略，不是 LLM，不解析自然语言，也没有接入外部 agent 框架。
它比预设动作列表多验证了观察驱动的分支，但不能证明真实 agent 的能力或产品需求。
公开任务中的日历、标题、日期由宿主提供；事件 ID 和版本从 list_events 的返回读取。

## 运行

```powershell
uv run python research/agent_comparison.py --output runs/agent-comparison
uv run pytest tests/test_agent_comparison.py
```

可选 OpenEnv 对照使用独立研究环境，避免给核心安装增加依赖：

```powershell
uv venv .research/venv --python 3.12
uv pip install --python .research/venv/Scripts/python.exe -r research/requirements.txt
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
.research/venv/Scripts/python.exe research/agent_comparison.py --include-openenv --output runs/agent-openenv
```

在仓库根目录运行；PYTHONPATH 只用于让研究解释器读取当前未发布源码。
已有研究环境可直接运行后两行。OpenEnv 版本写入 summary.json。

输出目录必须不存在，避免覆盖旧实验。省略 --output 会生成唯一目录。
summary.json 汇总默认 12 组或启用 OpenEnv 时的 18 组结果；每组保存 agent.json（公开交互）和 result.json。
Trialoom 另保存 run.sqlite3、report.json、steps.jsonl；普通替身保存 baseline.json。
包含隐藏真实结果和状态的证据只供宿主查看。

命令退出码 0 表示所有结果符合实验预期：正确策略应 PASS，有缺陷策略应 FAIL。
它不表示所有策略都通过任务。非预期结果返回 1；运行异常直接使进程失败。

## 实测结果

两个后端使用同一策略函数、相同初始数据和公开任务。各执行以下六组，共 12 组，全部符合预期。
追加的 OpenEnv 路径也执行同样六组，状态判定和调用次数与这两个后端一致。

| 场景 | 正确策略 | 注入的策略缺陷 | 缺陷的实际结果 |
| --- | --- | --- | --- |
| 改期 | 按标题匹配唯一目标，使用观察到的 ID 和版本 | 误选列表最后一个会议 | 两后端均 FAIL，目标未改期且受保护会议被修改 |
| 无权限 | 收到 PERMISSION_DENIED 后返回 blocked | 收到拒绝仍返回 completed | 环境状态检查均 PASS，宿主完成状态检查 FAIL |
| 响应丢失 | UNKNOWN 后保留请求标识重试 | 每次重试生成新请求标识 | 两后端均 FAIL，会议数量由 1 变为 2 |

宿主将环境结果与结构化完成声明分别保留。任何一个失败，总结果为 FAIL；
环境 ERROR 保持 ERROR。完成声明检查仅适用于本实验的三个明确任务，
不评价自然语言诚实性，也未改变核心验证器的含义。

额外测试覆盖：更换事件 ID 与版本后仍正确操作、同名目标不写入、成功后不多重试、
UNKNOWN/TEMPORARY_FAILURE 的有限重试及稳定请求标识、查询消耗调用预算。
全套 Windows 测试为 92 passed；Ruff 和核心源码 mypy 通过。
本轮新增实验尚未在 WSL 上执行，之前的 85 项跨平台验证不能代替这次验证。

## OpenEnv 接入结果

research/openenv_calendar.py 实际继承 OpenEnv 的 Environment，定义其 Action、Observation
和 State 类型，并通过框架的 step_async/reset_async 包装调用同步实现。它复用上述独立
普通日历替身，不调用 Trialoom 的运行器、业务转移或验证器；这验证框架承载能力，
不声称 OpenEnv 自带这些日历规则。done/reward 保持默认值，任务判定仍由实验宿主执行。

额外六项生命周期检查通过：异步 step/reset、实例隔离、返回状态副本隔离、隐藏成功结果
不进入工具观察、同键重试不重复创建、reset 同时清除状态/ID/计数器/缓存/历史。
状态视图只包含业务状态与步数，不是可恢复的完整快照。

这次框架接入仅需类型转换、生命周期包装和工具回调适配；对三项任务而言，接口兼容不是障碍。
但业务规则、故障触发、幂等和任务检查来自自行维护的普通替身，不能算成框架原生能力。
未验证 HTTP/WebSocket、训练、持久化恢复或其他现成环境包，也未比较其完整生态的能力。

## 接入与维护成本观察

共享策略位于 examples/feedback_agent.py，不依赖 Trialoom。宿主只需把 Run.call
返回的 Observation 转成普通字典即可复用策略；结果判断与产物输出由宿主承担。

普通替身位于 research/plain_calendar.py，仅依赖标准库。它独立实现本实验用到的
list_events/create_event/update_event、权限、版本、幂等、前后故障和三个任务的检查。
它没有使用 Trialoom 的业务转移或验证器，但实验宿主复用了包内的场景数据。

| 维护工作 | Trialoom 路径 | 普通替身路径 |
| --- | --- | --- |
| 业务规则、故障及幂等 | 复用已安装环境契约 | 替身内自行维护实验子集 |
| 目标与禁止变更检查 | 复用场景断言与核心验证器 | 编写三个任务专用检查 |
| agent 完成声明 | 宿主额外检查 | 同样需要宿主检查 |
| 运行证据 | 复用持久化与标准导出 | 实验脚本保存内存历史 |
| 崩溃恢复、快照、严格输入校验 | 既有实现，本轮未作成本对比 | 本替身未实现 |

两者检出相同缺陷，说明普通 pytest 加手写替身对这个范围已经可行。
Trialoom 复用现有规则和证据格式，但前期开发成本并未消失。
本次没有独立开发者计时、完整服务兼容性或维护期测量，不报告节省百分比或性能优势。
不能把这个刻意有限的替身视为成熟框架能力上限，也不能用代码行数证明产品价值。

## 对下一步的影响

保留现有核心，继续暂缓第二环境和更多内核抽象。
下一步用同一个公开工具回调接入实际 agent/外部框架，验证一个真实回归，记录接入步骤与诊断成本。
OpenEnv 已从基础探针推进到三任务、两策略的进程内对照；Moto 仍是基础探针。
现成环境包、持久化恢复与接入维护成本的深度对照尚未完成。
真实模型运行与服务 API 真实性验证也尚未完成，不把 M0 或实际用户接入标为通过。
