# 最终独立审查发现的主 Agent 核实与处置

独立原文保存在 `INDEPENDENT_REVIEW_FINAL.md`。Reviewer 未修改文件、未联网；主 Agent 逐项复现后才修改代码。所有修复均为当前工作树的离线结果，两次真实 Boyue 运行保持原样，当前源码的在线全流程为 **NOT RUN**。

## P1-1：必需下游输入预留

**结论：已证实，已定点修复，离线 VERIFIED / 在线 NOT RUN。**

旧 `_downstream_need()` 在 governed 下使用旧 `LIMITS`，与实际 `input_limit()` 的上下文准入不一致。现统一使用 `config.input_limit(stage)`，Preflight 与运行期共用该函数。50,000 输入 cap 的反例由 feasible 变为明确 shortfall；充足预算下两个已结算上游之后，40,000 估计输入的必需 Imaging 仍可预留。为避免默认配置在首个 POST 前不可行，governed 默认输入包络调整为 1,500,000、总 tokens 为 1,700,000；这不扩大本轮已用完的在线授权，也不改写历史运行配置或回执。

第一次定点复核还发现验收脚本仍使用旧 cap。当前 `acceptance_config(second)` 是 `main()` 和测试的共同配置来源：未来首/次配置分别需要 1,172,736 / 1,412,736 输入，均 Preflight feasible；32,768 输出不变。第二次配置用第一次实际上界后的 Campaign 余量复验，1,420,000 申请不超过 1,420,935 余量；未来首跑更高时允许失败关闭。此处只验证配置，不启动第三次在线运行。

## P1-2：空治疗 episode

**结论：已证实，已定点修复，固定真实合成回复重放 VERIFIED / 在线 NOT RUN。**

`TreatmentEpisode` 现要求治疗线次、成分、实际给药日期、反应或停止原因至少一项有内容，文本字段先 `strip()`，因此空白线次、停止原因和日期也不能绕过。第二次 Primary 的冻结首答共 32 个 episodes，其中 24 个只有 P 引用；当前重放明确拒绝。具有治疗线次的合法条目及有效 components/responses 仍通过。重复但非空的模型内容仍属于语义质量风险，没有用 Runtime 猜测或自动删除临床记录。

## P1-3：非药物缺失项生成药学目标

**结论：已证实，已定点修复，离线 VERIFIED / 在线 NOT RUN。**

新增模型语义字段 `ReconciledMedication.entry_kind`，取值为 `medication` 或 `information_gap`。这是药学核对的任务语义，不是 Runtime ID 或预算字段。字段进入实际动态 Schema，首答必填；定点修复使用同一枚举且只修改该字段，其他有效内容保留。Runtime 对 `information_gap` 不生成 medication target，并将其原文类别和说明确定性保留到 limitations。

第一次 Pharmacy 的旧首答缺少新字段，当前重放拒绝；用已经定点修复的冻结 output 做明确语义标注后，15 项中 3 项药物暴露生成目标，12 项信息类别保留为缺口。这是合成离线构造对照，不是临床内容认可。旧记录仍保留原始 JSON；没有新字段的历史回复不得冒充当前 Schema 的已验证输入，精确旧行为只能由冻结运行与对应源码证据解释。

## P2-1：条件修订重复预留

**结论：已证实，已定点修复，离线 VERIFIED / 在线 NOT RUN。**

`can_reserve()` 与实际派发统一把 mandatory 和 conditional 分开：条件阶段是实际下游消耗，同时从共享 recovery 扣除，不再同时计入完整 downstream 和完整 recovery；恢复请求数不足仍拒绝。1,024 和 1,536 输出 cap、两个恢复请求的反例均按真实顺序完成 revise/re_review 两次离线预留与结算。时间预留同步扣除将消耗的条件恢复数。

## P2-2：未提交运行源码不可精确重建

**结论：历史缺口已证实；未来运行已增加逐文件指纹，离线 VERIFIED。历史精确源码 NOT IMPLEMENTED。**

新 governed `run_manifest.json` 保存运行相关的 `mdt_v10`/`mdt_v10_multi` Python、生产 Prompt 和指南 manifest 的相对路径与逐文件 SHA-256；聚合 `source_sha256` 由同一映射计算。两次历史运行仍只有聚合指纹，不能用新字段倒补；讨论包保留其原始产物及本轮最终提交快照，但不声称这就是当时精确源码。

## 安全与验证边界

- 审查范围内未发现 P0，不等于证明不存在 P0。
- 两次运行均未生成合格 Chair 稿，独审未执行；当前修复没有真实在线闭环验证。
- 所有模型输入仍是合成 fixture；复核和重放未发起任何 Provider 或外部临床请求。
- 预算失败仍只形成工程失败，不能变成临床否定；信息缺口不生成药物目标，也不等于药学安全清除。
- 当前修复组合、Chair—独审—修订—重审完整在线链路和真实病例正式复验均未运行；临床内容 **REQUIRES CLINICAL REVIEW**。

证据：`real_synthetic_final_review_replay.json`、410 项最终全量回归回执、`INDEPENDENT_REVIEW_RECHECK.md` 与 `INDEPENDENT_REVIEW_FINAL_CLOSURE.md`。最终 Reviewer 确认三个残余反例均关闭，未发现新的双计、少计或 Campaign 越界；实际在线生产能力仍为 NOT VERIFIED。
