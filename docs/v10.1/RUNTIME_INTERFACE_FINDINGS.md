# V10.1 真实运行接口与职责审计

> 后续稳定性轮次已补修 Chair 状态采纳、episode 条目级恢复、Readiness NA 完整性和实验评分器；详见 [Chair Contract Audit](CHAIR_CONTRACT_AUDIT.md) 与 [中文综合报告](CHAIR_STABILITY_REPORT_CN.md)。下文仍是此前两次完整运行的历史发现，不应把后续组件结果倒写为完整 E2E 通过。

## 审计方法与边界

审计对象为两次固定合成病例的真实 Boyue 请求与回复，以及当前最终工作树。逐请求路径为：

`request_N.json / provider_requests.json → provider_outputs.json → CandidateRecovery → candidates/output.json → 下一角色 request_N.json → Chair → Auditor → report`

`receipts/real_synthetic_chain_audit.json` 重算请求 hash、动态 Schema、函数身份、usage、输出 hash 和同一 REF/RX 快照下的 handoff。所有真实输入和回复均为合成 fixture；未用真实患者材料做在线审计。

结论严格区分程序缺陷、模型语义、Provider/传输、token 配置和尚未验证的解释。两次 Chair 均未成功，故 Chair 修订、独审、修订后重审的真实接口本轮 **NOT RUN**。

## 已证实的程序缺陷与处置

| 严重度 / 缺陷 | 修复前证据 | 修复与最小复验 | 当前状态 |
|---|---|---|---|
| P1：非空 specialty_details 被当成“无临床内容” | Run 1 Imaging 第二答有 4 个 sourced lesions，却报 `completed requires...`；Molecular 两答同样误拒 | `models.py::SpecialistAssessment.check_applicability` 接受非空 details；固定原答重放保留 4 个病灶及 statement，空 details 仍拒绝；第二次 Imaging 首答接纳 | **VERIFIED（固定回复/离线）；最新组合未经第三次在线全流程** |
| P1：恢复请求重复占用恢复池 | Run 2 Prepare 首答后，恢复被误报缺 6,706 输出 tokens | `budget.py::_check_governed_capacity` 对本次恢复使用 `consume_recovery`；同配置最小反例修复前拒绝、修复后允许 | **IMPLEMENTED BUT NOT FULLY VERIFIED** |
| P1：已释放预留可被 settle 复活 | 第一轮 Reviewer 的 ReceiptWriteError 离线反例在 release 后又计一次请求 | `GlobalBudget.settle` 排除 released；真实 `Run.generate` 写前失败路径回归证明无 POST、占用归零 | **VERIFIED（离线故障注入）** |
| P1：自定义 Provider 可绕过物理台账 | 第一轮 Reviewer 注入自定义 Provider，16 次 mock POST 只记 8 次 | `pipeline.py::validate_provider` 同时用于 `Run` 与 `run_mdt`；真实 Boyue 只接受 StageBoyue，替身须显式 fake/test_only | **VERIFIED（离线入口拒绝）** |
| P2：确认写前 TLS 失败被列作 uncertain | Run 2 Molecular 停在 CONNECTED、无 REQUEST_WRITING，但冻结回执保留完整 uncertain 上界 | 结算只释放 `outcome_unknown=false` 且未进入写入的 attempt；unknown、已写失败和缺 usage 仍保留 | **IMPLEMENTED BUT NOT FULLY VERIFIED**；历史回执未回改 |
| P2：逻辑请求、工具及条件路径的预算边界不完整 | Reviewer 分别给出下游逻辑数挤出独审、governed 工具绕过、零恢复池仍允许 revise 的反例 | 增加下游逻辑预留；governed 工具硬门；条件阶段计入共享恢复池 | **VERIFIED（离线回归）** |
| P1：必需下游输入预留与实际准入不一致 | 最终 Reviewer 证明旧 LIMITS 会让上游消耗本应保留的下游容量 | Preflight/downstream 统一使用 `config.input_limit`；低预算在首个 POST 前报告 shortfall，充足预算下大输入必需下游可派发 | **VERIFIED（离线）；在线 NOT RUN** |
| P1：真实验收入口仍使用旧累计 cap | 定点复核证明旧脚本会在新 Preflight 的首个 POST 前拒绝 | `main()` 与测试共用 `acceptance_config`；首/次未来配置均 Preflight feasible，第二次另按首跑上界接受 Campaign 约束 | **VERIFIED（配置级）；main 在线 NOT RUN** |
| P1：只有 P 引用或空白字段的 treatment episode 被接纳 | Run 2 Primary 的 32 个 episodes 中 24 个没有其他临床内容；Reviewer 又给出空白线次和日期反例 | `TreatmentEpisode` 要求线次、成分、日期、反应或停止原因至少一项，文本先 `strip()`；冻结回复及空白反例均拒绝，合法内容仍接纳 | **VERIFIED（固定回复/离线）；在线 NOT RUN** |
| P1：信息类别被当成药物核对目标 | Run 1 Pharmacy 的 15 项中包含未记录合并用药、费用偏好等非药物类别 | 新 Schema 要求 `entry_kind=medication/information_gap`；Runtime 只给药物暴露建 target，缺口确定性进入 limitations；首答/定点修复枚举一致 | **VERIFIED（离线及合成重放）；在线 NOT RUN** |
| P2：条件修订规划重复占用恢复池 | 最终 Reviewer 证明实际可顺序执行的 revise/re_review 被 `can_reserve` 误拒；1024 cap 仍有预检/派发差异 | mandatory/conditional 使用统一容量计算，条件阶段只消耗一次共享 recovery，时间口径同步；1024/1536 均按真实顺序完成两次离线预留和结算 | **VERIFIED（离线）；在线 NOT RUN** |
| P2：历史未提交运行只有聚合源码指纹 | 两次真实运行的 commit 相同但源码指纹不同，无法重建精确快照 | 新 governed manifest 保存逐文件相对路径和 SHA-256；不反改历史 | **未来运行离线 VERIFIED；历史精确快照 NOT IMPLEMENTED** |

