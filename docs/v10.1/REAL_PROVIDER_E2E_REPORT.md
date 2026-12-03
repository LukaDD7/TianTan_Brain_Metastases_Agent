# V10.1 真实 Boyue 合成病例端到端验收

## 结论

**两次真实 Provider 工作流均已实际执行并冻结，但完整 MDT 闭环未成功。** 两次都未生成合格 Chair 稿，Evidence Auditor 未执行，最终均为 `status=incomplete`、`review_status=not_generated`、`decision=null`、`clinical_approval=false`。这证明发布门会拒绝未经审核的综合决策，不证明临床工作流已经可用。

- Run 1：`workspace/traces/v10_1_real_synthetic_e2e/20261203T100446_ff6c529237b5`
- Run 2：`workspace/traces/v10_1_real_synthetic_e2e_second/20261203T102644_a470c819e9f7`
- 输入均为 `SYNTHETIC_MDT_CASE_001`，SHA-256 均为 `4d71c1a3762936731c2944c95fee028b6ebbc0a10f1ff540a96eeec5894d61d5`。
- Boyue `deepseek-v4.1-flash`，low reasoning，温度 0，生产 Prompt、请求级动态 Schema、正式 `run_mdt` Orchestrator；单请求 `max_tokens=32,768`。
- `external_tools=[]`，只有本地合成指南工具；两轮 `http_calls=0`。没有真实患者在线请求，也没有真实 PubMed/OncoKB/openFDA 等临床检索。
- 两次运行对应当时的未提交源码快照，source SHA 分别为 `417c546f…cdee`、`0ba55430…b7f7`。运行后修复只经离线验证，不回改这两份回执。

## 预算与实际消耗

| 项目 | Run 1 | Run 2 | 合计 |
|---|---:|---:|---:|
| 逻辑请求 | 14 | 11 | 25 |
| 传输 attempt / 保守物理名额 | 14 | 11 | 25 |
| 实际进入请求写入的 POST | 14 | 10 | 24 |
| HTTP 200 / 完整 usage | 14 / 14 | 10 / 10 | 24 / 24 |
| 确认输入 tokens | 79,065 | 65,869 | 144,934 |
| 确认输出 tokens | 145,974 | 125,059 | 271,033 |
| 确认 reasoning tokens | 21,310 | 21,440 | 42,750 |
| 确认总 tokens | 225,039 | 190,928 | 415,967 |
| estimated upper bound：输入 | 79,065 | 78,610 | 157,675 |
| estimated upper bound：输出 | 145,974 | 157,827 | 303,801 |
| 在线耗时，秒 | 714.733 | 689.224 | 1,403.958（约 23.40 分钟） |
| 传输重试 | 0 | 0 | 0 |

Run 2 的一次 TLS 失败停在 `CONNECTED`，没有 `REQUEST_WRITING`，不能算作已写 POST。冻结回执仍按当时实现把它的 12,741 输入估计和 32,768 输出预留保守列入 uncertain；最终代码已把这类确认未发送与真正 unknown 分开。两轮已发送请求均无 missing usage，最终无活动预留、无 `outcome_unknown=true` 请求。价格与货币成本均为 **UNKNOWN**。

第二次启动前，Preflight 明确列出九个必需阶段、三个条件阶段、21 个保守物理请求、860,000 输入和 688,128 输出预留；扣除第一次实际上界后的 Campaign 余量为 66 POST、1,420,935 输入、854,026 输出和 6,485.267 秒。两次实际及第二次授权包络均未超过本轮 2 次工作流、80 POST、1,500,000 输入、1,000,000 输出、120 分钟上限。没有第三次在线工作流。

## 必需角色实际执行结果

