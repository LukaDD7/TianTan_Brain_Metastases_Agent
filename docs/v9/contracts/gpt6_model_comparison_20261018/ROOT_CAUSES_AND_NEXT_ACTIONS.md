# 本轮确认的问题与下一步实施顺序

2026-10-18。此文件描述已回放的工程事实与拟议修复；本轮模型比较期间不修改这些规则。不能用“换了更强模型”替代来源与运行时问题排查。

| 已回放问题 | 核心原因 | 可实施改进 | 验收反例 |
|---|---|---|---|
| 新组卡铂取证被报药物不匹配 | obligation写“卡铂静脉输注”，精确别名表不识别此字符串；真实receipt的ingredient=CARBOPLATIN、route=intravenous，与目标一致 | schema分别存canonical ingredient、raw display name、route、regimen components；按结构化身份对账。未知名称进入needs_identity_review，不自动判错药；不能简单删词后把联合药混成单药 | “卡铂静脉输注”与carboplatin应可对账；培美曲塞挂卡铂回执必须仍报错；联合方案不能被单一药物完整覆盖 |
| 培美曲塞成功标签仍未有效回放 | 新组实际两次取得content_available及多个章节，但Agent先用normalize工具回执读章节，后又用unknown_required_section/duplicate_call_suppressed回执读章节，得到section_not_in_receipt | 提供按drug/tool/status检索真实receipt目录的工具；大结果明确返回原始receipt ID、available_sections和continuation；章节读取失败时给同药成功receipt候选，不能只给空section列表 | 已有成功标签时无需联网即可定位章节；normalize/失败/去重回执不能伪装标签正文；不跨病例/越policy读取 |
| Agent传dosage_and_administration被拒 | Agent使用openFDA字段别名，而工具只接受dosage_administration等规范名；unknown_required_section只返reason，缺有效值和逐项错误 | 工具schema用受控枚举/列表，明确本地reference；确定性映射已知同义字段并返回规范化信息；错误给allowed_sections与invalid_sections，SA执行修复 | 错拼和非法字段有清晰修复；不静默漏掉要求章节；工具contract与Skill示例一致 |
| 去重后正文回执更难找 | dedup返回TERMINAL告知重读历史，但不返回此前成功内容的可读取handle；新修订会面对长历史/不同receipt | 缓存同参数成功结果时返回原receipt ID与可用章节；保留dedup事件，正文读取不重复网络，不把抑制事件当证据 | 重复请求返回同一原回执而非新伪正文；失败请求与成功缓存区别明确 |
| KPS缺失泛化到所有域，甚至已确诊原发被警示“未明” | 程序按KPS单字段及整个missing_text的宽正则触发，统一前缀传播到全部治疗模块 | 按方案前提与决策域结构化缺项；保留ECOG/功能原句；确诊/待变异/待PD分别字段。GPA变量缺失仍不硬算 | ECOG有而KPS无不等于PS全未知；已确诊肺腺癌不被“需补病理分子结果”改写为原发不明 |
| 新组最终Gate1通过，但Gate2/3未执行，仲裁仍保存研究报告 | 图允许仲裁continue_with_warnings直达END，Gate3的“always runs”仅在该node被访问时成立；报告是research unresolved，不是安全通过 | 最终提交/研究报告落盘前运行同一份final report hash绑定的结构/规则审计；允许研究存档，但不冒充clinical pass；Critical语义问题与机械告警分别保留 | 每份报告有对应hash与审计时间；不能把旧draft gate复制到新draft；未执行明确null，不能写pass |
| 最终JSON事后SI-004/SI-007与语义审计结论不同 | 规则在包含病史、否定与条件句的全文JSON上匹配关键词；新报告同时写“尚未确证进展”“不自动加回卡铂”“不得据KRAS基因名用靶药” | 对结构化拟议action而非整个病史/引用正文作规则；显式polarity、intent、condition、既往失败事实；独立语义审计争议交主席/医生 | “不得使用TKI”不能当推荐TKI；写已失败后明确重用需仍报错；条件是否有依据保留独立核验 |
| 本地库命中少，药学专业细节来源不足 | 当前只26选页；长英文AND式检索失败；库并非完整给药协议/中国药品说明书 | 按全文库契约全页可读，词法+向量召回、相邻页/整表/原图阅读、失败改写；另补适用的本地药品说明书和联合方案协议 | 33/618覆盖与临床Recall@k分开；错误病种/仅摘要可见但不可冒充指南；全文RAG不替代缺失患者检验 |

## 回执证据

新组最终obl_carboplatin关联er_f567fba…，drug_label_lookup_skill实际请求carboplatin，identity.active_ingredients=[CARBOPLATIN]、route=intravenous。normalize("卡铂静脉输注")返回no_alias_match，而normalize("卡铂")返回carboplatin。因此这是名称归一误报，不是本轮实际错药。另一轮历史run中培美曲塞挂卡铂回执的真实错配仍应保留回归测试，不能混同。

新组成功培美曲塞回执er_48fcb…、er_9a4b740…均有content_available及dosage_administration、warnings_precautions等章节。SA实际fetch却引用normalize回执er_5f832…、早期参数错误回执er_239aa…和去重事件er_c47f95…；最后一个status=duplicate_call_suppressed。故“文献/标签本身没有正文”不是这个失败的完整归因，Agent未用对已有回执也是原因。卡瑞利珠单抗两次真正no_hits则是另一类资源缺口，不应通过重标状态伪造完成。

本地诊断位于candidate_6/finding_adjudication.json、label_call_outcomes.json、receipt_reader_observations.json、engineering_audit.json。它们证明身份/执行/结构，不等于药物临床适用性已验证。

## 顺序

先修工具契约、回执定位/去重返回及审计身份误报，再实施完整文献ACI与检索，并行由医生确认缺项分类与给药协议。每一类独立contract与回归对照；模型固定后比较知识库效果。当前未把这些建议混进模型对照代码。
