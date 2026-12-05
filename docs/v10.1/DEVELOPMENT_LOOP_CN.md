# V10.1 开发运行与真实复验

**REQUIRES CLINICAL REVIEW** · 本轮仅使用 `SYNTHETIC_MDT_CASE_001`、仓库内的合成证据和 Boyue 真实模型。病例 SHA-256 为 `4d71c1a3762936731c2944c95fee028b6ebbc0a10f1ff540a96eeec5894d61d5`。开发分支为 `v10.1-development-loop`，起点为 `c2fc2825`。各实验的实际源码指纹、配置与来源摘要见对应的 `execution.json`。

## 开发入口

`python -m mdt_v10_multi` 默认走 `observe`。历史累计 Token、POST 数、跨阶段资源预留及费用未知退出默认派发和恢复决策。普通运行直接使用本次配置，记载实际请求、响应、耗时、用量和错误。原有 `bounded` 与 `governed` 显式选用时可复现历史研究流程。开发保留 Provider 配置校验、请求超时、按错误分类的有限传输重试和一次结构修复。收到 HTTP 状态或送达未知的尝试计入物理 POST，预算预约另行记录。未实报金额或缺少共同币种时，汇总费用为 `unknown`。 [运行参数](README.md) · [项目协作协议](../../AGENTS.md) · [接口审计技能](../../.agents/skills/agent-interface-audit/SKILL.md)

```bash
python -m mdt_v10_multi \
  -f mdt_v10_multi/tests/fixtures/workflow/patient.txt \
  --guideline-manifest mdt_v10_multi/tests/fixtures/workflow/manifest.json \
  --clinical-as-of 2031-04-04 --knowledge-cutoff 2031-04-04 \
  --model deepseek-v4-pro --out workspace/traces/dev
```

配置 Boyue 的 `BOYU_API_BASE` 与 `BOYU_API_KEY` 后可直接运行。添加 `--stage neurosurgery` 定点执行。添加 `--from-stage radiation --reuse "$run_dir"` 可从放疗续跑。添加 `--stage primary_oncology --replay "$run_dir"` 可将存档首答交给当前校验器。续跑和回放会核对病例、时点、来源与前序产物。回放依照当次请求，且记录实际 Schema 的差异。三个已有其他 worktree 均含未提交内容，已保留。

开发阶段能观察上游失败后的 Chair 与 Auditor。默认报告仍受 Readiness、药学状态、来源校验和独立同稿审核约束。临床产物标记 `REQUIRES CLINICAL REVIEW`，`clinical_approval=false`。 [主流程](../../mdt_v10_multi/pipeline.py) · [发布安全检查](../../mdt_v10_multi/safety.py)

## 神经外科输出机制诊断

Boyue 四次均实报型号 `deepseek-v4-pro`。用同一病例上下文，用户消息的 SHA-256 均为 `e355f0933e35bac7b8cf5c40f843ba558854b2bfe7bac47fcb5b6693901940b6`。温度 0，推理档 `low`，每次输出上限 16,384。系统提示随目标表达调整，C 与 D 的工具参数及临床字段也不同。

| 机制 | 真实结果 |
| --- | --- |
| A 自然语言 | 完成会诊分析，包含病变、候选行动、条件和未决资料。 |
| B 普通 JSON | 可解析，提交了判断、选项和缺口。 |
| C 最小工具 Schema | 完成工具调用。原始参数通过本地 JSON Schema 检查。 |
| D 原有完整工具 Schema | 返回 `tool_calls`。本地 Schema 在 `assessment/0` 与 `specialty_details/operative_conditions_and_risks/0` 检出缺失 `statement`。两个对象各有 491、444 个重复 P 引用。 |

同一模型和病例在前三组生成了会诊正文。完整工具接口要求把相关的判断、行动与风险分散在多个结构中，实答在这些位置退化。D 的完成原因只表明工具调用结束，Provider 仍返回了缺必填字段的参数。结果支持优先简化界面，同时保留本地验收。四组各执行一次，提示设计与工具复杂度共同变化，现有数据无法量化 Provider 解码与任务重复各自的影响。 [四组真实请求与原答](../../workspace/traces/v10_1_development_loop/diagnostics/20261205T075645_8bfe8df6) · [诊断台账](../../workspace/traces/v10_1_development_loop/diagnostics/20261205T075645_8bfe8df6/execution.json)

## 实施与复验

