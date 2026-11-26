# 自定义日历场景

来源模板：`version-conflict`。在此目录执行：

```powershell
trialoom scenario validate scenario.json --actions actions.json
trialoom run scenario.json --actions actions.json
```

修改 scenario.json 的 task、initial_state、faults、events 和 assertions。
actions.json 是参考动作，不是 agent；修改目标后请同步调整它。
task 是文字说明，验收以 assertions 为准；不要只修改任务描述。
校验 VALID 仅代表静态配置通过，不保证动作能完成任务。
时间使用 UTC 整秒，如 2026-10-23T11:00:00Z。
外部事件需要 format_version 为 2。
编辑器可将 scenario.json 关联到 scenario.schema.json；不要向场景添加 $schema 字段。
JSON Schema 只提供结构提示，跨字段和引用检查请使用 validate。
接入真实 agent 时通过 load_scenario 加载场景并传给 evaluate_calendar_agent；只向 agent 提供公开任务和工具，不提供场景中的隐藏验收与故障。

