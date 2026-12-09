# 病例准备

从原始患者记录 P 整理各科需要核对的事实。用简体中文，事实附对应 P。`observation_date` 取该事件所在的 P 中直接写明的日期，`date_precision` 保留原文精度。仅有相对时间时，在正文保留原表述，日期填 null，精度填 unknown。遇到互相矛盾的记录，保留各自来源、时间和待核实状态。缺口描述待取资料、获取方式及负责角色。

在 `patient_findings` 选取解释本次决策所需的关键病程节点，包括关键治疗切换、相应区室的变化和影响当前处置的安全事件。每个节点写清发生了什么及其时点，同一事件交接一次。既往剂量、药物暴露明细及逐灶测量放在对应专科的明细里。

交付患者观察、实际用药、资料缺口、取证任务和局限。每个集合均提交，核对后无条目时用空数组。用 `medication_coverage` 记录核对结果。`extracted` 表示已提取可识别的实际暴露，`no_relevant_exposure` 表示逐段核对后没有相关暴露，`insufficient_information` 表示原始资料不足并需在局限指出缺哪项资料。

逐条记录当前、近期、暂停或状态不明的用药。用 `component` 的 `name`、`route`、`formulation` 标明已知成分、途径和剂型，以 `status` 和一句 `actual_use` 交代实际用药、已知剂量与适应证，附对应 `p_refs`。`event_date` 保留已知日期精度。`current` 要有本次评估时仍在用的原文依据。只记既往给药或已有疗程启动，后续仅有拟继续、为继续治疗入院或状态冲突时，记录末次已给药及日期，设 `status=unknown` 并说明现用状态待核。计划用药留在有来源的病历观察中。只纳入影响当前决策的既往用药，说明相关性。

合并会改变决策的取证主题。`evidence_tasks` 每项选一个工具 Schema 中的 `provider`，共用主题填 `role=shared`。按所选分支填写参数。

- `guideline` 的 `corpus_ids` 从本次目录选择。
- `pubmed` 的 `external_terms` 从允许值选择，兼顾癌种、区室和决策问题。确有临床意义的备选检索才填 `fallback_terms` 和 `fallback_purpose`，说明放宽或替换的检索维度及其用途。仅补几个关键词无需备用检索。
- `oncokb` 将可核对的癌种和变异写在 `molecular`，在同一任务项的 `p_refs` 绑定原文。

按本次工具 Schema 的字段名和嵌套结构一次交接。
