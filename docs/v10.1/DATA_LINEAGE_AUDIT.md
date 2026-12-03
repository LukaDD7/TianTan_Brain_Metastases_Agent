# 病例、来源与决策的数据血缘

**VERIFIED（两次完整离线编排）。** 以 `SYNTHETIC_MDT_CASE_001` 的实际 POST 为消费者端，对照生产者落盘的完整对象。普通分支核对 81 个交接，药学增量分支核对 95 个。每条边保存生产者、消费者、源对象摘要和实际投影摘要。窗口裁剪、字段投影和引用重命名均会改变摘要；验收程序解码引用后逐字段比较。模型资料均为虚构，临床引用的支持力度仍须独立审核。[逐边校验](../../scripts/v10_1_workflow_audit.py) · [双分支回执](receipts/workflow_synthetic_20261203.json)

| 对象 | 原始来源 | 模型表示 | Runtime 表示与变换 | 持久化与下游消费者 | 问题、限制或实测结果 |
|---|---|---|---|---|---|
| 患者事实 | 病例原始 UTF-8 字节 | 八段 `P0001–P0008` 与原文；Prepare 可返回带 P 的摘要 | `parse_source_spans` 保留字符起止；`PatientFinding` 增加日期、精度和确定性；取证任务在下游的 prepared 副本中移除 | `sources/patient.json` → 所有角色 → 报告 patient_sources；Prepare 原输出单独保存 | 每段能按原文切片还原。局部修复和报告受限路径均保留 P；模型提取的摘要可能有遗漏 |
| 影像发现 | P0004 既往照射，P0005 两处虚构影像观察 | 影像科给解释和带 P 的病灶观察，其他角色见 S 标注的整项 | `ImagingLesion` 保留 statement、部位、外观、日期和 certainty；下游通过 source_id 关联原项 | `roles/imaging/output.json` → 两局部专科、药师、主席、独审 → JSON、Markdown | 修复前 Markdown 会漏病灶陈述及不确定性。两种 Markdown 均展示“性质待定”和相应确定性 |
| 病理 / 分子结果 | P0002 原发部位合成标记 Q7，颅内未取材 | `specialty_details.results` 保留标本、结果状态、P；下游附 S | `MolecularResult`；按规范对象保留原陈述，投影去掉空值 | `roles/molecular_pathology/output.json` → 局部两科、药师、主席、独审 | `S009` 解析至该标本结果；绑定只能证明取自该条，不能证明颅内病灶具有相同标记 |
| 六科意见 | 每科独立回答 + 本次可见 P/E | 上游记录携带 role、execution_status、opinion、完整性及 S；失败科有具名记录 | `SpecialistRun` 保存原意见，`LocalReferences.specialist_view` 附语义对象标签；程序把正式来源路径藏在映射中 | `roles/<role>/{output,record}.json` → 允许的后继专科、主席、独审；原件保留在科研稿 | 主席实收六份不同意见；注入失败后该科为 `opinion=null`。隔离只传告知，限制默认发布 |
| 外部证据 | 本地虚构语料的实际目录、检索、读取和回执 | E、标题、类型、日期、实际原文窗口及窗口定位 | `RunEvidence` 去重登记；`view` 仅投影共享、本科或可见上游引用；`freeze` 固定主席起始证据集 | `sources/evidence.json` 与 `sources/retrieval.json` → 各科视图、主席和独审 | 放疗读 E0002，药师可见的上游未引用它，故药师只见 E0001；主席、独审各见两项。绝对文件路径现留规范层 |
| 用药事件 | Prepare / 原发肿瘤 / 药师采集的实际用药记录 | 药品、途径、剂型、日期、状态、P 及各来源 role | `MedicationUse → MedicationReport`；按成分身份、给药信息、日期及无日期既往用药标志分组；保留相矛盾的报告 | 三个角色输出及 `roles/oncology_pharmacy/reconciliation.json` → 药学核对、主席和独审 | Cloudsail/P0003 有三方报告，含服用和暂停；原先药师补充只在上游缺失时合并，现能传到后继 |
| 药学目标和核对 | 上述 episode、拟议组分、组合或操作 | 本次 RX 紧邻对象；增量请求有旧 RX 释义，可写域仅含新目标 | `PharmacyTarget、PharmacyCheck`；`complete_checks` 为缺项生成 unreviewed，冲突降至 conditional；限制项可随兼容范围继承 | 药学 output、reconciliation、delta 原件 → 主席/重审/科研稿 | RX001 为 Cloudsail，RX002 为药师新增 Paperfold/P0007；增量 RX003 指 Inkwing 的 A2。改组分或撤回须重新核对范围 |
| 专科建议及主席行动 | `ActionProposal`、专科来源和主席选择 | `actions` 含任务、条件、来源、临时 `action_key`，主席另交 S 对应的采纳/纠正意见 | `CandidateRecovery` 解析，`MDTAction` 获正式身份并绑定药学状态；依赖失败和来源不足可隔离或限制 | 科室输出、`drafts/initial.json`、`drafts/revision.json` → delta、独审、两种报告 | Inkwing/A2 在科研稿保留，默认报告只出 A1。模型引用一个存在的 P 不证明该 P 支持其建议 |
| 行动身份 | 同一份主席提交中的描述性 key；修订时有原稿 | 首答 `map`；原行动的请求标签可供修订/独审选择 | `_action_bindings` 分配 A1；保留原行动身份，追加占新号，不复用同一修订的已撤回编号 | `roles/orchestrator/{provider_outputs,output}.json`、修订编辑与两版稿 → 时序/缺口/药学/审阅 | 替换可保留 A2，故仅比 A2 不能证明药学组分相同。撤 A2 增 A3 的正向/负向继承分别有反例 |
| 时序/决策缺口 | 主席提出的行动依赖 | `sequence.action_refs` / 缺口引用同一提交的 key 或修订范围内标签 | `SequenceStep.action_ids`；`revision_problems` 定位受撤回行动影响的原依赖，最终 `validate_draft_structure` 检查活跃集合 | 草稿、修订及 selected report → 发布 | `map → A1`；未改时序逐字段相等；撤回需处理关联节点。部分行动受限时默认隐藏综合时序 |
| 修订目标 | 原稿对象 + 初审认为可修的 finding | `T<nonce>.D001` 等 target_id、F001、理由、替换；追加 target_id 为空，撤回 replacement 为空 | 建独立本次 map，把标签映回原索引；`apply_revision` 在原稿的副本上合并，整稿复验后才接纳 | `roles/revise/references.json`、`drafts/{initial,revision_edits,revision}.json` → 重审 | 修订仅改 current_status；场景中其他字段完整相等。修稿验证失败或重审失败仍有初稿/初审 |
| 独审 finding | Auditor 收到特定稿件、来源、六科意见，与重审时的原稿/编辑 | 当前对象标签，重审原稿 `prior.`，原问题 F001；已解决条目须点名 | `Run.audit` 将输出绑定到 `ReviewRecord`，复核来源问题的作用域、药学确认资格及旧问题闭合。原答与有效审阅分存 | `roles/{evidence_auditor,re_review}/output.json`；`drafts/{initial_review,revision_review}.json` → 修订/选稿/门禁 | 初审目标 current_status/0，重审 resolved_prior_findings=[0]。失败时 findings=null；成功无新增可为 [] |
| 发布状态 | 选定稿、对应审阅、缺科、隔离、证据和药学范围 | 不由模型填写 | `audit_matches → finalize → restrict_actions / publish_specialist`；`MDTReport` 与科研稿分别渲染，最终写台账 | `report.{json,md}`、`drafts/research_review.{json,md}`、`execution.json` → 默认读者和授权研究人员 | 已修复重审失败时研究稿误附未选编辑及历史药学核对误挂。`reviewed`、`restricted` 和 `clinical_approval=false` 可同时成立 |

