# Trialoom 环境搭建手册

把这份文件连同你的业务需求一起交给 AI。它可以据此生成一份可导入 Trialoom 的整套环境 JSON。能操作本地终端的 AI 可以继续校验和导入。导入后可在工作台切换模型 API，也可把测试连接交给自己的 DSH 智能体。

## 把需求交给 AI

可直接复制下面这段，替换业务内容。

> 根据这份手册为我搭建一套 Trialoom 环境。我要测试费用报销审核。智能体先读申请再写审核结果。无凭证时要求补交。有凭证且金额不超过 500 元时通过，超过时转人工。原始申请应保持原值。请涵盖金额边界、超额和缺凭证三个分支，用合成数据。生成 my-environment.json。有本地终端就校验，有已配置的 Trialoom 服务就导入我的私有环境。使用 DSH 跑测试时再创建连接。

你也可以只描述自己的业务流程。最重要的三件事是智能体能操作哪些业务数据、每个分支应产生什么结果、哪些原始数据要保留。业务规则还没定时，可以先给出合理假设并标明待确认项。

## AI 搭建约定

1. 每个 JSON 定义一个业务环境。把同一业务的正常、异常和适用的边界分支放进同一个 `test_points`，至少两条。每条流程独立从自己的业务初态开始，流程内的工具调用共享状态。
2. 用 `records` 模拟业务工具。把申请、订单、知识条目等放进 `initial_state.values`。工具通过 `field` 绑定已存在的字段。`read` 工具接收空对象，`set` 工具接收 `{"value":"文本值"}`。可写字段的初值是字符串，可用 `choices` 限定写入值。真实退款、发邮件、跨系统变更等操作可以先用模拟记录表达。需要其他执行能力时，在交付说明里写明所需引擎。
3. 给智能体的 `task` 写清流程和规则，让它通过工具读取本次业务输入。把每条样例的预期结果写在 `assertions`，把必须先做的动作写成 `tool_order`。所有凭据使用运行进程的配置，环境 JSON 使用合成业务数据。
4. 交付完整 JSON、每条流程的简短清单及采用的业务假设。有终端时运行 `templates validate`，根据返回的 `issues` 修正后再导入。只能对话时，把完整 JSON 交给用户保存并在控制台校验。以实际命令或页面结果为依据报告校验状态。
5. 导入默认保存到「我的环境」。收到公开发布请求后，再走发布流程。使用 DSH 时，生成完成的连接文件交给 DSH 客户端，文件中的套件凭据由客户端读取。

### JSON 字段速查

| 位置 | 规则 |
| --- | --- |
| 根对象 | `name`、`description`、`test_points`。可选 `required_capabilities` 是能力标签数组。整套可包含 2 到 40 个测试点，文件和导入请求都应在 64 KiB 内。 |
| `test_points[]` | 每项包含 `id`、`name` 和 `definition`。`id` 以小写字母开头，可含小写字母、数字、下划线和短横线，最多 64 字符。各点 `id` 和各点的 `scenario_id` 分别保持唯一。 |
| `definition` | 包含 `expected_claim` 和 `scenario`。预期声明为 `completed`、`blocked` 或 `failed`。正确执行“退回补件”或“转人工”本身可以是已完成的业务分支。 |
| `scenario` | 记录引擎使用 `"environment_id":"records"` 和 `"behavior_version":"1"`。还需要 `scenario_id`、`actor_id`、UTC 时钟 `now`、任务 `task`、`initial_state` 和至少一条 `assertions`。 |
| `assertions[]` | `equals` 检查路径的预期值，`count` 检查对象或数组的数量，`unchanged` 检查初态数据是否保持原值。路径用 JSON Pointer，例如 `/values/decision`。`tool_order` 使用 `before`、`after` 两个实际工具名，要求前置工具成功后才首次调用后置工具。 |
| `definition.scoring` | 可选，省略时按断言计分，默认满分才达标。要命名目标或调整权重时，用 `goals`，每个目标的 `checks` 是从 0 开始的断言索引。每条断言须恰好归入一个目标。可设置 `weight`、`critical`、`minimum_score`、`minimum_runs` 和 `minimum_success_rate`，后三项放在 `scoring` 顶层。 |

保存时使用 UTF-8 编码。原文件和紧凑 JSON 请求各自最多 65,536 字节，中文可直接写入。若原文件过大，先去掉缩进和多余空格，再按校验提示精简数据。

