# Version Diff：当前实现 → 拟议Contract

日期：2026-10-17。Contract：`TTBM-SYSTEMIC-THERAPY 1.0.0-draft.1`，仅文档。

## 1. Diff的比较对象

**Before**：本地分支`v9-langgraph-refactor`，HEAD `1f2edc572f272ecdd51826dc3b59577f08080b4b`，具体源码SHA256记录在[contract_manifest.json](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/contract_manifest.json)。AGENTS声明`v9.0.0-beta.3`，但主内科schema docstring仍标v7、主席Skill标9.0.0，未有本Contract版本。不能把这些标签当完整协议版本。

**After**：本次拟议行为Contract `1.0.0-draft.1`；拟议系统治疗payload `2.0.0`、provenance `2.0.0`、label结果 `2.0.0`、生产知识manifest `1.0.0`。**After未实现，不是当前程序已经具备的能力。**

应用release本次不变；此处major版本是新增明确协议的拟议版本，既有未版本化payload称V1/legacy仅用于适配讨论，不追认一个不存在的正式v1.0 release。

## 2. 行为Diff

| Diff ID | Before：已观察 | After：拟议规范 | 类型/影响 | Contract/验收 |
|---|---|---|---|---|
| VD-01 | 主内科先OncoKB→逐药CNS/PMID→方案指南 | 先本次问题/真实处方/方案指南，再有来源候选比较，按需分子/CNS/标签 | prompt行为改变；非单纯加文献，需病例回归 | CT-03/12；Case16/37 |
| VD-02 | 候选必须早于任何药物指南查询；候选来源又包括指南 | 允许无药名的疾病/线次检索；读到方案后带出处扩展候选 | 解除顺序歧义，保留禁止无来源任意搜药 | CT-12；新候选来源fixture |
| VD-03 | DailyMed metadata命中后success；详情失败/正文空仍return | 元数据/正文/章节覆盖分开；缺章修复或partial，受模式限制 | **工具语义不兼容修复**；旧consumer需升级，不能当纯additive | CT-06/07；空正文fixture |
| VD-04 | 首个SPL、章前1600字符；产品/途径和截断披露不足 | 校验药物/组合/途径/版本，完整块/表与continuation，truncated显式 | 检索/内容状态改变；并非工具替临床认证安全 | CT-06；产品/长表fixture |
| VD-05 | 纯中文tokens=[]，混合丢中文药名 | Unicode中文+药名别名/混淆约束；混合主体保留 | 检索排序改变；需明确gold passage验证 | CT-05；中文/混合fixture |
| VD-06 | 固定7行窗、仅完全相同range去重 | 合并邻接重叠、章节/完整表fetch，100行上限与continuation | 旧工具入口保留；排名/返回附加字段改变 | CT-05；全表/脚注fixture |
| VD-07 | verified、EBM、抽检可混在一起 | 物理回放/语义支持/病例适用三层分开；高影响claim逐条语义审计 | 审计策略改变；不自动把外推判禁用 | CT-08/15；Case20/21 |
| VD-08 | 大部分安全表达停在“参数未明确” | 已知标准/患者实值/日期分开；重要缺口有下一步和条件分支 | 输出完整性改变；不强制当前值或剂量存在 | CT-07/13；Case16/8 |
| VD-09 | 主席禁止新增SA外药，已有修订但偏数量/计数 | 保留边界；补决策槽位审阅和精确修订请求 | 补查触发改变，预算有界；不新建全面停机门 | CT-11/14；缺方案fixture |
| VD-10 | 库目录发现md，无hash/正式稿/OCR验收场景治理 | 固定manifest/块ID/hash/PDF页/版本，误入/摘要/草稿/未核OCR分开 | 资源/引用升级；旧未固定引用标legacy_unpinned | CT-04；hash/页码fixture |
| VD-11 | 暂存33PDF未被runtime注册 | 按已验收块注册医生库；list返回质量/时间/场景 | 资源增量；不无差别吞所有PDF | CT-04/05；资源清单核对 |
| VD-12 | prompt层可以要求只读本地，但无本次新模式 | 新evidence_policy＋manifest白名单；执行和replay都限制 | **工具权限行为改变**；模式明确、错误可处理 | CT-09；离线网络请求0 |
| VD-13 | CNS枚举high/medium/low/none，unknown/tool_error可能被压缩 | V2曝光证据状态和category分离，unknown用null而不是none | **Schema/语义不兼容**；V2独立模型，不静默投影V1 | CT-16；unknown fixture |
| VD-14 | 药名/自由文本，当前/历史/暂停可能混杂 | 当前处方与治疗时间轴；hold/stopped/unknown及日期/事实出处 | 新结构/行为；不能单凭末次单药推永久停其余 | CT-02/03；Case8 |
| VD-15 | 最终系统文本与全局treatment_options缺源option链接 | final systemic_assessment链接SA输出/revision/option；全局选项只引用相应ID | 一致性契约；新增成分回SA，修订不混旧引用 | CT-10/11/17；deep-copy/revision fixture |
| VD-16 | gate passed/引用数量容易被当质量代理 | 工程、物理回放、语义/适用性、临床完整性分别报告 | 评价口径改变，不改写历史结果 | CT-18/19/20；A–D固定变量 |