| Stage | Run 1 | Run 2 | 实际结果摘要 |
|---|---|---|---|
| Prepare | completed，1 请求 | **failed**，1 请求 | 第二次 fallback 目的/改写校验失败；恢复被已证实的预算重复预留缺陷拒绝 |
| Imaging | failed，2 请求 | completed，1 请求 | 第一次 malformed JSON 后，有效 specialty details 被旧 Validator 误拒；第二次首答接纳 |
| Primary Oncology | failed，2 请求 | completed，1 请求 | 第一次首答 32,768 截断、第二答日期错误；第二次 Schema 通过但有大量空/重复 episode |
| Molecular Pathology | failed，2 请求 | failed，1 请求 | 第一次两答均被同一 details 误拒；第二次 TLS 写前失败，未重试 |
| Neurosurgery | failed，2 请求 | failed，2 请求 | 两次首答均有无 P/E 的 assessment；两次重生成均 32,768 截断 |
| Radiation | failed，2 请求 | completed，2 请求 | 第一次 malformed JSON、第二答日期错误；第二次首答截断、重生成通过 |
| Oncology Pharmacy | completed，2 请求 | completed，1 请求 | 第一次日期定点修复成功；第二次首答通过。药学 checks 均保持 unreviewed |
| MDT Chair | failed，1 请求 | failed，2 请求 | 两次首答均 32,768 截断；Run 1 恢复池耗尽，Run 2 恢复实际发出但内容契约失败 |
| Evidence Auditor | not_attempted | not_attempted | 没有可审核主席稿；未生成空 findings 或虚构独审 |
| pharmacy_delta / revise / re_review | 未触发 | 未触发 | 无有效 Chair 稿，条件路径不执行 |

“执行入口被调用”和“角色完成”分开计数。六专科、主席和独审**没有完整完成**，两次均未达到 L5。

## 实际输出与失败定位

完整合成 Prompt、动态 Schema、脱敏 POST body、Provider envelope、原始函数参数、usage、候选、修复、引用绑定和交接均保留在上述 run 目录。`receipts/real_synthetic_wire_shape.json` 只保留结构性统计，不替代原始材料。

- **Chair 截断不是“整份报告字段太多”的直接证据。** 两次首答分别输出 37,806 和 36,046 个 wire 字符；两者都只在首个 `current_status.statement` 内形成超长重复文本，没有完成后续结构。Run 1 的 32,768 输出中 reasoning=6,935、text=25,832；Run 2 为 reasoning=2,384、text=30,383。第二次恢复有 2 条 current status、8 条 timeline、9 条 uncertainty，但 actions 为空且未给 `no_action_reason`，Runtime 正确拒绝。
- **长重复不是只靠提高上限就能解决。** Neurosurgery 和 Radiation 的截断回复也主要停在单个 statement；Primary/Neurosurgery/Radiation 出现大量重复 80 字符块。生产输出能力被完整保留，仍发生 6 次 `finish_reason=length`。这属于真实模型输出/指令遵循问题；是否由 Schema 形态或 Provider 解码策略造成仍为 **UNKNOWN**，没有凭 token 数武断归因。
- **Prepare 第二次失败有双重原因。** 首答的 `evidence_tasks/4/fallback_terms` 缺医学目的且不是有效改写，是模型语义/契约错误；随后 `BudgetExhausted: output_tokens=6706` 是已复现的 Runtime 预算缺陷。两者不能混为同一个模型失败。
- **Prepare 联合绑定问题未复现。** Run 1 Prepare 首答完成；Run 2 是不同 fallback 错误。不能据两次样本宣称旧问题永久消失。
- **Pharmacy 未发生输出截断。** Run 1 为 4,008 输出并经 358 输出的两字段修复；Run 2 为 2,775 输出、首答通过。

## 交接、身份与发布审计

主 Agent 的独立本地重算保存在 `receipts/real_synthetic_chain_audit.json`，覆盖：

1. 每个逻辑 ID 和 attempt ID 唯一；每个 attempt 有 dispatch 前预留记录。
2. 保存的 POST body hash/fingerprint、实际动态 Schema、强制函数名、Prompt 分离视图和 max_tokens 与调用台账一致。
3. Provider envelope、finish reason 和 usage 与相应逻辑请求一致；无响应的 TLS 调用不伪造 envelope。
4. 已完成专科的 output hash 与 `RoleExecutionRecord` 一致；以同一 REF/RX 快照重算后，下游实际 `upstream_opinions` 与规范输出一致。
5. 两次均无外部 HTTP，最终无活动预算预留，全局上界与结算台账一致。
6. 两次均无 Chair draft、无审核配对、无综合 decision；最终 report 没有冒充已审核报告。

