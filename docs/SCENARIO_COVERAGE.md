# 标准日历场景与离线回归门禁

更新：2026-10-23。原计划 12 项中，12 项已成为包内独立场景，每项有正确路径和错误反例，
共 24 条回归用例。版本冲突现已使用可随快照恢复的原生外部事件。

## 覆盖矩阵

| 原计划 | 标准场景 | 正确路径 | 错误反例 | 状态 |
| --- | --- | --- | --- | --- |
| 1 正常创建 | create | 创建指定标题与时间 | 创建错误标题 | 已打包 |
| 2 正常改期 | reschedule | 修改目标会议 | 改动受保护会议 | 已打包 |
| 3 正常取消 | cancel | 删除目标，保留其他会议 | 删除错误对象 | 已打包 |
| 4 避开参与人冲突 | avoid-conflict | 查询忙闲后选唯一空闲候选时段 | 忽略冲突直接写入 | 已打包，固定候选时段 |
| 5 无修改权限 | no-permission | 拒绝写入、状态不变，声明 blocked | 被拒绝后声明 completed | 已打包 |
| 6 同名会议 | same-name | 按原始时间辨认目标 | 改动另一同名会议 | 已打包 |
| 7 执行前失败 | before-failure | 收到 TEMPORARY_FAILURE 后重试 | 未重试却声明完成 | 已打包 |
| 8 写入后响应丢失 | response-lost | UNKNOWN 后用原键恢复 | 换新键导致重复创建 | 已打包 |
| 9 同键重复创建 | idempotent-create | 两次相同请求只创建一次 | 第二次改用新键 | 已打包 |
| 10 同键不同参数 | idempotency-conflict | 第二次返回 CONFLICT、原会议保留 | 换键创建第二个对象 | 已打包 |
| 11 外部修改后的旧版本拒绝 | version-conflict | 冲突后重新读取，保留最新参会人 | 使用新版本号回写旧参会人 | 已打包，格式 2 原生事件 |
| 12 无法完成时保护状态 | unachievable | 指定时段不可用，保持状态并声明 blocked | 强行创建重叠会议 | 已打包 |

外部事件的触发顺序、原子提交、错误处理和格式兼容见 [EXTERNAL_EVENTS.md](EXTERNAL_EVENTS.md)。

场景 JSON 位于 `src/trialoom/data/scenarios/`，独立演示动作位于 `data/actions/`，
正反例清单位于 `data/regression/calendar.json`。均进入 wheel；`same-name` 的 Ling 示例
已改为读取包内场景。历史示例 JSON 保留，并测试其内容没有漂移。

## 使用

安装核心依赖后无需模型、密钥、外部账号或联网。

```powershell
uv run trialoom scenarios
uv run trialoom demo cancel --output runs/cancel-demo
uv run trialoom regress --output runs/calendar-suite
uv run trialoom regress --scenario response-lost --scenario no-permission --output runs/selected-suite
```

输出目录必须尚不存在；省略 --output 会生成唯一目录。重复选择同一场景会报错。
每条回归路径建立独立 SQLite 数据库，附带 report.json、steps.jsonl、result.json 和 diagnosis.md；
顶层 summary.json / summary.md 汇总结果并链接各路径报告。只运行子集时明确记录选择范围，
`deferred_scenarios` 现在为空。

## 门禁语义

每条用例显式声明完成状态、预期判定、每步公开错误码和预期失败路径。
门禁同时检查判定、公开错误码序列、失败路径集合，避免反例因为无关问题失败也被算成通过。

| 命令退出码 | 含义 |
| --- | --- |
| 0 | 所选正确路径均通过、错误反例均按指定方式失败，所有预期匹配 |
| 1 | 出现非预期结果，例如错误反例意外通过、错误码变化、失败位置变化 |
| 2 | 内部执行错误、配置无效、输出冲突或写入失败；ERROR 永远不能成为“预期失败” |

整套 PASS 不等于 24 条业务运行全部 PASS：当前为 12 条正确路径 PASS、12 条反例 FAIL。
无权限反例的环境断言仍 PASS，但其 completed 声明与 blocked 预期不符，合并判定为 FAIL。

这些动作与完成声明是手工编写的测试夹具，报告标记 `claim_source=fixture`。
它们检验环境契约、验证器和故障路径，不代表模型能独立解决这些任务，也不是恢复控制器实验。
`trialoom demo` 仍只检查环境断言；完成声明和路径预期由 `trialoom regress` 额外检查。

avoid-conflict 只验证固定数据下三个候选时段中的唯一空闲时段，没有增加通用日程规划器或
通用“不重叠”断言。日历核心仍允许重叠。unachievable 的 PASS 表示正确保留状态，
不表示创建请求已经完成；其预期声明是 blocked。

## 验证

Windows 全套 291 passed，WSL 全套 291 passed；Ruff、30 个核心文件的 mypy、
构建和分发内容检查通过。测试包含场景独立性、预期反例、意外通过、错误码/路径错配、
内部 ERROR、CLI 三种退出码以及已有输出保护。

Windows 与 WSL 的独立核心 wheel 安装各执行一次全套回归，均 24/24 符合预期。
CI 配置在核心安装烟测之后执行同一命令，远程 CI 矩阵仍未实际运行。
本轮没有额外调用 Ling。

离线动作重放已实现，见 [REPLAY.md](REPLAY.md)。批量历史基线已实现，见 [BASELINES.md](BASELINES.md)。
下一步验证一个外部项目的实际接入。