## 3. 结构Diff：精确增删与兼容风险

以下为设计Diff，不是当前已修改的Python代码。

### 3.1 主内科与最终报告

```diff
  # 现有V1/legacy读取保留
  recommended_systemic_drug: Optional[str]
  treatment_line: Optional[int]
  treatment_line_certainty: ...
  treatment_line_summary: str
  oncology_citations: List[CitedClaim]

+ # 独立V2 payload分发；新run通过显式开关进入
+ payload_version: Literal["2.0.0"]
+ contract_id: Literal["TTBM-SYSTEMIC-THERAPY"]
+ contract_version: str
+ systemic_assessment: SystemicAssessmentV1
+ cns_exposure_assessment: CnsExposureAssessmentV1
```

`SystemicAssessmentV1`是V2载荷内部首次定义的对象，不与旧PrimaryOncologyOutput的“V1”同义。顶层payload major用于reader选择，内部对象版本随manifest记录。

```text
systemic_assessment:
  assessment_version: "1.0.0"
  decision_context
  treatment_history[]
  current_regimen.components[]
  disease_compartments[]
  systemic_options[]
  eligibility_and_safety[]  # 用option_ids关联受影响方案
  monitoring_and_reassessment[]  # 用option_ids关联
  evidence_alignment[]  # 用claim_id关联
  decision_gaps[]
  coverage_review[]
```

最终报告也增加`payload_version/contract metadata/systemic_assessment`，以SA输出ID、revision和option_id关联来源；主席最终选择/优先级在已有结构中保留，新增`source_option_ids`作链接。现有`systemic_therapy_recommendation`文本与全局`treatment_options`保留展示兼容，不能独立产生一套不同组方。

**不删除**旧文件字段；**不承诺**旧Pydantic reader可解析所有V2。新字段在未启用V2时不要求旧run填；启用后遵守新bundle要求，允许每项not_applicable/unknown但需有相应解释/行动。

### 3.2 CNS unknown修正

```diff
- # 当前必填四值枚举；现有Skill还存在unknown/None指示冲突
- cns_penetrance_level: Literal["high", "medium", "low", "none"]

+ # V2独立对象；旧字段只在V1模型内保留
+ cns_exposure_assessment:
+   assessment_version: "1.0.0"
+   evidence_status: not_assessed | insufficient_evidence | supported
+   penetrance_category: high | medium | low | none | null
+   category_basis: null | source_explicit | agent_interpretation
+   evidence_ids: []
+   limitations: ...
```

`not_assessed/insufficient_evidence`时category必须null；`none`仅表示有直接相符负性依据的结论，不能由工具404/no_hits推导。`agent_interpretation`须给出处和解释，不硬编码用一个CSF/plasma数值统分所有药物。CNS临床疗效留在独立`evidence_alignment`/方案论证，不能由此category推导。

旧SI/审计若读取none时有风险判定，升级必须同步梳理consumer；不改既有真正临床不变量，只防止把未知误当负性证据。这一项不能仅加字段就宣布兼容。

### 3.3 标签工具

```diff
- status: success | no_hits | error
- safety_sections: dict[str,str]
- monitoring_labs: list[str]

+ result_version: "2.0.0"
+ identity: {input_name, canonical_name, product, route, jurisdiction, source_version, ...}
+ retrieval_status: content_available | partial_content | metadata_only | no_hits | error | blocked_by_policy
+ sections: [{section_id, raw_text, source_ref, truncated, continuation, ...}]
+ section_coverage: {...}
+ missing_sections: [...]
+ attempts: [...]
+ content_hash: ...
```