因此，**在已接纳专科输出到下游视图这一段，没有审计器可证实的信息丢失、错误对象替换或跨运行污染。** 这不等于模型写入的临床语义正确，也不覆盖未生成 Chair 后的审核链。

## 分层验收

| Level | 结论 | 证据与限制 |
|---|---|---|
| L0 Provider 通信 | **VERIFIED（24 次实际 POST）** | 均 HTTP 200；另有 1 次写前 TLS 失败 |
| L1 结构化输出 | **IMPLEMENTED BUT NOT FULLY VERIFIED** | 多角色成功，但 malformed JSON、截断和空内容语义失败仍存在 |
| L2 Runtime 校验 | **IMPLEMENTED BUT NOT FULLY VERIFIED** | 成功与拒绝路径均真实发生；运行后两处修复只离线复验 |
| L3 引用/对象身份 | **VERIFIED（已产生的对象范围）** | 请求身份、输出 hash、REF/RX 快照一致；没有 Chair/审核对象可验 |
| L4 跨阶段交接 | **IMPLEMENTED BUT NOT FULLY VERIFIED** | 已有专科到下游一致；必需角色缺失使完整交接未成立 |
| L5 全部必需工作流 | **NOT RUN（完整闭环未达成）** | 各阶段入口有执行记录，但 Chair 失败、独审未执行；不是“未发起工作流” |
| L6 审核与发布 | **VERIFIED（拒绝发布）；独审 NOT RUN** | `not_generated`、`decision=null`、未临床批准 |

合成临床内容一致性：**REQUIRES CLINICAL REVIEW**。真实医生临床验收：**NOT RUN**。工程台账完整不等于临床决策有效。

## 运行后定点修复及其验证边界

1. `SpecialistAssessment.check_applicability` 现接受非空 `specialty_details`，消除 Prompt 与 Validator 的矛盾。第一次 Imaging 第二答固定重放由旧拒绝变为 completed，4 个病灶及 statement 原样保留；空 details 仍拒绝。第二次 Imaging/Molecular 结果不能用来证明 Molecular 修复，因为 Molecular 第二次没有取得模型回复。
2. 恢复预留不再同时作为“新增请求”和“完整剩余池”重复计算。真实第二次 Prepare 的 6,706 缺口有最小离线反例，修复后同一配置允许预留；未做第三次在线验证。
3. 已确认写前失败在结算时释放；真正 unknown、已写失败及响应缺 usage 继续保守占用。第二次冻结回执保持原样。
4. 第一轮独立审查发现的 Provider 注入绕过、released 预留复活、逻辑下游预留不足、governed 工具配额和条件阶段恢复计量均已修复并纳入回归。
5. 最终独立审查发现下游输入仍沿用旧 `LIMITS`、条件 revise/re_review 规划重复占用恢复池、空 treatment episode 可完成，以及非药物信息类别可生成药学目标。当前代码分别统一输入预留、按共享恢复池规划条件路径、拒绝无临床内容或只有空白文本的 episode，并要求药学模型显式区分 `medication` 与 `information_gap`；缺口只进入 limitations，不生成药物 target。
6. 第二次 Primary 冻结首答中的 24 个空 episode 已被当前重放拒绝；第一次 Pharmacy 冻结修复稿经明确语义标注后只生成 3 个药物目标并保留 12 个信息缺口。条件路径的 1024/1536 两个输出边界均完成顺序离线派发和结算。见 `receipts/real_synthetic_final_review_replay.json`。该药学标注是合成对照，不是临床验收。
7. 新 governed manifest 保存逐文件源码 SHA-256；两次历史运行没有该清单，不能倒推出精确旧源码。
8. 定点复核发现验收脚本仍使用历史累计 cap；当前 `main()` 与测试共用 `acceptance_config`，未来首/次配置均通过纯内存 Preflight，且保留 131,072 输入和 32,768 输出能力。第二次仍按第一次最终上界接受 Campaign 拒绝；该配置同步没有启动第三次工作流。

这些修复的工程状态为 **IMPLEMENTED BUT NOT FULLY VERIFIED（最新组合未经真实 Provider 全工作流复验）**。真实 E2E 本身为 **VERIFIED（已运行且未闭环）**。当前不具备直接进入真实病例正式复验的工程条件；至少需要新一轮授权下的合成全流程复验，并保留独审与安全发布门。
