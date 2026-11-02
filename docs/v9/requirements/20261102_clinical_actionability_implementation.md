# 临床行动性改进：实施与验证记录

日期：2026-11-02。需求登记提交：`2a9f68f`，见同目录`20261102_clinical_actionability.md`。

## 实施范围

- 影像SA：承认报告的比较观察，保留日期及区室；将变化事实与正式进展/治疗后改变解释分开。
- 原发肿瘤SA（默认及V2）：先给已有结论与最小补充任务；主动检索最相关方案的疗效时长，比较本人经过与匹配人群，区分PFS/CNS-PFS/DOR/OS、暴露时长及局部治疗影响。使用已有字段和引用，不引入新的临床规则引擎。
- 分子SA：控制时长差不能推导额外负向突变；检测与实际进展情境、样本及改变决策的用途关联。
- 药学SA：已观察疗效与下一周期给药资格分开，患者缺数据与外部标签缺证据分开。
- 主席及审计：结论先行，集中缺口，审阅时长证据适用性及不当推断；通过已有修订链路处理，不增加全局硬门，不让formatter产生临床解释。

## 真实工具探针发现的取证障碍

注册V2 SA已能自主调用目录、PubMed搜索及PMID精读，但精读与搜索共用的解析器只返回前1200字符。所选CNS研究的结果段落在此之后，导致SA诚实地报告没有可用数值，无法完成需求。

修复保持工具公开参数不变：搜索仍返回紧凑`abstract_snippet`，增加是否截断/是否有摘要的标记；按PMID精读返回完整PubMed `abstract`及保留原label/category的`abstract_sections`。用XML itertext保留行内标签中的文字及其后内容，避免终点或数值丢失。完整摘要不冒充论文全文；无摘要保持空，不生成医学结论。原有证据策略与网络权限不变。

## 离线验证

最终回归：672 passed，1 skipped。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  tests/unit nodes/*/tests/unit \
  skills_orchestrator/triage_skill/tests/unit skills_sa/*/tests/unit \
  skills/universal_bm_mdt_skill/tests/test_format_report.py \
  skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py \
  skills/evidence_reliability/tests/unit
```

新增回归覆盖：1200字符之后的结果、内嵌XML中的终点及未达到中位数、原始人群限制、搜索紧凑输出及无摘要情形。已有结构、引用回放、状态、formatter、预后与证据可靠性测试一并通过。检查默认/V2注册prompt均实际装载新协议；未以关键词匹配测试宣称临床行为通过。

## 真实模型验证范围

本地忽略目录：`workspace/traces/clinical_actionability_20261102/`。输入为无患者身份的合成场景，研究资料由真实PubMed工具取得。模型回包为`gpt-6-luna-2026-09-22`。

- 五个单次注册prompt/生产schema探针：先前PR后影像恶化、神经轴获益而安全数据缺失、同次混合变化、时长与研究对照、毒性停药并非PFS事件。逐份人工读输出；前四个一次通过结构解析，毒性反例出现一个悬空gap引用，保留原失败后让模型完整修订一次，结构通过且临床边界仍保留。这不是5/5首次结构成功。
- 观察到：承认已报告的增多增大并按时间演变组织；保留脊髓/椎管缩小及症状获益；混合变化不自动判全身失败；约11个月事件跨度不冒充精确PFS；约6个月因毒性停药不被认定为PFS或额外突变证据。clinical_as_of保持null。数值摘要截断时不补造置信区间。
- 另外执行注册V2 SA的真实DeepAgent工具循环，使用相同合成时长问题，自主检索而非向模型提示答案。修复前记录见`agent_loop_before_full_abstract.json`；修复后记录见`agent_loop.json`。工具循环的具体结果以下节为准。

单次探针不测试自主检索、完整主席合稿或独立审计；单个SA工具循环也不等于完整MDT。没有重跑原10例，没有医生复验，不能宣称整批临床验收通过。原始探针和trace不提交Git。

## 完整摘要修复后的工具循环

注册V2 SA在43.01秒内完成：`list_evidence_corpora → pubmed_search_skill → pubmed_fetch_pmids_skill → PrimaryOncologyOutputV2`。3次证据工具调用，结构解析成功，无错误；自主选择PMID 30059262、29293889。

与修复前同一合成问题对照：修复前SA因摘要截断而保留“未提供完整数值”；修复后读取完整结果，引用CNS-PFS 11.7个月、CNS DOR 8.9个月，以及另一研究DOR/CNS-PFS未达到中位数的结果。人工将这些数值对照本次真实工具返回核验，保留人群、终点、成熟度及适用限制。没有把未达到中位数改成任意月份，没有据此推断患者额外负向突变或自动换药，clinical_as_of仍为null。

这个前后对照检验的是取证出口修复，不是新旧prompt质量的因果比较。完整10例合稿的篇幅、临床行动性及独立审计闭环仍待后续整批重跑/医生复验。
