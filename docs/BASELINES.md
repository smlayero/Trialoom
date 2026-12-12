# 批量重放基线与升级门禁

基线是带名字、revision、格式版本和固定内容摘要的 checkpoint 文件集合。
它复制历史证据，默认逐条检查整个清单，用于判断同一行为契约内的实现升级是否改变了历史轨迹。

## 创建与运行

同一份基线可以同时包含会议、采购、报销等环境。CLI 与 Python 的 `run_baseline` 默认按每条快照的环境 ID 和行为版本选择引擎。Python 宿主也可以传入固定的 `environment` 或按场景构造引擎的 `environment_factory`，两者只能选一项。

```powershell
uv run trialoom baseline create runs/first-checkpoint.json runs/second-checkpoint.json --name calendar-history --revision v1 --output baselines/calendar-v1
uv run trialoom baseline run baselines/calendar-v1/baseline.json --output runs/baseline-check
```

输入先全部验证，输出目录必须尚不存在。每份 checkpoint 复制到相对路径 checkpoints/001.json 等，
自动生成稳定的 case-001 等条目标识，baseline.json 最后写入。失败导出可能留下目录，
但没有完整清单就不能作为基线使用。目录可整体搬移到另一台机器，无需原数据库。
不允许空清单、空动作历史、重复快照或含内部环境错误的源证据；业务 FAIL 可以成为基线。

已提供六份固定历史样本：

```powershell
uv run trialoom baseline run tests/fixtures/replay-baseline-v1/baseline.json --output runs/history-gate
```

来源对应关系见 [固定历史基线](../tests/fixtures/replay-baseline-v1/README.md)。
包括四份真实模型环境轨迹和两份原生事件脚本轨迹；保留旧版独立宿主写入和新版事件机制。
模型、控制器、预算和最终声明没有被重新执行，MATCH 只表示环境轨迹一致。

## 门禁规则

| 退出码 | 汇总状态 | 规则 |
| --- | --- | --- |
| 0 | MATCH | 所有选中条目均 MATCH |
| 1 | DIVERGED | 至少一项行为分歧，且没有 ERROR |
| 2 | ERROR | 任何条目缺失、损坏、摘要不匹配、版本不兼容、执行/写入错误，或清单与选择无效 |

每条输入按清单固定摘要复核。即使替换文件能通过自身摘要校验，也会因不匹配清单而 ERROR。
相对路径不能逃出基线目录，解析后的符号链接也必须留在目录内。
单条异常不会跳过其他条目；全部尝试后保存汇总。顶层输出无法写入时返回 ERROR，
可能只留下部分证据，没有完整 summary.json 的输出不能算作门禁通过。
不提供自动更新预期结果或允许 ERROR 通过的选项。

可用 `--case case-003 --case case-006` 选择子集。按原清单顺序执行，并在输出中保留
available_cases、selected_cases 和 complete；子集 MATCH 不等于完整基线通过。
CI 升级门禁应运行未筛选的清单，已在独立 wheel 安装测试后加入六条固定基线检查。

summary.json 和 summary.md 记录总结果、各条目的错误或首个分歧、原业务判定和证据链接。
每条有效输入复用单次重放器，保留 source-checkpoint.json、run.sqlite3、steps.jsonl、
report.json、checkpoint.json、replay.json 和 replay.md，详见 [REPLAY.md](REPLAY.md)。
输出根目录的 baseline.json 只是输入清单副本，不是重新导出的可运行基线包。

## 版本与信任边界

revision 是作者指定的版本标签；summary 同时记录规范化清单摘要，避免仅凭同名标签判断内容一致。
内容摘要不是签名，不能防止恶意同时替换清单和全部证据。
格式 1 清单可以同时引用格式 1/2 checkpoint；每条重放仍要求环境 ID 和行为版本匹配。

输入异常诊断、快照和状态差异均是宿主信息，不应放回模型提示词。
重放失败业务不代表模型能力改善；新基线也不构成供应商兼容性或跨行为版本迁移证明。
接受有意行为变化时，应审阅分歧后另建 revision 和目录，保留旧版，而非就地覆盖基线。