每次修复均保留原运行，不通过改临床 Prompt、降低 32,768 输出或删除独审制造通过。恢复预算修复后的真实 Prepare 行为仍为 **NOT RUN**。

## 真实模型语义与内容风险

### 1. Chair 截断与恢复失败：已复现，未解决

两次 Chair 首答均触及 32,768，且不是多个必要字段自然超出：原始 JSON 都停在第一个 `current_status.statement` 的长重复文本中。Run 1 因六次恢复名额已被前序角色使用而未发第二次；Run 2 的第二次请求确实发出，返回完整 JSON，但 actions 为空且 `no_action_reason` 为空，违反“有来源行动或明确无行动理由”的语义契约。

- 已证实：生产 token 上限未被 Runtime 降低；长输出主要是重复 statement；第二次恢复不再是预算阻断。
- 已证实：无有效稿时不调用独审，也不发布 decision。
- 未证实：把原因归为 Schema 太复杂、上下文太多或 Provider 固有缺陷。没有单因素对照，以上解释均为 **UNKNOWN**。
- 未解决：需要后续以固定输出重放和必要的单因素接口实验定位；本轮授权次数已用完，没有继续采样。

### 2. Pharmacy：工程修复成功不等于药学内容正确

Run 1 Pharmacy 首答有日期错误，358 输出的两字段修复使结构校验通过，并非截断修复。原始回复仍有两类严重内容问题：

- 在无 openFDA 工具调用、也无该来源证据的情况下，正文声称对两个虚构药名“openFDA 无命中”。执行台账只有本地指南工具，`http_calls=0`。
- `reconciled_medications` 从两项实际用药扩为 15 项，包含“未记录的合并用药”“费用偏好”“实验室基线”等非药物缺失项。后续 Runtime 据此生成 15 个核对 target，并以 unreviewed checks 保留。

这证明模型语义错误会扩大下游药学核对范围；也证明当前 unreviewed 状态和最终不发布门阻止它被当作安全清除。不能把第一次的定点修复称为临床药学验收。Run 2 Pharmacy 首答通过、仅保留两项实际道具用药，未再声称 openFDA 检索；两次样本不能证明问题永久消失。最终代码已增加显式 `entry_kind` 并只给 `medication` 建 target；冻结修复稿的合成标注重放生成 3 个药物目标、保留 12 个信息缺口，但当前在线行为仍 **NOT RUN**。所有药学内容 **REQUIRES CLINICAL REVIEW**。

### 3. 通过 Schema 的专科输出仍有语义缺口