| 组件 | 修改与实际结果 |
| --- | --- |
| Prepare | 五个集合必须显式交付。用药覆盖区分 `extracted`、`no_relevant_exposure` 和 `insufficient_information`。缺失字段有独立验收错误。Prepare 聚焦患者事实和资料缺口。Pharmacy 独立检查原始 P，保留暴露核对不足的 Readiness 阻断。全新 Pro 运行抽取了 P0003、P0007，二者随同实际用药进入药学请求。 |
| Primary Oncology | 保留扁平疗程与嵌套疗效各自的 P。要求提供有正文的内科判断，空 E 请求不暴露无可用证据的字段。疗程线次核验原文。Pro 全新请求提交一个有根部 P 和独立疗效 P 的疗程，Runtime 定点修正其他正文后接纳。Flash 首答通过 Wire Schema，Runtime 检出正文重复和 30 个缺乏实质内容的疗程，修复后仍拒收。 |
| Neurosurgery | 模型分别提交来源绑定的专科判断、行动、必要的操作风险和未决资料。移除重复的操作目标、围术期风险清单和患者观察结构，保留规范对象供下游使用。当前 Pro 与 Flash 全新请求均首答接纳。 |
| Radiation | 简化重复表达，保留既往照射及来源明确的判断、行动和待补资料。Pro 定点修正截断片段后接纳，Flash 全新请求首答接纳。 |
| Oncology Pharmacy | 用药范围、目标和安全结论在同一核对对象中交接。病例来源和独立暴露覆盖分别留存。已核对的范围和每项安全状态分别判定。 |

[模型侧契约](../../mdt_v10_multi/contract.py) · [本地接纳与恢复](../../mdt_v10_multi/recovery.py) · [Flash 内科拒收](../../workspace/traces/v10_1_development_loop/fresh_e2e/20261205T092440_4e38d7ab52ee/roles/primary_oncology/recovery.json) · [Pro 内科恢复](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/roles/primary_oncology/recovery.json)

## 真实主链路

这里的 **Wire Schema acceptance** 指原始函数参数通过实际发送的 JSON Schema。**Runtime acceptance** 指候选经来源绑定、语义校验和必要的定点恢复后接纳。**Semantic task completion** 还需要核对事实、适用性和结论的实质内容。**Specialist handoff** 以 Chair 实际请求中的六科意见为准。**Integration replay** 或续跑复用前序产物，**Fresh E2E** 在同一运行中发起全链路请求。**Clinical review** 保留给授权医生。

### 全新 Pro 运行

运行 `20261205T093418_b92eedef1953` 从 Prepare 启动，六科全部真实执行。Provider 实报 `deepseek-v4-pro`。临床和知识截止均为 `2031-04-04`。派发时 HEAD 为 `c2fc2825`，当时已加载开发改动，实际源码快照 SHA-256 为 `18ca463e85afa98905a3587bcce5a293164a0cff2520dd5d09b5a578e7a96908`。

| 角色 | 首答 Wire Schema | Runtime | 实际交接 |
| --- | --- | --- | --- |
| Prepare | 通过 | 首答 `completed/full` | 事实和用药范围进入下游。 |
| Imaging | 通过 | 首答 `completed/full` | 影像观察进入基础会诊快照与 Chair。 |
| Primary Oncology | 通过 | 定点恢复后 `completed/full` | 来源绑定疗程和系统治疗判断进入基础快照与 Chair。 |
| Molecular Pathology | 通过 | 首答 `completed/full` | 分子结果进入基础快照与 Chair。检测方法和部分检测状态需核对原文。 |
| Neurosurgery | 通过 | 首答 `completed/full` | 收到三个基础专科，同批独立提出神外判断与行动。 |
| Radiation | 通过 | 定点恢复后 `completed/full` | 读取同一基础专科快照，结果进入药学及 Chair。 |
| Oncology Pharmacy | 通过 | 首答 `completed/full` | 读取前五科及原始 P，提交 9 项核对。 |

Chair 的实际请求含六份已接纳交接、58 条独立判断、9 个药学目标及其核对。Readiness 为 `final_ready=true`，阻断清单为空。P0003、P0007 两项用药与其余七项目标的药学状态均为 `unreviewed`，相应操作条件继续待核。 [实际 Chair 请求](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/roles/orchestrator/provider_requests.json) · [Readiness](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/chair_readiness.json) · [药学对账](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/roles/oncology_pharmacy/reconciliation.json)

Chair 首答通过 Wire Schema，Runtime 发现依赖缺少协同条件及一条占位陈述，定点修复后接纳。独立 Auditor 首答接纳。审核稿与报告选中稿 SHA-256 均为 `f8e040137f7823616c1c0a8692f95af86b791a15c85d2362ed4b29aff9560320`，审核记录也与同一运行台账配对。 [Chair 修复](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/roles/orchestrator/recovery.json) · [初稿](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/drafts/initial.json) · [Auditor 原答](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/roles/evidence_auditor/provider_outputs.json) · [有效审核](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/drafts/initial_review.json)

Auditor 记录两项重大证据错配和一项次要日期差异。E0001 的合成文本没有提供诊断阈值，E0002 没有提供放疗分次依据。默认报告为 `restricted / major_findings`，`decision=null`。此轮使用 `--no-revision` 保留首轮审核。旧执行回执将跳过原因合并写入条件与预留提示，当前代码已单列配置关闭原因。全程共 12 次物理 POST，实报 154,884 输入和 61,284 输出 tokens，耗时约 23 分钟，费用未知。 [执行台账](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/execution.json) · [默认报告](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/report.json) · [合成来源原文](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/sources/evidence.json)

### 通用修订与同稿重审续跑

