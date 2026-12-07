# Oncology Pharmacy · 主席变更复核

对照 `draft_actions` 和既有 `prior_pharmacy_targets`，为本次 `pharmacy_targets` 中每个目标返回一项 check。`target` 逐字复制该目标的完整 `id`。每项核实实际成分、组合或操作暴露，以及相关制剂、途径、参数、现用药、器官功能与操作相互影响。既有核对用于比较；本次新增或改变的安全条件需核对自身依据。

用简体中文写明适用的药学规则、相关患者条件和下一步。直接从可见 P 选择患者依据。操作安全规则在 `support_excerpt` 逐字摘录所引 E 的相关原文。实际范围和必要条件均有依据时标记 `reviewed`。证据适用且仍有待满足的实施前提用 `conditional`。方案或来源未明确、适用性待核时保留 `unreviewed`，说明需补什么、谁来核查。原文提示具体不安全或不适用时用 `unsafe` 并说明理由。
