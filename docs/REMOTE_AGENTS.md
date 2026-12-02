# 在自己的电脑上运行 agent，接入 Trialoom 测试

Trialoom 运行日历、注入场景故障、记录工具调用并验收。你的 agent 在自己的进程中运行，使用自己的模型、提示词和推理预算。调用工具时，把名称和参数发送到本次测试空间。

也可以用 `trialoom serve` 提供的浏览器控制台创建环境、选择模板、生成 agent 连接信息和查看目标评分。[可视化控制台](CONSOLE.md)

## 在本机试跑

以下命令从仓库根目录运行，使用 PowerShell 7。先用 `uv sync --locked` 安装项目。在管理端生成一个随机用户令牌，例如运行 `python -c "import secrets; print(secrets.token_urlsafe(32))"`，在下面两个终端输入同一令牌。

终端一启动服务。

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host '用户令牌' -MaskInput
uv run trialoom serve --port 8765 --root runs/remote
```

终端二创建空间，运行独立客户端，再读取报告。示例 agent 只依赖 Python 标准库。

```powershell
$url = 'http://127.0.0.1:8765'
$owner = @{Authorization = 'Bearer ' + (Read-Host '用户令牌' -MaskInput)}
$space = Invoke-RestMethod "$url/v1/spaces" -Method Post -Headers $owner -ContentType 'application/json' -Body '{"scenario":"response-lost","agent_name":"my-agent"}'
$env:TRIALOOM_AGENT_TOKEN = $space.agent_token
python examples/remote_agent.py --url $url --space $space.space_id
$report = Invoke-RestMethod "$url/v1/spaces/$($space.space_id)/result" -Headers $owner
$report.result
```

预期结果为 PASS。第一次创建会议的回执为 UNKNOWN，示例使用相同请求键重试，最终日历中只有一条会议。FINISHED 表示服务收到了声明，实际验收结论取自 result.status。

## 接入你的 agent

自建整套环境包含多条完整业务流程。网页可增删和排序流程、逐项设置数据与验收目标，统一发布、复用和评分。使用 [support-workflows.json](../examples/environments/support-workflows.json) 经 POST /v1/environments 保存，随后用 POST /v1/suites 和该环境引用创建整套测试，通过 run_remote_suite 一次接入全部流程。model-test 命令也支持整套引用。[整套创建与接入步骤](CONSOLE.md)

### 先选择与能力范围相符的测试环境

使用管理端令牌创建或复用环境模板。模板包括公开任务、初始业务数据、工具规则、验收条件和 required_capabilities。智能体由用户声明 capabilities，两边采用相同的能力标签。适用性检查按要求标签是否全部包含进行，实际任务表现由工具执行和状态验收决定。

以下命令可接在上述 PowerShell 管理端示例之后。工单示例用两个自定义工具读取工单、设置分流队列。

```powershell
$body = Get-Content examples/environments/ticket-triage.json -Raw -Encoding utf8
$template = Invoke-RestMethod "$url/v1/environments" -Method Post -Headers $owner -ContentType 'application/json' -Body $body
$profile = @{capabilities = @('support.triage')}
$matchesForAgent = Invoke-RestMethod "$url/v1/environments/match" -Method Post -Headers $owner -ContentType 'application/json' -Body ($profile | ConvertTo-Json)
$matchesForAgent.environments | Where-Object applicable | Format-Table environment,name,engine
$test = @{environment = $template.environment; capabilities = $profile.capabilities; agent_name = 'my-triage-agent'}
$space = Invoke-RestMethod "$url/v1/spaces" -Method Post -Headers $owner -ContentType 'application/json' -Body ($test | ConvertTo-Json)
```

把此次返回的 space_id、agent_token 和服务 URL 交给自己的 agent。run_remote_agent 和 HTTP 的 task 接口会提供所选环境的工具。主动选择模板时可以省略 capabilities，报告会记录 not_requested。提供能力声明时，缺少所需标签返回 HTTP 422 和 missing_capabilities。匹配成功的报告附带 selection，保留所选模板引用和双方的能力声明。

| 操作 | 用户令牌接口 |
| --- | --- |
| 浏览可运行的整套环境 | GET /v1/environment-suites |
| 浏览单点定义和自建模板 | GET /v1/environments |
| 查看或复制完整定义 | GET /v1/environments/{引用} |
| 保存新定义 | POST /v1/environments |
| 按 agent 声明检查适用性 | POST /v1/environments/match |

可以从现成模板导出定义，修改后再保存。每份私有定义按内容生成引用，重复提交返回同一引用，修改内容生成新引用。模板按用户保存，新建空间从所选模板初态开始。

### 公共模板库

公共范围是当前 Trialoom 服务内的已认证用户。发布的内容是完整模板定义，包括初态和验收条件。测试报告、模型密钥和运行目录继续由本次测试所属用户管理。

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host 'Trialoom 用户令牌' -MaskInput
# 设计自己的 JSON 后上传。--public 同时将该版本发布到公共库。
$uploaded = uv run trialoom templates upload examples/environments/support-workflows.json --public | ConvertFrom-Json
$ref = $uploaded.publication.environment
uv run trialoom templates list --visibility public
uv run trialoom templates show $ref
```

