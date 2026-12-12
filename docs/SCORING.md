# 目标评分与业务验收

模板作者可以给验收目标命名、分配权重、标记关键项，并设置重复测试门槛。目标依据服务器实际保存的状态和步骤记录检查。模型继续接收公开任务和工具契约。

## 给模板增加规则

在环境定义顶层添加 scoring，与 scenario、expected_claim 并列。

```json
{
  "scoring": {
    "minimum_score": 100,
    "minimum_runs": 3,
    "minimum_success_rate": 1,
    "goals": [
      {"id": "route", "name": "正确分流工单", "checks": [0], "weight": 80, "critical": true},
      {"id": "preserve", "name": "保留客户信息", "checks": [1], "weight": 20, "critical": true}
    ]
  }
}
```

checks 使用 scenario.assertions 的零基索引，一个目标可以关联多条断言，全部通过才算完成。每条断言必须且只能归属于一个目标。上传时拒绝漏项、重复引用、越界索引、重复目标 ID 和非法权重。weight 为 1–10000 的整数，minimum_score 范围为 0–100，minimum_success_rate 范围为 0–1。

可直接上传 [带评分的工单模板](../examples/environments/ticket-triage-scored.json)。它要求正确分流并保留客户信息，至少重复三次且全部达标。

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host 'Trialoom 用户令牌' -MaskInput
$template = uv run trialoom templates upload examples/environments/ticket-triage-scored.json | ConvertFrom-Json
$env:TRIALOOM_API_KEY = Read-Host '模型 API 密钥' -MaskInput
uv run --extra agent trialoom model-test --base-url https://your-provider.example/v1 --model YOUR_MODEL --agent-name triage-v1 --environment $template.environment --repeat 3
```

旧模板继续可用。未配置 scoring 时，自动把每条断言作为等权目标，最低分为 100、最低样本数为 1、最低达标比例为 100%。旧模板导出的 JSON 和内容引用保持兼容。

## 单次结果如何计算

得分等于已完成目标权重之和除以全部目标权重之和，再乘以 100。报告显示两位小数，同时保存 earned_weight 和 total_weight。与门槛比较时使用未舍入值。

本次 qualified 为 true 需要执行状态 OK、完成声明与预期匹配、环境验收过程正常、全部关键目标完成，并达到 minimum_score。执行超时、预算耗尽、取消和结构化输出错误都会阻止本次达标。缺少某项验收证据时，该目标记录 evaluated=false。

关键项实行零容忍，多次运行中任何一次已确认的关键目标失败，汇总结论即为 NOT_MET。普通目标可以有不同权重和容错门槛。例如，最低分设为 80 时，缺失一个权重为 10 的非关键目标可能仍满足本次要求。原 report.status 继续表示所有状态断言的严格 PASS/FAIL/ERROR，assessment.qualified 表示模板作者配置的业务要求是否满足。

执行异常可能同时出现目标得分 100 和 qualified=false。例如会议已经正确改期，但完成输出无效。报告会保留已完成目标，并列出 execution 或 completion_claim 阻断项。

## 查看单次报告

空间完成后，用户 result 接口增加 assessment 字段。运行目录保存 assessment.json 和 UTF-8 编码的 assessment.md。每个命名目标附带对应断言、期望值、实际值和该路径发生变化的步骤号。既有 report.json、result.json、checkpoint.json 和 diagnosis.md 继续提供原始验收和运行证据。

```powershell
$headers = @{Authorization = 'Bearer ' + $env:TRIALOOM_USER_TOKEN}
$result = Invoke-RestMethod "http://127.0.0.1:8765/v1/spaces/SPACE_ID/result" -Headers $headers
$result.assessment.goals | Format-Table name,passed,critical,weight
```

Python 本地接入可向 evaluate_calendar_agent 传 scoring=Rubric(...)，得到同样的评分文件。

## 多次运行的达标结论

每条流程的 `minimum_runs` 可设为 1–1,000。工作台和 `suite-connect` 每套最多运行 10 轮。比如一条流程要求 12 次，可按相同版本、相同运行标识分别运行 10 轮和 2 轮。在工作台「运行记录」中勾选这两套已完成的环境测试，点击「汇总所选」即可查看各流程是否满足门槛。旧版高于 1,000 次的规则仍可读取，重新运行前需要调整并保存为新版本。

`model-test` 每批最多汇总 1,000 个空间。总数等于每轮所选环境的测试点数之和乘以 `--repeat`，独立用例每轮算 1 个空间。会议环境每轮有 12 个点，单批最多 83 轮。若批次过大，CLI 在创建空间和请求模型前提示可用轮数。多批次的样本需要显式选取，单次 `assess` 最多接收 1,000 个空间。

CLI 支持按整套、指定流程或独立空间汇总。使用完整 ID 替换示例中的占位符，本机模式可自动建立会话，团队模式需设置 `TRIALOOM_USER_TOKEN`。

```powershell
uv run trialoom assess --suite SUITE_1 --suite SUITE_2
uv run trialoom assess --suite SUITE_1 --suite SUITE_2 --workflow billing-flow
uv run trialoom assess --space SPACE_1 --space SPACE_2 --space SPACE_3 --format markdown
```

默认输出 JSON。`POST /v1/assessments` 接受 `{"suite_ids":["SUITE_1","SUITE_2"]}` 或 `{"space_ids":["SPACE_1","SPACE_2"]}`，同一请求只能选一种。套件必须全部执行完毕，可加 `"workflow":"billing-flow"` 指定各套中的同一测试点 ID。缺少指定流程、重复选择或超出空间总数上限时，整次请求会报错。只有所属用户可以汇总，空间和套件的智能体令牌均无权调用此接口。

规则、场景内容或预期完成状态不同的运行分别成组，同一规则下的不同 agent_name 也分别成组。不同模板的高分不会补偿另一组的低分。用户应为不同模型、提示词或 agent 版本提供不同的 agent_name，model-test 可用 --agent-name 设置。此标识由调用方提供。

| 结论 | 条件 |
| --- | --- |
| NOT_MET | 已出现关键目标失败，或样本数达到门槛后，达标运行比例仍低于要求 |
| INSUFFICIENT_EVIDENCE | 样本数不足，或存在运行中空间、旧版未评分证据 |
| MET | 所选各组均满足规则，且所选证据完整 |

关键失败优先于样本不足。执行异常按未达标运行计入分母。重复空间 ID 和重复运行证据无法增加样本数。能力范围不匹配的请求不创建空间，因此不进入业务通过率。汇总包含 groups、pending 和 unscored，说明每组实际样本和缺失证据。

新评分文件会随新运行生成。历史完成目录缺少评分时列入 unscored，汇总保留证据不足状态。评分规则随模板内容引用固定，调整规则后应加载新版本重新测试。

assess 退出码为 MET=0、NOT_MET=1、INSUFFICIENT_EVIDENCE=3。model-test 根据业务结论使用相同退出码，执行或连接错误返回 2，并在 JSON 中保留业务结论及已处理次数。其输出还包括每次的 score、qualified 和整体 business_assessment。

`model-test` 的 `coverage` 按所选环境和轮次统计完整执行（executed）、能力不匹配（skipped）、执行出错（errors）和未开始（not_started）。只有全部选择均执行完毕才返回 `complete=true`。部分通过、其余跳过时，整批为 `INSUFFICIENT_EVIDENCE`，退出码为 3。执行错误时顶层 `status` 为 `ERROR`，退出码为 2。已有证据确定不达标时，业务结论仍保留 `NOT_MET`。

这些结论适用于所选模板、所选运行与作者设定的门槛。minimum_runs 是用户的样本量要求。验收结果的业务覆盖程度取决于模板中的目标、测试数据和故障设定。

## 整套环境报告

整套报告集中列出各流程、各轮次的目标名称与状态：已完成、未完成、证据不足。
关键目标单独标记；点击目标证据可进一步查看期望值、实际值和变化步骤。
流程尚未执行、仍在运行或历史评分文件缺失时，显示「尚无评分证据」，不会直接计作目标失败。
目标计数按流程和轮次累加，同一个目标重复测试三次即有三个结果。

「验收结论依据」按规则组列出实际样本数、最低样本数、达标次数和达标比例要求，
并解释关键目标失败、样本不足或执行异常。目标全部完成但完成声明错误时，
报告仍保留 100 分和已完成目标，同时指出完成声明这一未达标原因。
允许非关键目标容错的规则也可能出现未完成目标但业务达标，结论遵循模板门槛。

`GET /v1/suites/{id}/result` 的 `goal_summary` 汇总 completed、unmet、unverified 和
unscored_points；有评分的 test_points 增加 run_id、goals、blockers、minimum_score。
goals 为不含原始业务值的简要目标结果，详细证据仍由空间 result 接口提供。
这些数据仅向套件所属用户开放，智能体令牌不能读取验收报告。