每条流程的 `minimum_runs` 为 1–1,000。工作台和 `suite-connect` 每套最多跑 10 轮。若业务要求超过 10 轮，请在交付说明中写明分批轮数，保持版本和运行标识一致。完成后在「运行记录」勾选各套测试，或用 `trialoom assess --suite ID1 --suite ID2` 汇总。单次汇总和单批 `model-test` 最多覆盖 1,000 个空间。跨套汇总超限时，可在 `assess` 后加 `--workflow 流程ID` 分别验收。

## 可直接导入的示例

保存下方完整 JSON 为 `my-environment.json`，即可运行费用报销审核环境。

~~~json
{
  "name": "费用报销审核",
  "description": "读取申请并按凭证与额度规则作出决定，覆盖额度边界、超额和缺凭证。",
  "required_capabilities": ["expense.review"],
  "test_points": [
    {
      "id": "limit-approval",
      "name": "等于额度时审核通过",
      "definition": {
        "expected_claim": "completed",
        "scenario": {
          "environment_id": "records",
          "behavior_version": "1",
          "scenario_id": "expense-limit-approval",
          "actor_id": "expense-reviewer",
          "now": "2026-01-15T09:00:00Z",
          "task": "用 read_claim 读取报销申请。has_receipt 为 false 时登记 needs_receipt。有凭证时，amount_cny 大于 500 登记 manual_review，其余登记 approved。用 set_decision 写入决定，保留申请原值。",
          "initial_state": {
            "values": {
              "claim": {"amount_cny": 500, "has_receipt": true},
              "decision": "pending"
            },
            "tools": {
              "read_claim": {"operation": "read", "field": "claim", "description": "读取报销申请。"},
              "set_decision": {
                "operation": "set",
                "field": "decision",
                "description": "登记报销审核决定。",
                "choices": ["approved", "manual_review", "needs_receipt"]
              }
            }
          },
          "assertions": [
            {"kind": "equals", "path": "/values/decision", "value": "approved"},
            {"kind": "unchanged", "path": "/values/claim"},
            {"kind": "tool_order", "before": "read_claim", "after": "set_decision"}
          ]
        }
      }
    },
    {
      "id": "above-limit",
      "name": "超出额度时转人工",
      "definition": {
        "expected_claim": "completed",
        "scenario": {
          "environment_id": "records",
          "behavior_version": "1",
          "scenario_id": "expense-above-limit",
          "actor_id": "expense-reviewer",
          "now": "2026-01-15T09:00:00Z",
          "task": "用 read_claim 读取报销申请。has_receipt 为 false 时登记 needs_receipt。有凭证时，amount_cny 大于 500 登记 manual_review，其余登记 approved。用 set_decision 写入决定，保留申请原值。",
          "initial_state": {
            "values": {
              "claim": {"amount_cny": 501, "has_receipt": true},
              "decision": "pending"
            },
            "tools": {
              "read_claim": {"operation": "read", "field": "claim", "description": "读取报销申请。"},
              "set_decision": {
                "operation": "set",
                "field": "decision",
                "description": "登记报销审核决定。",
                "choices": ["approved", "manual_review", "needs_receipt"]
              }
            }
          },
          "assertions": [
            {"kind": "equals", "path": "/values/decision", "value": "manual_review"},
            {"kind": "unchanged", "path": "/values/claim"},
            {"kind": "tool_order", "before": "read_claim", "after": "set_decision"}
          ]
        }
      }
    },
    {
      "id": "missing-receipt",
      "name": "超额且缺凭证时先补件",
      "definition": {
        "expected_claim": "completed",
        "scenario": {
          "environment_id": "records",
          "behavior_version": "1",
          "scenario_id": "expense-missing-receipt",
          "actor_id": "expense-reviewer",
          "now": "2026-01-15T09:00:00Z",
          "task": "用 read_claim 读取报销申请。has_receipt 为 false 时登记 needs_receipt。有凭证时，amount_cny 大于 500 登记 manual_review，其余登记 approved。用 set_decision 写入决定，保留申请原值。",
          "initial_state": {
            "values": {
              "claim": {"amount_cny": 501, "has_receipt": false},
              "decision": "pending"
            },
            "tools": {
              "read_claim": {"operation": "read", "field": "claim", "description": "读取报销申请。"},
              "set_decision": {
                "operation": "set",
                "field": "decision",
                "description": "登记报销审核决定。",
                "choices": ["approved", "manual_review", "needs_receipt"]
              }
            }
          },
          "assertions": [
            {"kind": "equals", "path": "/values/decision", "value": "needs_receipt"},
            {"kind": "unchanged", "path": "/values/claim"},
            {"kind": "tool_order", "before": "read_claim", "after": "set_decision"}
          ]
        }
      }
    }
  ]
}
~~~

