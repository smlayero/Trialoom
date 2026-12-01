# 在 WSL 中运行

使用现有 Ubuntu-22.04，同时在 WSL 中运行 Trialoom 服务、模型 API 适配器及 DSH。
代码仍在 Windows 项目目录，Linux 依赖安装到 WSL 的 `~/.cache/trialoom/<项目路径摘要>/venv`，
缓存使用 WSL 的 `~/.cache/uv`（设置 XDG_CACHE_HOME 时跟随该目录），不使用 Windows `.venv`。
原生 Linux 文件系统用于依赖读写，测试报告仍保留在项目目录；doctor 显示实际解释器路径。
需要 WSL 内已有 uv；脚本不修改系统 Python。DSH 固定为已验证的 0.2.2rc2。

## 从 PowerShell 启动

在项目根目录执行：

```powershell
./scripts/wsl.ps1 setup
./scripts/wsl.ps1 doctor
./scripts/wsl.ps1 serve
```

首次安装需要联网。默认启动是单人本机模式，打开控制台即可进入本机账户。服务保持在当前终端运行，Ctrl+C 停止。 [打开本地控制台](http://127.0.0.1:7324/)
需要其他发行版可添加 `-Distribution <名称>`。要传递以 `--` 开头的参数，可使用
`-Arguments @('--port', '7325')`。

默认本机模式下，在另一个终端查询当前账号或列出环境，无需设置访问密钥：

```powershell
./scripts/wsl.ps1 cli -Arguments @('account', '--url', 'http://127.0.0.1:7324', 'whoami')
./scripts/wsl.ps1 cli -Arguments @('templates', '--url', 'http://127.0.0.1:7324', 'list')
```

需要团队登录时，用 `-Arguments @('--users', 'path/to/users.json', '--admin', 'alice')` 指定启动账号和管理员。团队 CLI 命令在 WSL 终端使用时，需在那个终端设置 `TRIALOOM_USER_TOKEN`。 [账户 CLI 命令](CONSOLE.md#从-cli-管理账户)

WSL 服务默认保存到 `runs/wsl/remote`，Windows 服务原有 `runs/remote` 保留。
不要让两个服务同时写入同一个数据目录。已有模板可从原服务导出后上传到 WSL 服务；
已有测试报告不会自动合并。登录令牌和模型 API 密钥不写入启动脚本。

## 接入 DSH

在 WSL 控制台选择整套环境 →「自己的智能体」→「创建连接信息」。
选择 DSH 接入方式，点击「下载连接配置」。将文件放到项目目录，
再开一个 PowerShell 终端运行（替换为实际文件名）：

```powershell
./scripts/wsl.ps1 check -ConnectionFile './trialoom-connection-xxxxxxxx.json'
./scripts/wsl.ps1 dsh -ConnectionFile './trialoom-connection-xxxxxxxx.json'
```

check 检查服务、套件令牌和本机 MCP 工具发现，不领取任务、不调用模型。
检查通过后，dsh 仅提示输入模型 base URL、模型名和 API 密钥，并再次检查连接。
文件路径可包含空格；PowerShell 入口会转换成 WSL 路径。
连接文件含本次套件的临时令牌，不含用户登录令牌和模型密钥，请勿提交到代码库。
不使用文件时，仍可运行 `./scripts/wsl.ps1 dsh`，按提示输入套件 ID 和智能体令牌。
服务地址默认 http://127.0.0.1:7324，DSH 证据目录为 `runs/wsl/dsh`。
这条命令会使用真实模型 API，返回后在网页查看整套测试的分数和未达成目标。
退出码 0 表示收到整套执行完成回执，业务是否达标仍以报告为准。

也可以在 WSL 终端设置相应环境变量以省略提示；Windows PowerShell 的环境变量不会自动保证传入 WSL。
`TRIALOOM_USER_TOKEN` 用于服务登录；`TRIALOOM_AGENT_TOKEN` 只授权本次套件，两者用途不同。
终止 DSH 后，仍可在网页取消未完成套件。

## WSL 原生命令与检查

```bash
# 在项目根目录运行
bash scripts/wsl.sh setup
bash scripts/wsl.sh doctor
bash scripts/wsl.sh serve
# 另一个终端
bash scripts/wsl.sh check --config ./trialoom-connection-xxxxxxxx.json
bash scripts/wsl.sh dsh --config ./trialoom-connection-xxxxxxxx.json
bash scripts/wsl.sh test
bash scripts/wsl.sh cli --help
```

setup 使用 uv.lock 安装 agent 和 dsh 可选依赖，后续 serve/dsh/test 不隐式联网安装或变更依赖。
每个 DSH 运行都有独立 home、工作目录和 Session。当前业务隔离由 Trialoom 的令牌、流程状态
及预算实现，WSL 本身不会自动把不同用户变成独立安全沙箱。

如果 WSL 提示 localhost 代理无法镜像，先运行 doctor 检查依赖。
网络失败时检查 WSL 的实际网络和代理地址；不要把 Windows 的 127.0.0.1 代理直接当作 WSL 代理。
这与 Windows 浏览器访问 WSL 控制台的 localhost 转发是不同的路径。

更多协议与模型兼容说明见 [DSH / MCP 接入](DSH_INTEGRATION.md)。
