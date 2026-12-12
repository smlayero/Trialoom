# 使用 Docker 运行 Trialoom

在项目根目录运行以下命令。Windows 使用 Docker Desktop 的 Linux 容器模式，Linux 使用 Docker Engine 和 Compose 插件。首次构建需要联网获取 Python 镜像和锁定的依赖。

PowerShell 7：

```powershell
$env:TRIALOOM_USER_TOKEN = Read-Host '设置登录令牌（至少 24 个无空格 ASCII 字符）' -MaskInput
docker compose up --build -d --wait
```

Bash（Linux 或 WSL）：

```bash
read -rsp '设置登录令牌（至少 24 个无空格 ASCII 字符）: ' TRIALOOM_USER_TOKEN
echo
export TRIALOOM_USER_TOKEN
docker compose up --build -d --wait
```

在右上角选择「登录」，使用账号名 `local` 和启动时设置的访问密钥。默认端口只发布到宿主机回环地址。如果端口已被占用，在启动前设置 `TRIALOOM_PORT`，然后用新端口打开网页。 [打开 Docker 控制台](http://127.0.0.1:7325/)

在启动前设置 `TRIALOOM_ADMIN_USER=local`，即可用这个账号开启网页「用户管理」并添加团队成员。成员变更与环境、报告保存在同一命名卷中。

也可在运行中的服务容器里查询账户。开启管理员后，可以用同一入口执行其他成员管理命令。 [账户 CLI 命令](CONSOLE.md#从-cli-管理账户)

```text
docker compose exec trialoom trialoom account whoami
docker compose exec trialoom trialoom account list
```

镜像内含控制台、HTTP 测试服务和模型 API 适配器。可在工作台填写外部模型的 HTTPS 基础地址、模型名和密钥。模型请求从服务容器发出，模型地址中的 `127.0.0.1` 指向容器自身。自己的智能体在原运行环境中执行，从工作台下载连接文件后，按 [DSH / MCP 接入说明](DSH_INTEGRATION.md) 连接服务。

## 数据和日常操作

如需从独立社区一键打开某个版本，在工作台服务的环境变量中将
`TRIALOOM_COMMUNITY_URL` 设为社区官网的 HTTPS 源站地址（本机联调也可使用回环 HTTP 地址）。
社区端的 `WORKBENCH_URL` 指向此工作台。工作台从配置的社区读取公开版本，
按当前账户登录后加载配置，用户启动测试时才保存私有副本。重复使用相同内容会复用该副本。

Compose 将命名卷 `trialoom-data` 挂载到容器的 `/data`，保存环境、空间、运行证据和报告。Docker 首次启动会建立独立数据集。使用同一个 Compose 项目名称和目录重新启动即可复用数据。

**升级时先停旧服务，备份数据卷，再启动新版本。** 首次启动会为旧套件补建测试点索引，并把上次退出时尚未完成的套件标为已中断。一个数据卷只供一个运行服务使用。若提示目录已被占用，请检查仍在使用该卷的容器或进程，保留 `/data/.trialoom.lock`。服务退出后系统会释放锁，文件可以留在原处。

从已核对的提交构建镜像时，可在启动前设置 `TRIALOOM_BUILD_REVISION` 为对应的完整 Git 提交哈希，方便在报告中追查构建。留空时安装包只记录软件版本。

```bash
docker compose ps
docker compose logs --tail 50 trialoom
docker compose down
docker compose up --build -d --wait
```

在设好登录令牌的终端执行这些命令。更新代码前先等待正在运行的测试结束。普通 `down` 会保留卷，`down -v` 会删除卷和其中的报告。
