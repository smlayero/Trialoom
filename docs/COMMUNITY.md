# Using the Trialoom community

[Browse environments](https://trialoom.cv/community) · [Share a workflow](https://trialoom.cv/submit) · [中文指南](#中文指南)

A community entry represents one business workflow suite. The [meeting environment](https://trialoom.cv/community/meetings/v/1) includes twelve test points covering scheduling, permissions, conflicts and recovery. One version link loads them together.

## Choose a version

1. Search by workflow, capability such as `calendar.create`, test point or author. Filter by business area or choose **Official** or **By members**.
2. Check the original instructions, expected outcome, required tools, scoring threshold and mandatory goals. The website translates official display labels. The model receives the instructions in the original package.
3. Sign in with GitHub or Google to save a version. **Saved** keeps one pin per environment. A new release does not silently change it. A withdrawn or hidden version is unavailable to visitors. Keep your own private copy when you need reproducible work.

## Open the workbench

Start a workbench with `uv run --extra agent trialoom serve --local` in the repository, or follow the [Docker instructions](DOCKER.md). On the version page choose **Open locally**, then the running service. The default ports are `8765` for a direct installation and `7325` for Compose.

The workbench interface is in Chinese. These controls cover the main path.

| Workbench control | What it does |
| --- | --- |
| 环境市场 → 从社区链接打开 | Paste the full version URL. This also works with a custom workbench port. |
| 试跑正反例 | Exercise the supplied or generated reference paths without a model. Some workflows need additional examples. |
| 保存到我的环境 | Store a private copy. The original remains unchanged. |
| 复制并编辑整套环境 | Adapt the environment in the editor. Review the data and tools before use. |
| 模型 API / 自己的智能体 | Choose what to test, then explicitly start a run or create an agent connection. |
| 创建环境 → 导入整套 JSON | Load a downloaded file when direct import is unavailable. |

An existing private copy works without the community. The CLI can also import directly into a running workbench.

```bash
uv run trialoom templates import-community meetings --revision 1
uv run trialoom templates list --visibility private
```

On a team workbench, provide `TRIALOOM_USER_TOKEN` to the client through your normal secret manager and place `--url` before `import-community`. For Compose, use `docker compose exec trialoom trialoom templates import-community meetings --revision 1`. The CLI returns a private environment reference and its community source. Identical content reuses a private copy and shows its most recent import source. Prior reports do not change.

## Publish and maintain a suite

1. Build two to forty test points for one business workflow. Include both a typical request and a failure or exception. Use simulated records. Remove identifiers, secrets and internal addresses, including in tool arguments and reference examples.
2. In the editor choose **分享到社区**. Inspect the rehearsal, review the complete JSON and download the file. You can also run `uv run trialoom templates validate environment.json` offline.
3. On the website sign in and choose **Share an environment**. Check the preview, identifier and business area. Publication requires an explicit submission. Model credentials, run logs and reports are separate from the environment definition.
4. Return to **My releases** to publish a new version, withdraw one version or restore it. The link and discussion belong to a specific version. A withdrawal does not erase copies others have already downloaded.
5. Visit [My discussions](https://trialoom.cv/discussions) to find feedback on your releases, replies to your comments and your own posts. Open a title to jump to that comment. You can delete your own new comments. Earlier comments without an account ID retain their original attribution.

The website labels a structural check separately from a rehearsal. Neither guarantees a model will meet your business criteria. Test the version against your own acceptance standards. Use the report control on an inappropriate community version or comment to request review.

## Connection settings

The workbench downloads public packages over HTTPS using its system proxy settings, including `HTTPS_PROXY` and `NO_PROXY` when configured. Local loopback addresses connect directly. If your workbench has no internet access, download the JSON in a browser and import it through the editor.

A personal `serve --local` service and the repository's Compose setup default to `https://trialoom.cv`. Other deployments opt in by setting `TRIALOOM_COMMUNITY_URL` on the workbench service. Use a single HTTPS origin without credentials, path, query or fragment. Loopback HTTP is supported for local development. An explicitly empty value disables online imports.

The workbench reads only the pinned public download from the configured origin. It does not forward your workspace session or model credentials. The website account and workbench account are independent. A local public template is shared within that service only.

## 中文指南

[进入社区](https://trialoom.cv/community?lang=zh) · [投稿](https://trialoom.cv/submit?lang=zh) · [工作台指南](CONSOLE.md)

1. **找环境。** 按业务领域、测试点、能力标签或作者搜索。展开详情，检查工具调用、验收目标、分数和最低样本数。会议的 12 个测试点属于同一套环境。切换网页语言只改变展示内容，原始测试指令保持不变。
2. **固定版本。** 浏览和下载无需登录。用 GitHub 或 Google 登录后可以收藏和讨论。每套环境只收藏一个版本，更新后由你选择是否切换。若原版撤回或经审核隐藏，访问和下载将暂停。
3. **试跑和保存。** 在仓库目录运行 `uv run --extra agent trialoom serve --local`，或用 [Docker](DOCKER.md) 启动。官网详情页选择「在本机打开」，也可以把版本链接粘贴到工作台的「环境市场 → 从社区链接打开」。先试跑正反例，确认符合业务需求，再保存到「我的环境」或接入模型和智能体。打开预览不会发起模型请求。
4. **用 CLI 导入。** 本机服务运行时，在另一个终端执行 `uv run trialoom templates import-community meetings --revision 1`。容器版使用 `docker compose exec trialoom trialoom templates import-community meetings --revision 1`。再用 `templates list --visibility private` 核对私有引用。内容相同的版本复用同一副本，标注最近导入来源。历史报告保持原样。
5. **分享。** 每套环境包含 2–40 个测试点。使用模拟数据，检查初始记录、工具参数和正反例。编辑器点击「分享到社区」试跑并导出，登录官网后在投稿页选择文件、业务领域和标识，再确认发布。文件上限为 64 KiB。网站的结构校验与工作台实际试跑会分别标识。
6. **维护。** 在「我的发布」打开环境并发布新版本。每次更新保留原链接和讨论。作者可以单独撤回或恢复版本，已经被其他用户下载的副本不会一同删除。在[我的讨论](https://trialoom.cv/discussions?lang=zh)查看收到的回复和发出的评论，点击标题定位原文。用户可以删除自己的新评论，遇到不适当的投稿或评论可以提交举报，由审核账号决定是否隐藏。

工作台通过系统代理设置下载外部 HTTPS 环境包，也支持 `HTTPS_PROXY` 和 `NO_PROXY`。本机回环地址直连。个人模式和项目自带的 Compose 默认使用 `https://trialoom.cv`。独立团队服务需要在工作台端配置 `TRIALOOM_COMMUNITY_URL`，例如 `https://community.example.org`，不附加路径或查询参数。设为空字符串可关闭在线导入。无法联网时，先下载环境文件，再使用「创建环境 → 导入整套 JSON」。官网与工作台账号相互独立，工作台内的「发布整套到公共库」仅在当前服务内共享。
