# 药学协作契约：实际实施与验收记录

日期：2026-10-18。契约`TTBM-MDT-PHARMACY 1.0.0-rc.1`，内部工程迭代`rc1.engineering.3`，最终报告payload `3.0.0`。工程候选版已实现；临床验收未完成。未commit、push或部署。

## 版本与变更管理

先冻结本次修改前的dirty working tree及三份设计文档hash，再修改runtime。基线HEAD为`1f2edc572f272ecdd51826dc3b59577f08080b4b`，分支为`v9-langgraph-refactor`；基线包含上一轮RC1未提交修改，不能直接拿HEAD diff充当本次diff。

`ALGORITHM_CONTRACT.md`、`VERSION_SEMANTICS_DIFF.md`、`IMPLEMENTATION_PLAN.md`及原contract_manifest保持编码前内容。诊断后的执行细化写入`ALGORITHM_CLARIFICATIONS.md`，保留失败测试与失败病例，不改写历史结果。文件before/after hash、范围限定patch和测试证据见`implementation_manifest.json`。

| 项 | 实际After及兼容范围 |
|---|---|
| 默认流程 | 不启用药学V3；CLI显式`--pharmacy-review-v1`才加入新阶段，同时启用systemic V2 |
| 版本语义 | 最终payload升3.0.0；原发肿瘤输出仍为2.0.0；药学输出1.0.0；应用release不变 |
| 输入与复用 | 原病历与全部最新临床输出绑定hash；执行器填写实际输入身份；任一上游内容/revision或病历改变即失效 |
| 报告 | 分别保留systemic_assessment、pharmacy_assessment和workflow_validation，标明源output/revision；旧reader不把V3当V2 |
| 旧checkpoint | 不允许改变contract/evidence context后静默恢复；新模式使用新thread |
| 全模式修复 | Gate 3总跑Python安全规则；所有专科修订必须有本轮新接受的结构输出。两项均不保留旧缺陷行为 |
| 普通质量缺口 | 送主席、源SA或报告层有限返修/警示仲裁；不新增Critical停机门 |

## 原因、实现与责任边界

| 核心问题 | 已实施的修复 | 仍需判断的边界 |
|---|---|---|
| 原发肿瘤SA包揽策略、药学与自评分 | 新增独立oncology-pharmacy-specialist，在临床Stage 2完成后逐方案审查；原发肿瘤SA继续负责疾病策略 | 增加角色不会自动保证专业性，需真实用药任务与医生评价 |
| Agent宣称缺失，原病历实际有记录 | 七类fact_checks强制覆盖，保留逐字原句；Python回查子串及已识别NEUT/ANC/PLT绝对单位候选 | 不是自由文本全量召回器，不判断历史值是否当前可给药，不把百分比当绝对值 |
| 自报取证/verified与实际执行不一致 | 执行器捕获run-scoped实际参数、结果及hash；claim绑定真实receipt；未知/伪造/跨run不能通过 | 物理回放不证明语义支持或患者适用性 |
| 有回执但挂错药、未命中被写成策略禁止 | 最终加入标签药物与任务名称对账、真实策略阻断证明、not_attempted及元数据不能履行正文义务 | 别名或联合协议对不上时产生澄清finding，由药学解释；不是自动医学裁决 |
| 结构通过被当作临床通过 | workflow validation独立输出且clinical_approval=False；Clinical Auditor另给类型化finding | Auditor质量仍依赖原病历、实际证据及模型能力 |
| 源取证缺陷都回主席改报告 | major源缺陷可先回对应SA；报告/展示缺陷走报告有限返修；预算耗尽进既有仲裁 | 本轮不承诺所有缺口都被自动补齐 |
| 修订复用缓存输出，未完成却盖新版本 | 新增fresh_structured_output，仅接受本轮新Output调用且通过结构工具确认的结果 | 本轮新输出也可能有临床错误 |
| Auditor空列表跳过Python安全检查 | 全模式始终运行run_safety_check，与语义违规合并，强严重度保留 | 不修改医学阈值，不把引用问题升格Critical |
| 大标签返回难读取 | run-local receipt reader支持分页及确切safety_sections章节，保留原始partial状态 | 原文或表格缺失仍是partial，不由读取器补造 |

## Contract到代码及验证的映射

| 不变量 | 实现位置 | 主要验证 |
|---|---|---|
| P-01/P-02 | core/sa_configs.py、core/v9_orchestrator_graph.py、core/v9_state.py | 注册/开关/reader单测，真实LangGraph+SQLite复用与刷新集成 |
| P-03/P-04 | schemas/pharmacy.py、schemas/v6_expert_schemas.py、药学review_contract.py、V3后处理 | 七类事实、option覆盖、源hash漂移、原始病历改变、独立深拷贝 |
| P-05/P-06 | workflow validation、ClinicalAuditorOutput、node_prepare_quality_repair、fresh_structured_output | 源/报告责任路由、预算、旧缓存与被拒Output、真实Azure同checkpoint两轮 |
| P-07/P-08 | core/evidence_receipts.py、core/evidence_policy.py、citation verifier、药学工具与验证器 | 真调用/异常/策略阻断回执、伪造/跨scope、精确恢复、partial/元数据/错药/错状态 |
| P-09/P-10 | fact_candidates、validate_review、已有evidence policy约束 | 原句、绝对单位候选、策略隔离、独立病例及既有RC1回归 |
| P-11/P-12 | node_gate_3、format_report.py、主席/Auditor/preflight Skills | 空/非Critical审计仍保留规则Critical；渲染不新增临床判断；现有formatter回归 |