## 引用的生命周期

- **P/E** 在单次运行内分配；阶段允许值由本次实际请求的 patient_spans 和 evidence 重建。相同的 P/E 字面量可在其他病例指向不同对象。证据窗口去重、单次 Run 缓存和角色授权发生在同一个证据注册表中；输入、读取回执和实际投影分别有摘要。[证据注册表](../../mdt_v10_multi/evidence.py) · [本次来源域](../../mdt_v10_multi/contract.py)
- **S/RX** 根据当前上游和目标列表构造。`S002 → specialists/imaging/assessment/0`，`S003 → specialists/imaging/specialty_details/lesions/0` 是该夹具的两个不同对象。对象先隔离、再对接纳列表编号；编号随可见集合改变。`references.json` 保存运行、输入、各科输出摘要和反向映射。`RequestContract.rx` 取可写列表。`checks_view` 对未绑定目标显式标记状态。[投影与绑定](../../mdt_v10_multi/interface.py) · [药学范围](../../mdt_v10_multi/pharmacy.py)
- **F、行动和原稿目标** 都受产生它的稿件约束。原稿顺序改变时按所附 target_id 映回快照中的原索引；原标签集不齐或重复会被拒绝。`Run.audit_matches` 同时核对 run、稿件摘要、审阅 stage/状态、审阅对象摘要和完成调用的索引。有效来源、行动存在和时序闭合可由程序验证；真正的治疗依据、适用性和优先级仍须由专科、主席、独审及医生判断。[身份适配](../../mdt_v10_multi/recovery.py) · [修订与依赖](../../mdt_v10_multi/decision.py) · [配对与门禁](../../mdt_v10_multi/pipeline.py)

