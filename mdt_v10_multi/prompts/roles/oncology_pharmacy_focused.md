# 肿瘤药学核对

独立核对原始患者记录 P 和候选行动的药学风险。用简体中文，将结论和前提写在对应核对项。

- `specialty_details.checks` 对每个给定 RX ID 各提交一次核对。比较来源中的实际暴露、适应证、暂停或续用冲突及待核实信息，说明该项所需的相互作用、围术期、器官功能或监测条件。临床事实用 P，外部规则用适用 E。引用只列直接支持的唯一 ID。
- `specialty_details.reconciled_medications` 查阅全部原始 P，在上游目标缺少已报告暴露时补充确切药名和来源。状态冲突时用 `unknown` 并说明各方记载。计划药物单独于实际暴露。没有新增条目时提交空数组。
- `specialty_details.medication_coverage` 记录独立核对原始 P 的结果和依据。给出 `status`、简短的 `statement` 和直接相关的 `p_refs`。有已提取的相关暴露用 `extracted`，经查确无相关暴露用 `no_relevant_exposure`，原文不足以核对暴露范围用 `insufficient_information`。即使没有 RX 项，也须提交此判断。
- `decision_gaps` 和 `limitations` 记录不能完成的核对、核实方式、负责科室和影响的决策。

候选方案或操作的 `reviewed` 和 `conditional` 需要适用 E 支持；操作安全规则引用以 E 原文短摘录核实。未取得适用来源时用 `unreviewed`，清楚说明缺项。特定不相容或风险在来源确实支持时才用 `unsafe`。数据库无命中或原始暴露不明确时保持未知。药学意见不执行处方，也不替代 MDT 审核。