- Run 2 Primary Oncology 首答生成 32 个 treatment episodes，其中 24 个只有 P 引用而 components、日期、response 和 stop reason 均为空；旧校验曾将其标为 completed，当前固定重放已拒绝。重复但非空的条目仍需语义审查，Runtime 不自动猜测合并。
- Run 2 Imaging 和 Radiation 虽完成，但 statement 中存在大量“结束/不再重复”式文本，削弱信噪比；Imaging 还把非影像用药和症状纳入本科 patient_findings。
- 多个 statement 在正文写入其他 P/E 标识，而条目级 `p_refs/e_refs` 未完整列出这些来源。`validation.py::validate_refs` 已拒绝不可见或非法 ID，但不证明正文内每个引用都绑定到当前条目的来源集合。这是已观察到的来源完整性边界，需独审或更明确的接口约束；不能由程序猜测临床事实后自动补引。
- Neurosurgery 两次首答都有无来源 assessment，说明 `AssessmentItem.require_source` 正确拦截了模型语义错误。Radiation 的日期精度错误和 Pharmacy 的日期错误也属于模型问题，不是 Runtime 应猜值修复的事项。

这些问题使“合成临床内容一致性”保持 **REQUIRES CLINICAL REVIEW**，即使未来获得 L6 工程闭环也不能自动消除。

## Agent-centric Interface 逐项核对

1. **内部执行身份：VERIFIED（本轮已执行 Schema 范围）。** 模型不填写 run_id、attempt_id、budget、剩余 token 或物理重试字段；强制函数名由 Runtime 绑定。
2. **数组位置与局部修复：VERIFIED（已执行范围）。** 定点修复只提交 `edit_N` 的允许字段；第一次 Pharmacy 只替换日期字段，其他原答由程序保留。修订使用语义 target，真实 revise 未运行。
3. **重复语义对象：部分存在问题。** Prepare 的同一患者事实、专科 patient_findings 与 specialty_details 可由模型重复填写；真实输出出现重复/空条目。是否应进一步减少字段必须由固定回复对照证明，不能只凭 token 数重构。
4. **Schema 与 Runtime 一致性：旧 details、空 episode 和药学类别缺口已证实并定点修复。** 其他真实拒绝（fallback、日期、P/E、no_action_reason）与书面契约一致。药学 `entry_kind` 是必要临床语义而非内部执行字段，首答和修复 Schema 一致；没有发现为通过而放宽安全校验的依据。
5. **局部错误隔离：本轮未发生大规模成功稿隔离。** 第一次 Pharmacy 的非目标字段保留可验；Chair 在 JSON 完成前失败，没有可供安全隔离的完整候选。不能宣称局部错误永远不会造成整稿损失。
6. **下游重复推理：存在风险，未证明因果。** 各专科收到原始 P 和必要的上游意见；实际输出重复描述其他专科内容。输入重复是否无用途、是否导致 Chair 重复输出均为 **UNKNOWN**。
7. **程序可确定操作：VERIFIED（当前实现范围）。** REF/RX/S ID、action 身份、日期 patch 合并、usage 结算、审核稿件配对和发布状态均由 Runtime 完成；没有新增预算 Agent。
8. **信息丢失：已交接对象范围内 VERIFIED 无差异。** 同一来源快照重算的下游 handoff 与规范输出一致；缺失角色和未生成 Chair 是显式未完成，不是静默丢字段。
9. **跨运行污染：VERIFIED（台账范围）。** 两次 input hash 相同但 run_id、source hash、逻辑/attempt ID 和目录独立；没有共享预算余额或旧审核稿配对。通用 Campaign 跨进程持久分配仍未实现。
10. **预算认知负担：VERIFIED。** 生产 Prompt/Schema 未增加预算字段；第二次 Prepare 的拒绝完全由 Runtime 产生，模型未被要求自行计算 token。

## 仍需处理的事项

- **P1**：Chair/Neurosurgery 等长重复输出与完整工作流失败仍未解决；最新预算修复后必须重新进行受控合成全流程，而不是直接上真实病例。
- **P1**：为“正文内引用与条目级来源绑定”补充可复现反例及接口审查；不得用关键词黑名单猜临床语义。空 episode 与非药物条目已分别用内容校验和显式语义分类处理，但仍需未来在线复验。
- **P2**：真实运行中的长重复内容增加下游噪声和资源消耗；先做固定回复/单因素实验，再决定是否改接口或 Prompt。
- **P2**：通用 Campaign 仍只保证单进程分配；跨进程持久化不是本轮两次受控运行的已验证能力。

最终工程结论：**真实运行已证明现有框架尚不能稳定完成合成 MDT 闭环。真实病例正式复验为 NOT RUN，准入条件未满足；医生临床验收为 NOT RUN / REQUIRES CLINICAL REVIEW。**
