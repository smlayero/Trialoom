# OpenAI 兼容模型接入

使用已有 agent 示例连接显式指定的 HTTPS Chat Completions 服务：

```powershell
uv sync --locked --extra agent
# 在进程环境设置 TRIALOOM_API_KEY，密钥不要写入场景文件。
uv run --extra agent python examples/ling_agent.py --provider openai-compatible --base-url https://your-provider.example/v1 --model YOUR_MODEL --scenario-file examples/custom-calendar-live/scenario.json --expected-claim completed --max-requests 8 --max-tools 12 --timeout 180 --output runs/model-custom
```

示例脚本名称保留为 ling_agent.py，也支持兼容服务。--base-url 是不含 /chat/completions
的基础地址，例如 `https://your-provider.example/v1`。
兼容模式必须显式指定模型与地址，读取 TRIALOOM_API_KEY，不回退到 LING_API_KEY 或其他服务。
拒绝 URL 内嵌认证、查询参数及非 HTTPS 地址。没有预设可用模型清单，服务端决定模型是否可用。

默认仍为 Ling 模式，使用原固定地址、模型选择和 LING_API_KEY。
兼容模式只使用标准请求设置，不发送 Ling 的 thinking 和 enable_search；
--thinking 仅供 Ling 模式使用。新服务的推理/搜索默认行为由服务端决定，不声称已关闭。
SDK 重试为 0，单次请求超时 45 秒，每场景另有模型请求、工具调用和时间预算。

服务需支持函数工具调用与 finish_task 结构化完成工具；Hello 文本请求成功不能代替 agent
工具循环验证。--scenario、--scenario-file、--expected-claim、--repeat 及诊断/重放流程
与原入口相同，详见 [自定义场景](CUSTOM_SCENARIOS.md)。summary.json 记录实际 provider、
endpoint 和请求模型名。服务返回的模型标识不构成底层模型身份的独立验证。

每次测试使用新目录。认证或服务错误会记录错误类型及 HTTP 状态码并停止后续场景，
不将异常响应正文或认证头写入报告。密钥只用于进程环境和客户端认证。
