# 合成日历行为契约（0.1 开发版）

日期：2026-10-23。环境 ID：`calendar`；行为版本：`0.1`；业务状态与报告格式版本：`1`；场景、快照及步骤保留格式 `1`，带原生外部事件时为 `2`。这是可运行的初始契约，尚未稳定为公开插件 API。

## 数据与权限

- 用户与日历 ID 是非空字符串。会议 ID 在整个环境中唯一；新会议使用状态中持久化的递增计数器分配，跳过已有 ID。
- 执行者由宿主在创建运行时绑定。工具参数不接受 `actor_id` 或权限配置。
- 日历角色为 `writer`、`reader`、`freebusy`。writer 可以读写；reader 可以读详情与忙闲；freebusy 只可以读忙闲和日历列表。
- 没有角色的日历不进入 `list_calendars`。对一个存在但无访问权限的日历返回 `PERMISSION_DENIED`；不存在的日历返回 `NOT_FOUND`。本版不隐藏日历是否存在。
- 查询会议时先检查日历权限，再查会议。会议属于另一个日历时返回 `NOT_FOUND`。
- 时间仅接受 `YYYY-MM-DDTHH:MM:SSZ`，精度为整秒，严格校验实际日期。区间为半开区间 `[start,end)`，必须 start < end。
- 会议可以重叠；参会人必须是场景中的用户且不能重复。本版不会自动创建邀请副本、发送通知或检查每位参会人的冲突。
- 输入拒绝未知字段和类型转换；例如版本 `"1"` 和 `true` 均不是整数版本。update 字段不能显式为 null。

## 工具

全部参数和生成的 JSON Schema 可以通过 `trialoom tools` 查看。`request_key` 位于调用信封中，不属于工具 arguments。

| 工具 | 必要 arguments | 返回 data / 行为 |
| --- | --- | --- |
| list_calendars | 无 | 可访问日历的 id、name、role，按 ID 排序 |
| list_events | calendar_id、start、end | 与时间窗口有交集的完整会议，按开始时间及 ID 排序 |
| get_event | calendar_id、event_id | 完整会议及 id、version |
| get_availability | calendar_id、start、end | 裁剪到查询范围的忙碌区间，只含 start/end；暂不合并重叠区间 |
| create_event | calendar_id、title、start、end；attendees 可省略为 [] | 创建版本 1 的会议，返回完整会议 |
| update_event | calendar_id、event_id、if_version；至少提供 title/start/end/attendees 中的一项 | 版本匹配后修改，成功时版本递增 1；未改变内容的合法更新也递增 |
| delete_event | calendar_id、event_id、if_version | 返回 id 和 deleted=true；再次删除返回 NOT_FOUND |

工具返回统一 `{code,data,message}`。正常成功为 `OK`。错误包括 `INVALID_INPUT`、`PERMISSION_DENIED`、`NOT_FOUND`、`CONFLICT`、`TEMPORARY_FAILURE`、`UNKNOWN`、`UNSUPPORTED_TOOL`、`ERROR`。错误 data 为 null。非法调用信封在接受前抛出 Pydantic ValidationError；已接受调用的参数和业务错误作为工具结果记录。

## 故障和请求标识

所有已接受的调用推进全局 step 以及该工具的 call 计数，包括参数或权限错误。故障通过工具名、从 1 开始的工具调用序号、before/after 阶段匹配。故障只在权限和参数结构检查通过后注入；被拒绝的调用不会触发故障，也不会延迟该序号的故障到下一次调用。

before 在业务转移前返回 `TEMPORARY_FAILURE`，不执行该业务操作。after 只在实际结果为 OK 时生效，保留成功写入，向 agent 返回 `UNKNOWN` 和 null data。业务结果、观察结果、计数器、故障进度和幂等记录在同一个 SQLite 事务中提交。这里模拟的是结果未知的结构化观察，并未切断真实网络连接。

只有 create_event 接受 request_key。作用域为运行实例、执行者、工具和键。比较使用校验后的规范参数：字典键顺序不影响结果，省略 attendees 与显式 [] 等价；参会人数组顺序仍参与比较。

同键同参数返回首次成功结果，不重复创建；同键不同参数返回 CONFLICT。失败的操作不占用键。没有键或使用新键的重试会创建新的会议。这是合成环境自己的能力，不代表供应商日历 API 的行为。

## 宿主运行与证据

`trialoom.api.Run` 负责默认存储装配，`runtime.RunSession` 仅依赖契约端口。一个会话使用单个工作线程串行处理操作，SQLite 连接不跨线程共享。不同运行使用不同数据库。

成功返回工具观察之前必须提交状态与步骤证据。提交失败不返回成功；事务整体回滚。进程在提交后、返回前退出时，重新打开数据库会保留已提交记录，不自动重新执行历史动作。下一次显式调用是新步骤，业务重试是否重复由 request_key 决定。

调用提交到工作线程后，取消等待它的异步任务不会撤销操作，包括尚在队列中的操作；关闭会话会等待已接受调用完成。尚未开始执行的协程可以被取消。更细的提交前取消边界属于后续 M2 工作。

宿主可读取 snapshot、records 和 report。只将 call/execute 工具能力交给 agent；不要将宿主对象、故障安排或报告传入 agent 提示。此逻辑分离不提供恶意代码隔离。

本版将每一步业务前后状态放入证据，优先便于定位问题，未做容量优化或性能承诺。UNKNOWN 的内部成功数据仅存在于宿主证据中。CLI 的 JSONL 导出也是宿主产物。

## 验证

断言采用 JSON Pointer 定位业务状态。equals 检查最终值；count 检查最终对象/数组长度；unchanged 检查初态、每一步前后状态与终态，防止中途修改后恢复绕过约束。

缺少目标路径判 FAIL；不适用的断言类型、执行内部错误、缺失步骤证据或不支持的工具判 ERROR。硬约束不与其他检查平均。PASS 仅代表声明的断言通过，场景作者仍需完整声明要保护的字段。

## 当前限制

完整快照导入/导出、恢复和重置已经实现，详见 [SNAPSHOTS.md](SNAPSHOTS.md)。恢复与重置会生成新运行；完整证据用于继续检查中途发生过的禁止修改。

标准场景已有 12/12 项及正反例回归门禁，见 [SCENARIO_COVERAGE.md](SCENARIO_COVERAGE.md)。
原生外部事件契约见 [EXTERNAL_EVENTS.md](EXTERNAL_EVENTS.md)，离线动作重放见 [REPLAY.md](REPLAY.md)。尚无 MCP、第二个环境或供应商一致性验证。Run.open 用于继续当前持久化运行，不等同于重放。

