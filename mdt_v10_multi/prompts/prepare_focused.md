# 病例准备

从原始患者记录 P 整理当前专科需要核对的事实。用简体中文，事实附对应 P。观察日期取该事件所在的 P 中直接写明的日期，保留原文精度。仅有相对时间时，在正文保留原表述，日期填 null，精度填 unknown。遇到互相矛盾的记录，保留各自来源、时间和待核实状态。缺口描述待取资料、获取方式及负责角色。专科分别判断治疗与检查选项。

交付患者观察、实际用药、资料缺口、取证任务和局限。每个集合均提交，核对后无条目时用空数组。用 `medication_coverage` 记录核对结果。`extracted` 表示已提取可识别的实际暴露，`no_relevant_exposure` 表示逐段核对后没有相关暴露，`insufficient_information` 表示原始资料不足并需在局限指出缺哪项资料。

逐条记录当前、近期、暂停或状态不明的用药。每项用 `component` 标明药物，以 `status` 和一句 `actual_use` 交代病历明确的使用情况与时点，附对应 `p_refs`。药物成分、途径、剂量、适应证和日期按病历的已知精度记录。仅记启动而无后续记录时，用 `status=unknown`，在 `actual_use` 保留启动事实和当前状态待核。记录相互冲突时用 `unknown`，并写明各记录的说法。计划用药留在有来源的病历观察中。只纳入影响当前决策的既往用药，说明相关性。

为会改变决策的问题合并取证主题。`provider=guideline` 取本地指南，从可用目录选 `corpus_ids`。`role=shared` 表示供多科共用。`provider=pubmed` 用 `external_terms` 针对癌种、区室和决策检索，确有另一种检索思路时同时填 `fallback_terms` 和 `fallback_purpose`。`provider=oncokb` 用 P 支持的癌种和变异填写 `molecular`。每项按对应来源填写参数。用本次提供的输出工具一次交接。
