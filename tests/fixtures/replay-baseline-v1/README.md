# 固定历史环境基线

2026-10-26 从现有运行导出，清单 revision 为 `2026-10-26-v1`。
JSON 为完整环境 checkpoint，没有转换事件机制或改写已有结果。

| 条目 | 来源（项目根目录下） | 说明 |
| --- | --- | --- |
| case-001 | runs/ling-policy-create-5/01/response-lost/run.sqlite3 | 真实模型配合单次写入控制器的响应丢失轨迹，格式 1 |
| case-002 | runs/ling-policy-other/no-permission/run.sqlite3 | 真实模型权限拒绝轨迹，格式 1 |
| case-003 | runs/ling-conflict-baseline-3/01/version-conflict/run.sqlite3 | 真实模型原策略，旧字段覆盖，业务 FAIL；格式 1 宿主独立写入 |
| case-004 | runs/ling-conflict-policy-3/01/version-conflict/run.sqlite3 | 真实模型加控制器，格式 1 宿主独立写入 |
| case-005 | runs/events-regression-installed-v2/version-conflict/correct/run.sqlite3 | 固定正确动作，格式 2 原生外部事件 |
| case-006 | runs/events-regression-installed-v2/version-conflict/counterexample/run.sqlite3 | 固定错误反例，格式 2 原生外部事件 |

这里只固定环境收到的动作和环境证据，不包含模型对话、控制器内存、API 密钥或模型最终声明。
因此基线 MATCH 不代表真实模型执行成功；例如 case-003 原模型预算耗尽的执行状态不属于环境重放判定。
历史竞争写入仍作为当时独立提交的动作重放，未伪装成格式 2 事件。

清单固定每份 checkpoint 的内容摘要。修改业务实现后运行这些固定文件，不能先用新实现
重新生成预期结果再声称兼容。需要接受行为变更时，人工审阅分歧，另建 revision 和目录并保留旧版。
摘要用于检测意外变更，不是来源签名。文件随源码分发和 CI 使用，不放入 wheel；wheel 命令可读取这份独立数据目录。
