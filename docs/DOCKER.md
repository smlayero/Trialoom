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

本项目的 Compose 默认使用 [Trialoom 环境社区](https://trialoom.cv/community?lang=zh)。在版本详情选择「在本机打开 → Docker · 7325」，或在工作台粘贴版本链接。使用其他端口时，请选第二种方式。也可以直接从容器命令行导入一个固定版本。

```bash
docker compose exec trialoom trialoom templates import-community meetings --revision 1
docker compose exec trialoom trialoom templates list --visibility private
```

工作台只在用户打开、导入社区版本时读取公开文件，预览不会保存或启动模型。保存或开始测试时会核对版本。相同内容会复用私有副本，保留最近一次导入来源。浏览、下载和保存自己设计的本地环境不需要官网账户。

自建社区时，将 `TRIALOOM_COMMUNITY_URL` 设置为工作台容器与浏览器都能访问的 HTTPS 源站地址，不含路径、查询参数或凭据。显式设置为空可关闭在线读取，保留 JSON 导入。更改设置后执行 `docker compose up -d --wait`。详见[环境社区指南](COMMUNITY.md#中文指南)。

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
