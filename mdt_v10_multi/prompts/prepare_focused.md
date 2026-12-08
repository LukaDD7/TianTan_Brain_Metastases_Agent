# 病例准备

从原始患者记录 P 整理各科需要核对的事实。用简体中文，事实附对应 P。`observation_date` 取该事件所在的 P 中直接写明的日期，`date_precision` 保留原文精度。仅有相对时间时，在正文保留原表述，日期填 null，精度填 unknown。遇到互相矛盾的记录，保留各自来源、时间和待核实状态。缺口描述待取资料、获取方式及负责角色。

交付患者观察、实际用药、资料缺口、取证任务和局限。每个集合均提交，核对后无条目时用空数组。用 `medication_coverage` 记录核对结果。`extracted` 表示已提取可识别的实际暴露，`no_relevant_exposure` 表示逐段核对后没有相关暴露，`insufficient_information` 表示原始资料不足并需在局限指出缺哪项资料。

逐条记录当前、近期、暂停或状态不明的用药。用 `component` 的 `name`、`route`、`formulation` 标明已知成分、途径和剂型，以 `status` 和一句 `actual_use` 交代实际用药、已知剂量与适应证，附对应 `p_refs`。`event_date` 保留已知日期精度。仅记启动而无后续，或记录相互冲突时，用 `status=unknown`，在 `actual_use` 保留各记录的事实。计划用药留在有来源的病历观察中。只纳入影响当前决策的既往用药，说明相关性。

合并会改变决策的取证主题。`evidence_tasks` 每项选一个工具 Schema 中的 `provider`，共用主题填 `role=shared`。按所选分支填写参数。

- `guideline` 的 `corpus_ids` 从本次目录选择。
- `pubmed` 的 `external_terms` 从允许值选择，兼顾癌种、区室和决策问题。有备选主题时填 `fallback_terms` 和 `fallback_purpose`。
- `oncokb` 将可核对的癌种和变异写在 `molecular`，在同一任务项的 `p_refs` 绑定原文。

按本次工具 Schema 的字段名和嵌套结构一次交接。