从 `evidence_auditor` 续跑 `20261205T095900_e672bd09ca37`，复用同病例、同时点的六科结果和已接纳初稿。新一轮 Pro 独审、通用 Revision 和正式 Re-review 均首答 `completed/full`。初稿和新独审绑定 `f8e040137f7823616c1c0a8692f95af86b791a15c85d2362ed4b29aff9560320`。修订稿、正式重审和选中稿绑定 `0d4b352c30f25315f1a75c2e8bb7137d49694fe007b106cb051d032ecfb0c24a`。两份规范稿的 SHA-256 已独立重算。 [续跑台账](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/execution.json) · [初审](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/drafts/initial_review.json) · [修订稿](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/drafts/revision.json) · [有效重审](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/drafts/revision_review.json)

| 问题 | 通用修订与重审结果 |
| --- | --- |
| A8 对 E0002 的证据错配（重大） | 修订只更新 A8 的 `rationale` 和行动级 `e_refs`。嵌套参数仍引用 E0002，重审保留原重大项。 |
| D021 采纳时的日期差异（次要） | 修订未涉及 D021，重审再次登记。 |
| A2 对 E0001 的证据错配（重大） | 续跑初审未报告此项，正式重审独立发现。全新 Pro 的独审也曾记录同一问题。 |

重审的 `resolved_prior_findings` 为空。默认报告仍为 `restricted / major_findings`，`decision=null`。此次续跑共 3 次物理 POST，实报 102,069 输入和 17,952 输出 tokens，费用未知。 [Revision 原答](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/roles/revise/provider_outputs.json) · [接纳的补丁](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/drafts/revision_edits.json) · [Re-review 原答](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/roles/re_review/provider_outputs.json) · [默认报告](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/report.json)

### 对照运行

| 运行 | 执行类型 | 实际结果 |
| --- | --- | --- |
| `20261205T092440_4e38d7ab52ee` | Fresh E2E，`deepseek-v4.1-flash` | 五科完成，内科拒收并成为 Readiness 阻断项。Chair 出 provisional 稿，独立审核有两项重大问题。默认报告 `incomplete / major_findings`。 |
| `20261205T093213_e6f677c3d209` | Integration continuation，`deepseek-v4.1-flash` | 复用 Prepare 和前四科，真实运行放疗、药学、Chair 与 Auditor。六科交接齐全，Readiness 通过。同稿审核有一项重大、三项次要意见，默认报告 `restricted / major_findings`。 |

[Flash 全新执行](../../workspace/traces/v10_1_development_loop/fresh_e2e/20261205T092440_4e38d7ab52ee/execution.json) · [完整交接续跑执行](../../workspace/traces/v10_1_development_loop/complete_handoff/20261205T093213_e6f677c3d209/execution.json)

## 待解决的技术问题

- 引用 ID 的合法性检查已生效。放疗、内科及神外交接仍将部分超出 E 原文的判断带入 Chair，嵌套参数中还出现单字名称。最小复验应追踪一个原始判断到 Chair 参数的来源链，核对实际支持和参数完整性。 [独审记录](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/drafts/initial_review.json)
- 通用 Revision 能替换行动并触发同稿重审。涉及行动及其嵌套参数的证据更正，目前仍会遗漏子对象。用已记录的 A8 补丁复现漏改，验证同一 Finding 的多个位置都能被编辑和独立审查。 [修订与重审记录](../../workspace/traces/v10_1_development_loop/production_revision/20261205T095900_e672bd09ca37/drafts)
- P0002 只记录合成标记结果和颅内未取材。分子病理输出另提到可能的检测方法，并把部分未记载的检查写成 `not_tested`。该角色的 `completed/full` 是 Runtime 接纳结果，检测事实仍需独立来源核验。 [P 原文](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/sources/patient.json) · [分子病理接纳稿](../../workspace/traces/v10_1_development_loop/fresh_pro_e2e/20261205T093418_b92eedef1953/roles/molecular_pathology/output.json)

## 原始证据与验证

每次运行的 `roles/<stage>/request_1.json` 保存 Prompt、Context 与 Wire Schema。`provider_requests.json` 和 `provider_outputs.json` 保存实际发出的参数和原始 Provider 回执。`recovery.json`、`record.json` 记录诊断、接纳与隔离。`drafts/` 保留稿件、独立审核与科研稿。`execution.json` 记录执行类型、角色来源、稿件和审核摘要及实报用量。 [真实实验目录](../../workspace/traces/v10_1_development_loop)

V10.0 和 V10.1 回归合计 776 项通过，四条 Pydantic 序列化警告来自历史 Chair 测试。独立复核检查了中断后的分组取证、稀疏 E 编号、角色隔离及传输统计，也对九个初始阶段及修订阶段做了离线首答回放。用同一 CLI 回放真实神外首答得到 `completed/full`，回放 Flash 内科首答重现拒收。离线回放均为零次 Provider 请求。 [神外回放](../../workspace/traces/v10_1_development_loop/production_replay/20261205T095721_05f76b4d1963/execution.json) · [内科回放](../../workspace/traces/v10_1_development_loop/production_replay/20261205T095721_5b80fdab322d/execution.json)
