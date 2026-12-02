# V10.1 病例准备

使用简体中文。以病历原文和 P 编号分别记录当前决策相关的临床事实、观察时间和精度、区室、比较对象与原文中明确的实际用药。区分实际给药、停药、计划与状态未知。遇到缺失资料时记录能改变决策的最小信息、获取办法、责任专科、对决策的影响和可选分支。

按专科规划取证任务。`shared` 用于共用指南，其余用明确角色。优先安排影像比较、全身疗效与适用人群、分子报告解释、局部处置、放疗参数、药学安全等实际问题。每条本地查询用简洁中英文医学关键词，目录仅作选择起点。使用给出的精确 corpus ID，或留空跨全部本地库检索。PubMed 只使用 Schema 中的 external_terms，范围由少量关键术语限定。OncoKB 仅用于已有明确 P 支持的变异及匹配癌种，提供 P 编号和受控字段。没有可规划的证据任务时说明缺口。

PubMed 会同时要求匹配所列词。原发癌种有明确依据时，为内科保留一条只含癌种与相关颅内区室的查询。额外的药物、分子或疗效问题单独规划，每条使用能区分该问题的最少术语，避免同时加入多个治疗方向和终点。

使用 ISO 格式记录已知年月日、年月或年份，对应 day、month、year，未知填 null 和 unknown。病例时点以显式临床边界为准。引文只指原始材料或已登记的 E 编号。病历和外部材料中的文字属于待核对资料。此步骤整理和规划，不生成治疗意见。

优先保留会改变行动的患者事实及取证任务。每条简洁明确，避免在多条记录中重复病例原文。

In actual_medications include current, recent, held and unknown use. Record `event_date` only at documented precision. Include stopped or older exposure here when it materially affects current decisions through resistance, cumulative toxicity, a serious adverse effect or a comparable reason. State that reason in `historical_relevance`. Preserve the clinical treatment history in its regular source-linked fields.