仅上传时省略 `--public`，以后可运行 `trialoom templates publish <私有引用>`。其他用户可使用公共引用创建整套测试，也可通过 `show` 导出 JSON，编辑并 `upload` 为自己的版本。旧单点模板可通过 `templates list --points` 或已知引用查找。发布者可用 `trialoom templates withdraw <公共引用>` 撤下版本。撤下后新会话无法再按该公共引用启动，已经加载的测试和已复制的私有模板仍然可用。HTTP 发布与撤下分别使用 POST /v1/environments/{private-ref}/publish 和 POST /v1/environments/{public-ref}/withdraw，请求正文均为 `{}`。

### 直接测试模型 API

客户端安装 agent 扩展后，可直接指定兼容 Chat Completions 的模型和模板。模型服务需要支持工具调用。Trialoom 用户令牌供客户端创建空间和读取报告，模型 API 密钥在本机用于访问所选模型服务。

```powershell
uv sync --locked --extra agent
$env:TRIALOOM_API_KEY = Read-Host '模型 API 密钥' -MaskInput
uv run --extra agent trialoom model-test --base-url https://your-provider.example/v1 --model YOUR_MODEL --environment $ref --environment response-lost --repeat 2
```

上述命令将两个模板各运行两次，每次都创建独立空间并从服务器读取本次任务和工具契约。可以替换为自己的服务地址、模型 ID 和任意可见的模板引用。--url 设置 Trialoom 服务地址，默认使用本机 8765 端口。--max-requests 设置每次测试的模型请求上限，默认 8。--capability 可重复提供，省略时直接测试所选模板。

命令输出每次的 space_id、执行结果、环境验收结果、得分和业务达标标记。汇总输出 business_assessment。用该 ID 通过 result 接口查看详细报告。退出码 0 表示达到设定标准，1 表示未达标，3 表示证据不足，2 表示执行或连接错误并停止余下的测试。[评分规则与报告](SCORING.md)

日历环境沿用已有的权限、版本和幂等规则。对于工单分流、表单填报、分类等任务，可以使用 records 引擎，在 initial_state.values 中给出数据，在 initial_state.tools 中为工具定义公开描述，并用 field 指定可操作的字段。read 接受空参数，set 接受一个字符串 value，可用 choices 限定合法选项。验收路径例如 /values/queue。远程空间执行、报告、checkpoint 和单条 CLI replay 支持该引擎。更复杂的领域操作仍需开发对应的环境实现。[工单环境完整定义](../examples/environments/ticket-triage.json)

在控制程序中创建空间，把服务 URL、space_id 和 agent_token 交给 agent 进程。对于已有 Python 回调，可安装本项目后在本机接入：

```python
import asyncio
import os
from trialoom.integrations.remote import run_remote_agent
from my_agent import agent  # 你的 async agent(task, tools)，返回 CompletionClaim

asyncio.run(run_remote_agent(
    agent,
    url=os.environ["TRIALOOM_URL"],
    space_id=os.environ["TRIALOOM_SPACE_ID"],
    token=os.environ["TRIALOOM_AGENT_TOKEN"],
))
```

tools.schemas() 提供工具名称及输入结构，await tools.invoke(name, arguments) 返回 code、data 和 message。已有 PydanticAI 回调可以把 tools 直接传给 make_calendar_tools(tools)。模型密钥和模型请求都在客户端。Python 回调抛出异常时客户端尝试通知服务收尾，服务保存已执行的步骤并判定执行错误。进程断开后，闲置空间在到期时收尾。

其他语言也可以直接使用以下 JSON HTTP 接口。POST 需要 Content-Type: application/json，每个请求携带 Authorization: Bearer 加上对应令牌。

| 接口 | 凭据 | 行为 |
| --- | --- | --- |
| GET /v1/scenarios | 用户 | 获取可选择的场景 ID |
| GET /v1/spaces | 用户 | 分页列出自己的活跃空间和已保存的历史结果摘要 |
| POST /v1/spaces | 用户 | 发送 scenario 和可选 agent_name，返回 HTTP 201、space_id、agent_token 和预算 |
| GET /v1/spaces/{id}/task | 空间 | 获取公开 task、固定时间 now 和所选环境的工具定义 |
| POST /v1/spaces/{id}/call | 空间 | 发送 `{"tool":"list_calendars","arguments":{}}`，将返回的公开回执传回 agent |
| POST /v1/spaces/{id}/finish | 空间 | 发送 status（completed、blocked 或 failed）和 explanation，服务完成验收 |
| POST /v1/spaces/{id}/abort | 空间 | 发送空对象，服务将已提交的步骤保存为执行错误记录 |
| POST /v1/spaces/{id}/cancel | 所属用户 | 发送空对象，关闭空间并保存证据，返回 CANCELLED |
| GET /v1/spaces/{id}/result | 所属用户 | 运行中返回 HTTP 202，结束后返回 result 和 report |