## 可重算的不变量

| 不变量 | 生产检查 | 验收方式 |
|---|---|---|
| 源 P 切片对应原输入，交接包含准确的可见 E 原文、出版日期和窗口 | `parse_source_spans、Run.context、RunEvidence.view、evidence_handoff` | 两份 trace 全部阶段反查；篡改 evidence 元数据或删去可见 E 会触发验收失败 |
| 移除坏建议后，被保留的独立来源和条目仍完整；坏核心来源阻止采纳 | `CandidateRecovery._scope / _isolate / retain_original_after_failed_patch` | 截断、401、读取中断、错误函数、来源错误的阶段出口与科研原件分别核查 |
| 所有 S、RX、F、原行动标签与接收方看到的对象配对 | `LocalReferences、RequestContract、CandidateRecovery._decode` | 反解出完整意见、药物和稿件，与原件比较；修改 prior 内容、错配编辑、漏 RX 或引入悬空行动均拒收 |
| 新行动身份唯一、依赖只指向有效行动、非目标字段保留 | `_action_bindings、apply_revision、validate_draft_structure` | 普通与增量运行比对原修两稿；另测撤回、替换、追加、整段时序编辑 |
| 同一次审阅只能证明本次稿件；失败运行不能继承成功状态 | `audit_matches、revise_once、finalize` | 复用同一适配器跑 A/B，替换证据和病例、回送 A 的函数名及审阅；B 的默认 decision 为空，旧审阅在发起重审前被拒绝 |
| 内存、落盘报告和默认展示对应同一选稿 | `Run.write、finalize、render_markdown` | 从 JSON 回算规范摘要与内存/台账一致，再检查实际 Markdown 的确定性、审阅状态、行动与核对归属 |

上述验收逐字段覆盖这份夹具的正常/增量交接，故障运行另测失效后的状态。任意模型可生成的内容是否都有医学上正确的来源，为 **UNKNOWN**。[血缘反例](../../mdt_v10_multi/tests/test_workflow_lineage.py) · [跨运行与故障反例](../../mdt_v10_multi/tests/test_workflow_failures.py) · [轨迹篡改反例](../../mdt_v10_multi/tests/test_workflow_trace.py)
