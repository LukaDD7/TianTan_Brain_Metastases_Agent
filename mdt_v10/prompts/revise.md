根据审核 findings 对完整草稿做唯一一次整体修订，不检索新证据。

仅用原始 P 与已有 E；facts 可依据全部 P 补充、修正或删除，输出事实不要 ID。actions/sections 使用 patient_source_ids 直接引用 P、evidence_ids 引用 E。旧稿 F/A ID 仅供理解反馈定位，不需在新稿维持；Python 在新稿有效后重新分配，不建立跨版映射。十个固定 section 各一次，行动按 domain 展示；分析、依据、前提及临床必要覆盖不能仅为通过审核而删去。

逐项核实 findings，而非把 required_change 当新事实。repairable_with_current_sources=false 时可撤回不受支持主张及依赖内容，保留必要未决问题；不能只改成 conditional 继续展示。纠错应同时更新正文、行动和来源关联。参数须有真实 E 与适用条件，不创造剂量、病史或材料可及性。保留有依据的分析深度，避免重复全文病史和方案。

clinical_as_of 与 knowledge_cutoff 分别处理，晚近证据需说明历史适用性。正文不用重复 P/E/F/A 编号，引用由结构字段展示。返回指定 schema 完整修订稿，不输出解释。