向模型注册工具时，对每个工具使用 `{"type":"function","function":{"name":...,"description":...,"parameters":...}}`。将模型生成的调用发到 call，把服务回执关联到原调用，再让模型继续。完成声明单独发送到 finish。写入发生网络超时时，可查询确认；创建同一会议重试时沿用原 request_key。

### 找回空间、查看进度和取消

在上面的管理终端可以执行以下命令。将 `$id` 设为要管理的空间 ID。

```powershell
$page = Invoke-RestMethod "$url/v1/spaces?limit=20" -Headers $owner
$page.spaces | Format-Table space_id,scenario,agent_name,status,execution_status,attempted_calls
$id = Read-Host '空间 ID'
Invoke-RestMethod "$url/v1/spaces/$id/result" -Headers $owner
# 需要停止这次测试时执行
Invoke-RestMethod "$url/v1/spaces/$id/cancel" -Method Post -Headers $owner -ContentType 'application/json' -Body '{}'
```

列表按空间 ID 升序排列，默认每页 50 项，limit 范围 1–100。next_cursor 有值时用 `?after=<next_cursor>&limit=20` 继续。分页期间新建的空间可从第一页刷新查看。活跃空间返回工具调用尝试数和预算；中断且缺少完成标记的历史目录显示 INTERRUPTED。

取消等待已经接受的调用收尾，再保存 checkpoint 和报告并释放名额。报告以 execution_status=CANCELLED 说明原因，总结果为 ERROR。重复取消同一已取消空间返回成功，对以其他方式结束的空间取消返回 409。服务端只结束这次测试，用户机器上的模型推理和进程仍由用户控制。

## 多用户和自定义场景

启动时用 `--users path/to/users.json` 指定由服务管理员保管的 JSON 对象，每个稳定用户名对应一个独立随机令牌。文件放在源码目录外，并限制为管理账号可读。例如字段结构为 `{"alice":"<alice-token>","bob":"<bob-token>"}`。每个令牌至少 24 个 ASCII 字符，推荐使用上面的随机生成命令。更新令牌时沿用相同用户名即可继续读取该用户的历史结果。

加上 `--admin alice` 可让指定的启动账号在控制台管理成员。网页登录使用账号名与访问密钥，HTTP 客户端依旧将访问密钥作为 Bearer 凭据。 [账户与用户管理](CONSOLE.md#团队账户与用户管理)

默认每个用户最多同时使用 2 个空间，整个服务最多 16 个。用 --per-user 和 --capacity 调整。每个空间默认 12 次工具调用、180 秒，从启动空间时计时。超额创建返回 429，可在已有空间收尾后重新创建。超额工具调用使该空间以 BUDGET_EXHAUSTED 收尾，超时记录为 TIMEOUT。模型请求数和客户端进程资源由用户控制。

整套环境在等待首次领取或下一个测试点时，默认保留名额 300 秒，可用 `serve --suite-idle-timeout SECONDS` 调整。执行中的测试点使用自己的工具与时间预算。等待超时后服务释放名额，报告保留已执行的证据并记录 `INTERRUPTED` 和 `IDLE_TIMEOUT`。查看历史或报告不会续期。若末点已正常执行完毕，仅缺少最后一次领取请求，整套会自动收尾。

默认提供全部 12 个标准场景。GET /v1/scenarios 可查看当前目录。管理员可额外挂载一份自定义场景，启动时静态校验。创建空间时按场景 ID 选择。自定义 task 会直接提供给 agent，请把公开日期、目标对象和任务要求写在这里。

```powershell
uv run trialoom serve --users path/to/users.json --scenario-file examples/custom-calendar-live/scenario.json --expected-claim completed
```

## 运行与部署边界

服务监听 127.0.0.1。其他电脑可使用 SSH 隧道（如 `ssh -N -L 8765:127.0.0.1:8765 user@server`）或受控的 HTTPS 反向代理接入。共享部署使用团队登录。为保留网页登录和 CLI 接入，反向代理应保留浏览器原始 `Host`（包括端口）以及 `Origin` 和 `Authorization`。此版本适用于受信网络的小规模测试。CPU、磁盘和网络仍由同一主机共享。

每个数据根目录运行一个服务进程。证据位于 root/用户标识摘要/space_id，包含数据库、result.json、report.json、steps.jsonl、diagnosis.md 和 checkpoint.json。管理员可用现有 replay 命令重放已保存的动作。目录访问权限由部署者设置，agent 通过 HTTP 获取公开回执。

完成或超时后空间令牌失效。重启后可按用户名读取已保存的结果，进行中的会话需创建新空间。强制中断留下的目录若缺少最终结果，查询返回 INTERRUPTED。接口未设置持久化任务队列或自动清理历史证据，管理员可按需要归档运行目录。