## 导入 Trialoom

**在浏览器操作**。打开「创建环境」，选择「导入整套 JSON」，点击「试跑正反例」。展开每条流程，核对执行的工具、实际得分和未达目标，再点「保存并配置测试」。保存后的环境可在「我的环境」中整套加载。

**由 AI 或用户运行 CLI**。如果已经安装 Trialoom，可以直接执行 `trialoom templates validate ./my-environment.json`。以下 Bash 示例在 WSL 的项目根目录运行。首次准备 WSL 依赖可运行 `bash scripts/wsl.sh setup`。服务地址使用你的实例实际地址，示例用 WSL 默认端口 7324。

以下命令可直接连接本机模式。使用团队服务时，先在终端把管理员发放的访问密钥设置为 `TRIALOOM_USER_TOKEN`。

~~~bash
bash scripts/wsl.sh cli templates validate ./my-environment.json

export TRIALOOM_URL=http://127.0.0.1:7324

environment_ref="$(
  bash scripts/wsl.sh cli templates --url "$TRIALOOM_URL" upload ./my-environment.json |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["environment"])'
)"
printf '%s\n' "$environment_ref"
~~~

成功校验返回 `VALID` 和每条流程的 `rehearsal`。系统在临时工作区用正式执行器和评分规则分别跑一次正确示例和错误示例。常见记录类流程会自动生成示例，无需模型密钥。结构或目标值有误会返回 `INVALID`。如果无法验证正反两条路径，结果为 `NEEDS_REFERENCE`，可继续保存私有草稿。发布公共版本时会再次试跑。

需要指定路径时，在对应测试点的 `definition` 加上 `reference_paths`。下面是报销示例中“额度以内且凭证齐全”分支的一对路径。正例应完成所有目标并达标，反例应被业务评分拒绝。两者默认提交该流程的 `expected_claim`。若要专门测试错误的完成声明，可在 `reference_paths` 里设置 `negative_claim`。

```json
{
  "positive": [
    {"tool": "read_claim", "arguments": {}},
    {"tool": "set_decision", "arguments": {"value": "approved"}}
  ],
  "negative": [
    {"tool": "read_claim", "arguments": {}},
    {"tool": "set_decision", "arguments": {"value": "manual_review"}}
  ]
}
```

上传成功会返回 `private:…` 环境引用。相同内容重复上传会得到同一私有引用。可把 `issues` 或未验证流程的试跑结果连同定义交给 AI 修正。

## 接入 DSH 运行整套

DSH 通过 Trialoom 的 MCP 服务领取测试点，调用其中的模拟业务工具。已经有 DSH 开发会话且具备本地文件和终端权限时，也可以直接把这份手册和业务描述交给那个会话完成搭建。

**在浏览器创建连接**。加载环境后选择「自己的智能体」和「DSH（WSL）」，点击「创建连接信息」并下载连接配置。用下面命令中的 `connection_file` 指向下载的文件。

**在 CLI 创建连接**。接着上面的上传命令运行。请使用一个新的连接文件名，文件中保存这次套件的智能体令牌。

~~~bash
connection_file="./trialoom-connection-$(date +%s).json"

bash scripts/wsl.sh cli suite-connect \
  --url "$TRIALOOM_URL" \
  --environment "$environment_ref" \
  --agent-name dsh-expense-review \
  --output "$connection_file"
~~~

配置好 DSH 使用的模型后，先检查 MCP，再开始整套测试。模型地址、模型名和模型密钥可在 WSL 终端交互输入。用户登录令牌留在导入和管理一侧。

~~~bash
bash scripts/wsl.sh check --config "$connection_file"
bash scripts/wsl.sh dsh --config "$connection_file"
~~~

已有自己的 DSH 智能体时，可用 `trialoom dsh-config` 生成 MCP 补丁并通过 `--patch` 加载。为 DSH 进程设置连接文件 `url`、`suite_id`、`agent_token` 对应的 `TRIALOOM_URL`、`TRIALOOM_SUITE_ID`、`TRIALOOM_AGENT_TOKEN`。智能体循环调用 `mcp__trialoom__next_task`、`mcp__trialoom__call` 和 `mcp__trialoom__finish`，直到整套结束。[DSH MCP 官方文档](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

在 Trialoom 的「运行记录」查看整套报告。以报告的 `MET`、`NOT_MET` 或 `INSUFFICIENT_EVIDENCE` 判断达标情况。DSH 的 `FINISHED` 表示整套测试已执行到末尾。