工具名称可以保留；请求可增加可选expected_route/产品/required_sections等，不改变现有按drug_name调用入口。消费者按result_version处理，legacy结果缺版本时按旧语义读但**不能据旧success自动认证安全正文完整**。旧citation replay原始结果保留；无法固定版本时标记legacy_unpinned，不用当前网页悄悄代替历史正文。

### 3.4 资源和引用

```diff
  corpus_id, path, line_range, tier_hit
+ provenance_version: "2.0.0"
+ document_id, source_sha256, source_version, published_at
+ pdf_pages, block_id, extraction_version, quality_status
+ table_context_refs, bbox_refs, truncated, continuation
```

字段在V2有明确状态；非PDF来源pdf_pages可为空并说明来源类型。V1的path/line继续供旧回放，不伪造历史PDF页/hash。CitedClaim最终深拷贝新增provenance，不只替换正文label。

### 3.5 运行上下文与state

```diff
+ # 拟议单一run context，初始化固定，不在并行SA里各自改
+ run_contract_context:
+   enabled: false  # 拟议V2开关初始值，当前代码尚无此实现
+   payload_version, contract_version
+   evidence_policy
+   allowed_manifest_ids, manifest_hashes
+   clinical_as_of, knowledge_cutoff
+   model_actual_id, prompt_hashes, schema_hashes
```

尽量复用现有`sa_outputs`携带bundle和revision，避免再造一份平行临床事实来源。若为dict新增state channel，采用显式merge reducer或保证协调器单写；不可operator.add(dict)。并行证据/统计按SA/调用ID分键，不用浅merge让不同专科覆盖对方嵌套内容。checkpoint带原context重入，不中途切换manifest。

## 4. 不在本次升级范围中的变化

- 不恢复V8入口/active_run_dir/session-index纵向注入。
- 不将癌种/基因映射为Python自动化疗处方；不把所有缺资料硬停机。
- 不让formatter补监测、剂量、排名、预后或中位OS。
- 不靠新增专科Agent/扩大工具预算/更换大模型掩盖当前检索和契约缺陷。
- 不把医生33PDF全集、患者文本和trace默认提交Git；不回写6月历史报告。
- 不因为本Contract标draft就触发额外临床审批UI或用户使用流程；这是开发审阅文档，用户明确要求先看Plan。

## 5. 发布与回退Diff

| 时点 | 真正发生的版本变化 | 必须保留 |
|---|---|---|
| 本次 | 增加4个文档/manifest；`1.0.0-draft.1` | 源码/Skill/schema原hash不变，应用release不变 |
| 工程实现完成 | 拟议`1.0.0-rc.1`＋V2消费者/工具与模式 | V1历史reader、开关、固定旧manifest、回归证据 |
| 病例/临床验收完成 | 拟议`1.0.0`并按范围启用 | 每例质量/新增风险、成本、局限、rollback组合 |
| 回退 | 新run切回V1路径/旧Skill和资源快照 | V2既有报告留原版本；旧reader不伪读，不删新审计证据 |

“关闭V2开关”不等于只回Python文件：Skill、schema、manifest/标签快照、模型配置和reader都要绑定已验收组合。后续每个PR应更新本Diff中相应行的`planned/implemented/validated`状态并列真实commit与结果；本版所有After项仍为planned。

## 6. 本次实际文件Diff

```diff
+ docs/v9/contracts/systemic_therapy_v1/PLAN.md
+ docs/v9/contracts/systemic_therapy_v1/CONTRACT.md
+ docs/v9/contracts/systemic_therapy_v1/VERSION_DIFF.md
+ docs/v9/contracts/systemic_therapy_v1/contract_manifest.json
  core/**                                  # 未改
  schemas/**                               # 未改
  skills_sa/**                             # 未改
  skills/universal_bm_mdt_skill/**          # 未改
  skills/clinical_evidence_retrieval/**      # 未改
  skills/molecular_evidence_tools/**         # 未改
```

这份设计Diff与Git实际diff不同：前者定义要实现的语义变化，后者在本次只有文档新增。实施时须同时审阅二者。
