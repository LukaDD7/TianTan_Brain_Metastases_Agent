# V10.1 多专科 MDT 材料

| 文件 | 用途 |
| --- | --- |
| [V10.1 最小可靠性修复验证](MINIMAL_RELIABILITY_CN.md) | Case 19、21、38 定点复验、同稿发布复演及回归结果 |
| [V10.1 临床可靠性迭代](CLINICAL_RELIABILITY_CN.md) | 证据与药学修复、真实病例结果、同稿闭环及科研稿索引 |
| [V10.1 开发运行与真实复验](DEVELOPMENT_LOOP_CN.md) | 接口诊断、合成交接、修复和验收状态 |
| [实施契约](../../TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md) | 医院要求、独立阶段、专科职责、最小数据契约、失败与安全出口 |
| [功能迁移矩阵](MIGRATION_MATRIX.md) | V9 临床能力、V10.0 现状、各科在 V10.1 的保留方式及历史执行依据 |
| [证据与执行计划](EVIDENCE_AND_EXECUTION.md) | 工具迁移、共享证据、配置上限和预期代码路径 |
| [实施与验证记录](IMPLEMENTATION_RECEIPT.md) | 各阶段交付、实际 smoke、预算恢复及 V10.0 初步对照 |
| [历史资源画像](HISTORICAL_RUNTIME_PROFILE.md) · [预算架构](BUDGET_ARCHITECTURE.md) | 历史逐请求统计、预算调用链、governed 预留与结算 |
| [本轮中文综合报告](DELIVERY_REPORT_CN.md) · [真实合成 E2E](REAL_PROVIDER_E2E_REPORT.md) · [接口发现](RUNTIME_INTERFACE_FINDINGS.md) | 两次 Boyue 合成运行的实际消耗、17 项结论、未完成闭环、定点修复与临床限制 |
| [临床决策完整性复验](CLINICAL_DECISION_INTEGRITY.md) | 主席行动、定点修订、药学范围、专科纠错、真实组件诊断与正式复验 |
| [三版本评测方案](EVALUATION.md) | V9/V10.0/V10.1 历史及受控对照、REQ-01/02、Reviewer 配对和盲评 |
| [V10.0 离线研究汇总](../v10/CLINICAL_CAPABILITY_OFFLINE_REVIEW.md) · [V10.0 受控实验](../v10/CLINICAL_CAPABILITY_PROTOCOL.md) | 已完成的离线核验和待运行的 E1–E3 实验 |
| [V10.0 本地材料索引](../v10/CLINICAL_CAPABILITY_MATERIALS.md) | 给授权医生和研究协调者的本地材料入口 |

## V10.1 独立入口

V10.1 通过 Boyue 独立执行 Prepare、六个临床专科、MDT 主席与 Evidence Auditor。各阶段共享只追加的证据注册表，主席请求前冻结 P/E。观察模式根据诊断及补丁进展继续结构修复。主席默认按 Finding 修改局部字段，所见条目及相关 P/E 随本次请求绑定。Runtime 合并并复验，按新稿更新药学覆盖，每个拟选稿单独重审。

开发入口默认观察模式。模型与外部取证按 Provider 限制执行，累计请求、时间和用量只记账。暂态错误退避后可再次派发，采用 Provider 的 `Retry-After`。连接和传输停滞有独立检测，持续 900 秒没有进展会结束本次逻辑请求。结构修复遇到同类无进展、永久错误或操作者取消时终止。显式选用 `--budget-mode bounded` 或 `governed` 可运行带研究配额的历史路径。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10_multi \
  -f "$case_path" --out workspace/traces/dev
```

将 `case_path` 设为授权病例原文路径。Boyue 使用 `BOYU_API_BASE` 和 `BOYU_API_KEY`。默认文本模型为 `deepseek-v4-pro-0813`。使用备用模型时，在 V10.1 或 V10.0 的命令中添加 `--model qwen3.8-max`。V9 主入口和普通批次可通过 `--brain-model boyue/qwen3.8-max --sa-model boyue/qwen3.8-max` 选择备用模型。同一请求的传输重试沿用已选模型。两个 ID 均已通过认证模型列表和 V10.1 合成 Function Calling 探测。

V9 普通批次会记录选定模型，续跑沿用该记录。旧批次若已有尝试记录或运行产物，但缺少模型记录，派发待跑病例前须用 `--brain-model` 和 `--sa-model` 提供原先使用的两条路由。已有有效报告的病例可以直接跳过。尚未派发的批次可以使用当前默认值。

观察模式默认采用 Provider 的输出设置，单次请求总时限默认不设。`--max-output-tokens`、`--request-timeout-seconds` 和 `--max-transport-retries` 可显式指定单次输出、单次发送总时长和同一逻辑请求的重试轮数。外部取证通过 `--external-tools pubmed label oncokb` 显式选择，OncoKB 使用 `ONCOKB_API_KEY`。本地可提供 `--guideline-manifest`、`--clinical-as-of` 和 `--knowledge-cutoff`。

在同一条命令后添加以下选项即可定点运行。

| 选项 | 执行方式 |
| --- | --- |
| `--stage neurosurgery` | 单独调用神外，以本次原始 P 和本地取证为依据。 |
| `--stage neurosurgery --reuse "$run_dir"` | 复用同一病例的前序记录，重新调用神外。把 `run_dir` 指向包含 `execution.json` 的运行目录。 |
| `--from-stage radiation --reuse "$run_dir"` | 从放疗开始完成后续阶段，标记为 `continued`。 |
| `--stage primary_oncology --replay "$run_dir"` | 将保存的原始首答交给当前校验器，记录 Schema 是否相同。离线回放产生零次 Provider 调用。原回复的模型以归档的 Provider 回执为准。 |
| `--stage evidence_auditor --reuse "$run_dir"` | 对已有运行的已接纳稿件发起独立审核。 |
| `--stage revise --reuse "$run_dir"` | 对已有运行中配对的初稿和初审进行修订调试。 |
| `--revision-interface replacement` | 在受控对照中使用整条替换对象。默认 `local` 用字段改动表达。 |

阶段的 `roles/<stage>/request_1.json` 保存提示、可见上下文和 Wire Schema，`provider_requests.json` 保存实际请求体，`provider_outputs.json` 保存原始响应。接纳、诊断及隔离见 `record.json`、`candidates.json` 和 `recovery.json`。重复阶段的回执放在各自的 `round_###/`。`drafts/revisions/round_###/` 保存修订前稿件、前序审核、实际改动、修改稿和同稿重审。`drafts/revision_rounds.json` 记录各轮收尾状态，`execution.json` 记录最终选定稿及独审哈希。

`report.md` 与 `report.json` 是默认报告。退出码 `0` 对应 `complete`，`2` 对应 `restricted` 或 `incomplete`，`1` 对应输入、写盘或其他工程失败。前台运行可按 Ctrl+C 取消，退出码 `130`，已落盘材料和执行台账保留。`drafts/research_review.md` 汇集已取得的专科意见、Chair 行动、来源、未决事项和独立审阅。报告标记 `REQUIRES CLINICAL REVIEW`。病例、报告与调用原文只保存在授权目录。

安装 `mdt_v10_multi/requirements-dev.txt` 中的依赖后可运行本地回归。测试使用合成数据与 HTTP 替身。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10_multi/tests mdt_v10/tests
```