新药学feature按develop-skill十步组织problem、boundary、contracts、tools、Skill、implementation、unit、integration、docs、registration。实际注册图导出为`runtime_graph.mmd`，含28个节点（包括start/end）。

## 测试证据

环境：本地conda `tiantan_mac`，`PYTHONPATH=.`。依赖精确版本及文件hash见manifest。所有私有运行产物保留在忽略目录`workspace/traces/pharmacy_contract_v1/`。

最终回归命令：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  tests/unit nodes/*/tests/unit skills_orchestrator/triage_skill/tests/unit \
  skills_sa/*/tests/unit skills/clinical_evidence_retrieval/tests/unit \
  skills/universal_bm_mdt_skill/tests/test_format_report.py \
  skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py \
  skills_sa/oncology_pharmacy_sa/tests/integration
```

结果：**632 passed, 2 skipped in 3.59s**。其中新增药学单测39项、真实graph/SQLite集成1项；覆盖AGENTS要求的graph review/state/formatter/prognosis检查。两项跳过是需显式启用的OncoKB live及药学live；药学live已另行真实执行。

`RUN_LIVE_PHARMACY=1`的最终合成病例真实Azure测试：**1 passed**（测试主体25.69秒，suite 28.73秒）。包含原始审查和病历改变后的同checkpoint修订，模型`gpt-5.4-nano-2026-03-17`，修订采用本轮新tool_calls，两次hash不同。合成病例没有实际抗肿瘤方案，因此只能证明执行/结构/新输出绑定，不能证明复杂用药质量。此后新增的错药及策略状态对账属于确定性验证器变更，以单测及真实病例状态回放验证，未冒称再次完整live。

develop-skill验证：**Gate 1—10 PASS，Tripwire B PASS，全部通过**。该脚本检查工程结构及测试入口，不等于临床验收。`git diff --check`通过；私密边界检查见manifest。

失败也保留：初次旧Gate 3数量断言；阻断/异常回执边界；缓存旧输出、报告finding路由、未取证/元数据义务；真实错药回执/错误策略状态，均先有失败记录再修复。未删除失败JUnit来制造全绿历史。

## 真实Case16：未完成的诊断运行

| 运行 | 观察与范围 | 结束状态 |
|---|---|---|
| 第一轮 | 药学schema/跨claim映射失败后空输出被程序抓住，主席触发修订；暴露模型手抄旧hash | 主动SIGINT，exit -2，693.9秒，无最终报告 |
| 第二轮 | 药学覆盖3个系统治疗option和7类事实，识别NEUT记录；经过修订实际调用3次标签查询，两种药返回正文/部分正文，另一药拼写与检索修复未完成 | 主席综合出现APITimeoutError并重试；为限制诊断消耗主动SIGINT，exit -2，1567.4秒，无最终报告 |

第二轮源码在启动时冻结，**不是最终源码的完整E2E**。启动后加入了新输出保护、章节阅读器、显式未取证/元数据/错药/策略状态验证及报告finding路由等边界修复；文件hash差异逐项记录在manifest。真实最终源码验证由上述回归、SQLite集成、Azure两轮测试和确定性状态回放分别提供，范围不能合并夸大。

第二轮冻结状态的最新药学输出已有3条药学claim。其最新修订在真实trace中确有新结构输出，另存fresh_output_posthoc.json。最终验证器对**该run checkpoint中的原始patient_input**做事后回放，得到5项问题：3类事实的引句不是原文子串、培美曲塞义务误挂卡铂回执、无策略阻断证明却声明blocked_by_policy。回放不改原run数据，也不替代真实补证。

API超时是本轮完整报告未完成的直接阻塞；其上游服务/网络/请求大小等深层原因尚未区分，不能归因为模型临床能力。现有SDK重试与node重试叠加导致等待较长，后续应增加总耗时/请求预算与可恢复运行监控；本轮未为此更改全局LLM传输策略。

## 剩余问题及可实施的后续验收

1. 药名仍可拼错且未命中后修复不足。用同一病例验证canonical名称、中文别名及允许来源的逐步检索；对地区说明书未覆盖明确保持未完成，不能把no_hits写成禁止或不存在。该工作要验证实际补查而不只扩prompt。
2. 原句对齐仍不稳定。当前程序能发现不匹配；下一步可给Agent按candidate ID选择原句的工具界面，减少复制改写，并用含日期/单位的真实病历覆盖测试。不能以增加regex宣称全量召回。
3. 方案/药学取证与最终报告之间的语义支持仍需独立Audit及医生盲评。先完成这一个新thread的完整MDT，再以既有两例做固定输入/证据版本对照，分别统计取证执行、错配、临床可实施性及耗时；当前没有提升率结论。
4. 记录中的血小板、肝肾功能、当前用药状态等真实缺失仍需临床补齐。系统不能用更多Agent替代未提供的患者资料。
5. 当前checkpoint序列化对新Pydantic类型有未来strict-msgpack兼容警告；现版本集成已通过，升级依赖前应显式维护允许类型及迁移测试。

这些未完成项不伪装为工程失败已修好，也不阻止保留审计结果。默认不开启V3；后续启用、回滚和比较均以显式flag、独立thread、输入/证据/源码指纹为准。
