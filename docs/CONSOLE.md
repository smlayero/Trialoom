# 可视化测试控制台

控制台与 HTTP 测试服务一起运行，无需单独安装 Node 或启动前端服务。当前版本用于本地或受控服务内的测试；模型和 agent 的业务结论取决于模板中的目标与门槛。

## 启动

在项目根目录使用 PowerShell 7：

```powershell
uv sync --locked --extra agent
uv run --extra agent trialoom serve --local --port 8765 --root runs/remote
```

打开页面会自动进入「本机账户」的环境市场。右上角「账户」可查看当前身份或退出。CLI 直接连接通过 `--local` 启动的本机服务时，也会进入同一工作空间。`serve --port 0` 会打印实际地址，可以通过 `--url` 将 CLI 指向对应端口。 [本地控制台](http://127.0.0.1:8765/)

只接入自己的 agent 时不需要 `--extra agent`。浏览器模型 API 测试需要在运行 **服务端** 的 Python 环境安装此扩展。

## 团队账户与用户管理

每个服务独占自己的 `--root` 数据目录，团队成员可共用同一个服务。升级时先停旧进程并备份目录。若需要同时启动两个独立服务，请分别指定数据目录和端口。

团队部署使用 `--users` 配置首批账号。指定其中一个账号为管理员后，管理员登录即可在「用户管理」中添加成员、停用或恢复账号、重置成员的访问密钥。

```powershell
uv run --extra agent trialoom serve --users path/to/users.json --admin alice --port 8765 --root runs/remote
```

成员使用账号名和访问密钥登录，可从右上角切换账号或退出。普通成员只访问自己的私有环境、测试记录及公共模板。管理员在创建和重置时可复制新密钥，CLI 可用同一把密钥作为 `TRIALOOM_USER_TOKEN`。停用和重置会使该成员的现有登录会话失效。停用还会暂停该账号的智能体凭据访问，原有环境和报告可在恢复后继续访问。

启动管理员由 `--users` 文件管理。网页和 CLI 的成员变更都保存在数据目录里的 `accounts.sqlite3`，与环境和报告一起持久化。 [多用户配置](REMOTE_AGENTS.md#多用户和自定义场景)

### 从 CLI 管理账户

团队成员先在当前终端设置自己的 `TRIALOOM_USER_TOKEN`。`whoami` 会返回当前账号与角色。其余命令由管理员调用，`create` 和 `reset-key` 会在命令输出中提供新访问密钥。

```text
trialoom account whoami
trialoom account list
trialoom account create qa-user
trialoom account disable qa-user
trialoom account enable qa-user
trialoom account reset-key qa-user
```

CLI 默认连接 `http://127.0.0.1:8765`。自定义端口或服务地址时，把 `--url` 放在 `account` 后面，例如 `trialoom account --url http://127.0.0.1:7324 whoami`。本机模式下 `whoami`、`templates`、`suite-connect`、`model-test` 和 `assess` 可使用自动建立的本机会话。`model-test` 仍使用自己的模型 API 密钥。

## 第一次业务验收

工作台显示整套环境要求的能力标签。选择「按我填写的能力标签检查」后，
缺少必需能力时会阻止启动；未声明能力可以继续，但显示「适配尚未确认」。
标签匹配仅表示声明匹配，不等于模型已经通过业务验收。

模型 API 模式提供「检测模型连接」。检测发起一次真实模型请求，要求返回带随机校验值的
无业务副作用工具调用，不创建测试空间；该请求仍可能产生提供方费用。
首次开始或修改模型地址、ID、密钥后会先检测。页面区分凭据错误、限流、网络故障、
无效响应和未确认工具调用，检查未通过时不启动整套测试。

市场以整套业务环境为单位，每套显示一张卡片。点击「详情」可展开各测试点，点击「加载整套」一次加载全部测试点。工作台的重复次数表示整套环境的轮数。

模型和自己的智能体分别设置轮数，每套可选 1–10 轮。工作台按所有流程中最高的样本门槛显示还差多少轮。超过 10 轮时可以分套运行，再按同一流程[汇总样本](SCORING.md#多次运行的达标结论)。

| 内置环境 | CLI 引用 | 测试点 | 覆盖范围 |
| --- | --- | ---: | --- |
| 会议环境测试 | `meetings` | 12 | 创建、改期、取消、权限、并发、幂等与故障恢复 |
| 客服工单全流程测试 | `support` | 3 | 账单、技术和信息不足工单的分流、处理与状态流转 |
| 采购申请审批 | `procurement-approval` | 4 | 额度临界值、财务复核、缺报价和限制品类 |
| 售后退货处理 | `after-sales-returns` | 4 | 期限临界值、超期关闭、质量复核和补交凭证 |
| 入职权限开通 | `onboarding-access` | 5 | 基础权限、额外权限、主管审批、安全复核与培训条件 |
| 员工费用报销核销 | `expense-audit` | 4 | 金额汇总、复核线、重复报销和缺凭证 |
| 应收账款到账对账 | `receipt-reconciliation` | 4 | 拆分来款、冲正、溢付、重复流水及无匹配 |
| 客户名录清洗与归档 | `contact-cleanup` | 4 | 邮箱规范化、跨日去重、同日冲突及无有效记录 |
| 销售周报汇总与分析 | `weekly-sales` | 4 | 跨月统计、退款、渠道并列及空周 |
| 库存核算与补货 | `inventory-replenishment` | 4 | 在途库存、预留、整箱补货及盘点异常 |
| 日常待办盘点与催办 | `deadline-triage` | 4 | 逾期、今日到期、排序及跨月盘点 |

自建环境按同一业务的多条完整流程归组，覆盖正常路径、异常分支和适用的业务边界。只有一条流程时，保存后可在「我的环境」的「单点用例」里试跑或补充流程，补齐后再作为整套环境发布。

环境编辑器提供「下载 AI 搭建手册」。把手册和业务需求一起交给 AI，可生成能导入的整套环境 JSON。手册内含完整示例，以及从离线校验、上传到接入 DSH 的命令。 [AI 环境搭建手册](../src/trialoom/web/dist/environment-handbook.md)

模型模式下，服务端依次执行全部测试点；各点拥有独立初态、工具预算和超时。运行记录按一套环境展示，整套报告列出每个测试点的完成情况、分数及目标证据。整套分数按测试点等权平均，未执行的点计 0 分；全部测试点覆盖且各点达到设定规则后才判定整套达标。业务失败后继续执行其他测试点，执行异常会停止后续测试并保留未执行项。取消整套测试会停止当前点，保留已有证据。

整套报告同时显示目标完成汇总、每条流程的未完成项及关键目标，以及业务结论的判断依据。
未达标流程默认展开；已完成目标可以展开查看。重复测试门槛展示还缺多少样本，
执行异常、完成声明错误与目标失败分别说明。没有评分证据的流程不会混入已确认失败的目标数量。

外部 agent 在工作台获得一个套件连接，使用 `run_remote_suite` 一次接入即可依次领取全部测试点。

```python
import asyncio
import os
from trialoom.integrations.remote import run_remote_suite
from my_agent import agent

asyncio.run(run_remote_suite(
    agent,
    url=os.environ["TRIALOOM_URL"],
    suite_id=os.environ["TRIALOOM_SUITE_ID"],
    token=os.environ["TRIALOOM_AGENT_TOKEN"],
))
```

每条流程调用一次 `agent(task, tools)`，该回调可执行多个工具操作，共享这条流程的业务状态。所有流程的结果归属同一套环境。自建环境同样采用这个结构。

1. 点击“创建环境”，选择“创建空白环境”、“使用客服示例”或复用已有环境。客服示例包含账单、技术、信息不足三条业务流程；已有环境也可直接加载测试。
2. 填写环境名称，在“设置环境字段与操作”中添加业务字段，选择智能体能否更新。新增字段应用到整套样例，各样例的数据独立编辑。
3. 为每个业务样例填写任务、开始时的业务情况和期望结果，勾选必须完成的目标。添加样例会继承当前样例的字段、工具和验收设置，并清空任务供重新填写；复制样例保留任务。切换样例时保留已编辑内容。
4. 点击“预览评分”，查看全部目标完成或漏掉某项目标时的分数与达标判断。预览假设执行正常、完成声明正确，使用实际验收的计分规则；整套报告还会检查样本数和达标比例。点击“保存整套并配置测试”时会校验全部流程，错误会指出相应流程或字段。
5. 在工作台选择“模型 API”，输入基础地址、模型 ID 和密钥。地址填写到 `/v1` 等基础路径，不含 `/chat/completions`。模型必须支持工具调用。
6. 输入稳定的运行标识和整套重复次数，开始测试。当前示例要求三条流程均完成所有目标，默认运行一整套。
7. 在整套报告中查看各流程结果，点击“查看目标证据”检查期望、实际值和变化步骤。只完成分流、跳过处理结论和最终状态的执行不能达标。

简化表单支持记录类流程的文本数据、期望文本与必须完成项。权重、分数门槛、重复次数、工具配置和流程排序可进入“高级设置”调整。日历初态、结构化期望值、多断言合并目标等复杂配置可使用流程 JSON，也可编辑整套 JSON。旧单点模板导入或复制后会包入一个环境，可继续添加其他流程。编辑器支持整套导入导出，文件和 API 请求上限为 64 KiB，每套最多 40 条流程；流程 ID 与场景标识不得重复。

整套定义包含 name、description、required_capabilities 和 test_points。每条 test_points 包含 id、name、definition，definition 为原有的任务、初态、工具、预期声明和评分规则。[完整多流程示例](../examples/environments/support-workflows.json)

在记录类样例的「怎样算完成」下，点击「添加工具调用顺序」，选择前置和后置工具。例如先成功调用「读取工单」，再调用「分流工单」。新条件默认勾选「必须完成」，可在高级设置里调整权重。报告会显示首次后置调用、前置成功和后置成功的步骤号。

顺序条件根据智能体的调用记录验收。前置工具必须在首次后置尝试前返回成功，后置工具至少要执行成功一次。提前调用或跳过前置步骤会使条件失败，即使之后补做也一样。顺序条件在评分时判断，操作前置条件需要在环境引擎中配置。

流程 JSON 也支持顺序条件，例如 `{"kind":"tool_order","before":"read_ticket","after":"assign_queue"}`。将它加入 `scenario.assertions`；若已配置 `scoring`，为该断言索引配置对应目标。日历流程可用流程 JSON 引用日历内置工具。

编辑器的「试跑正反例」会实际执行工具并展示每条流程的得分和未达目标。公共发布会检查正确示例达标、错误示例未达标。复杂流程可以在整套 JSON 中提供参考动作。具体格式见 [AI 搭建手册](../src/trialoom/web/dist/environment-handbook.md#导入-trialoom)。

## 和网站社区一起使用

从[环境社区](https://trialoom.cv/community?lang=zh)复制某个版本的链接。打开「环境市场 → 从社区链接打开」，粘贴链接后可以先试跑正反例、另存为私有副本或复制并编辑。点击「保存到我的环境」或开始测试时，工作台核对版本并保存一份私有副本。已保存的副本可以在本机继续使用。

从命令行将指定版本导入当前工作台时，使用 `uv run trialoom templates import-community meetings --revision 1`。整套导入不会启动模型测试。`templates list --visibility private` 返回最近一次导入的 `community` 来源。详情见[环境社区指南](COMMUNITY.md#中文指南)。

通过 `serve --local` 启动的个人工作台和本项目 Docker Compose 默认读取 `https://trialoom.cv` 的公开版本。自建团队服务需设置 `TRIALOOM_COMMUNITY_URL`。显式设为空字符串可关闭在线读取。浏览器提交的链接必须来自所配置的社区。工作台仅向该社区请求指定的公开定义，不携带工作台令牌、模型密钥和运行报告。

## 自己的智能体与公共模板

选择 DSH、其他 MCP 或 Python 接入方式，创建连接后可下载本次套件的 JSON 配置。
DSH 入口给出 WSL 的 check/dsh 命令；其他 MCP 显示 stdio 配置，Python 显示配置读取与回调示例。
网页会自动检查服务、套件令牌及可用工具；本机 MCP 是否正常需运行提供的 check 命令。
检查不会提前领取流程。连接文件只含本次套件的临时凭据，刷新页面后无法重新取得该令牌。

在工作台切换“自己的智能体”，创建整套连接后获得 `TRIALOOM_URL`、`TRIALOOM_SUITE_ID` 和本次 `TRIALOOM_AGENT_TOKEN`。把这三项交给自己的进程，通过 `run_remote_suite` 依次完成全部流程；代码继续在用户自己的进程运行。旧单空间接口仍可使用 run_remote_agent。[完整接入方法](REMOTE_AGENTS.md)

DSH 或其他支持 MCP 的智能体可展开连接卡片中的「通过 DSH / MCP 接入」，
使用 `trialoom dsh-config` 生成补丁或直接启动 `trialoom mcp`。
[安装、运行示例与恢复语义](DSH_INTEGRATION.md)

运行记录显示当前状态、工具调用数和评分，可以取消活跃空间。超时、取消、执行异常和错误完成声明都会进入验收证据，不能作为正常达标运行。

整套环境与独立测试分开翻页。点击「加载更多环境测试」可查看更早的套件。尚未翻到的套件所含测试点也会从独立记录中排除。查看整套进度只读取该套摘要，打开报告时再加载证据。勾选多套已完成的测试后点击「汇总所选」，可查看跨批次的达标比例、最低样本和结论，下载汇总 JSON 或回看每套报告。

在“我的环境”中点击详情，可将整套环境发布到当前服务的公共库。其他已认证用户一次加载或复制整套流程；发布者可以撤下整个版本。运行开始时冻结全部流程定义，发布版本撤下后，已加载的整套测试仍可完成。公共范围包括所有流程的初始数据、工具定义和验收条件。

命令行也支持整套复用，模型密钥由客户端持有：

```powershell
uv run trialoom templates upload examples/environments/support-workflows.json --public
# 将上一步的公共或私有引用填入 REF。
uv run --extra agent trialoom model-test --base-url https://api.example.com/v1 --model MODEL --environment REF --repeat 2
```

`model-test` 每轮执行整套流程，保存 `suite_id` 和各流程的 `space_ids`，并用全部轮次计算业务评分。内置环境可直接使用上表的引用，例如 `--environment procurement-approval`。`trialoom templates list` 列出整套环境，`trialoom templates list --points` 列出独立用例。

## 凭据和运行边界

- 浏览器使用服务端会话，刷新会恢复有效会话。服务重启后，团队成员需要重新登录。本机模式会重新建立会话。
- **浏览器模型 API 模式会把模型密钥发送到当前 Trialoom 服务，由该服务请求所填的模型地址。** 服务端只在本次模型任务内持有密钥，不写入模板、运行报告或数据库。CLI `model-test` 和自己的 agent 仍在客户端持有模型密钥。
- 默认只监听 `127.0.0.1`。普通 HTTP 模型地址只允许回环地址，外部模型使用 HTTPS。
- 每次模型运行遵守空间工具预算、服务超时和模型请求上限。取消后停止当前模型任务；已发给模型服务的请求可能已产生消耗。
- 网页整套测试可选择 1–10 轮，由服务端调度，关闭页面后仍继续执行；可重新连接查看进度或取消。服务重启后的未完成整套记录标记为已中断，保留各流程证据，不能按完整覆盖判定达标。
- 当前服务的公共库与官网社区分开。「发布整套到公共库」只影响当前服务。向官网投稿需要在网站上单独确认。工作台支持合成日历和记录读写规则，复杂业务工具需增加对应引擎。

## 相关接口

控制台复用已有环境、空间和评分 API，新增：

| 接口 | 凭据 | 行为 |
| --- | --- | --- |
| GET / 或 /console/ | 无 | 加载控制台页面 |
| GET /v1/session | 浏览器会话 | 查看当前账户和本机登录入口 |
| GET /v1/accounts/me | 用户访问密钥或会话 | 查看自身账号和角色 |
| GET 或 POST /v1/accounts | 管理员 | 查看成员或创建、停用、恢复、重置账号 |
| POST /v1/environments/validate | 用户 | 校验定义，错误返回 issues 中的路径和原因，不保存模板 |
| POST /v1/environments/rehearse | 用户 | 试跑各流程的正反例，返回实际工具操作、得分、完成声明和未达目标 |
| POST /v1/environments/preview | 用户 | 接收单个流程 definition，返回全部目标达成及逐项未达成时的分数和阻断原因；使用实际计分规则，不创建测试空间 |
| POST /v1/spaces/{id}/model | 空间所属用户 | 为新的活跃空间启动一次模型任务，返回 HTTP 202 |
| GET /v1/community/{slug}/v/{revision} | 用户 | 只读预览公开整套环境，校验格式及大小 |
| POST /v1/community/{slug}/v/{revision}/import | 用户 | 请求正文为 `{}` 或原始预览定义。核对版本后保存私有副本，预览不一致时返回 409 |
| GET /v1/environment-suites | 用户 | 列出内置、私有和公共整套环境。自己的单点用例单独返回在 `single_points` |
| GET /v1/environment-suites/{ref} | 用户 | 读取一套可见环境的全部测试点和完整定义 |
| POST /v1/environments | 用户 | 保存自建整套环境，也兼容旧单点定义；发布与撤下接口作用于整个版本 |
| POST /v1/suites | 用户 | 创建测试，`environment` 接受内置、私有和公共环境引用，可选 `repeat` 和 `capabilities` |
| GET /v1/suites 或 /v1/suites/{id}/result | 所属用户 | 读取整套记录、覆盖情况和业务验收 |
| GET /v1/suites/history?limit=50 | 所属用户 | 按写入顺序倒序返回摘要。将非空 `next_cursor` 作为下页的 `after`，每页 1–100 套。不传查询参数时保留旧版全量响应和排序 |
| GET /v1/suites/{id}/summary | 所属用户 | 读取单套的状态、进度和业务结论。终态摘要持久保存，旧记录首次访问时补建摘要 |
| GET /v1/spaces?standalone=1&limit=100 | 所属用户 | 分页读取独立空间。省略 `standalone` 时仍包含套件内的空间 |
| POST /v1/assessments | 所属用户 | 按 `suite_ids` 或 `space_ids` 汇总，前者可指定 `workflow`。展开后最多 1,000 个空间 |
| POST /v1/suites/{id}/model 或 /cancel | 所属用户 | 启动整套模型执行，或取消整套测试 |
| POST /v1/suites/{id}/next | 本次套件令牌 | 领取下一个独立测试点，空正文 {}；重复领取返回同一活跃测试点 |

模型请求正文包含 `base_url`、`model`、`api_key` 和可选的 `max_requests`（1–32，默认 8）。空间已调用工具、已关闭或已启动模型时拒绝再次启动。模型运行期间，空间令牌不能另外提交工具调用、完成声明或中断声明；用户仍可取消运行。

本轮通过本地模拟 Chat Completions 服务验证工具调用、评分、取消、预算和提供方错误，不代表任何真实模型的能力评估。[评分说明](SCORING.md)
