# Case2 审计—修订回放：为何知道问题仍未修复

日期：2026-10-19。范围：`reliability-v1-case2-20261019-r3` 的已保存运行，不是重新调用模型，不是临床验收。运行代码为 engineering.7；后续 engineering.7.1 的工具兼容修复未对该病例重跑完整 MDT，不能把本次历史行为等同于补丁后的实际表现。

## 结论

问题说明和修订建议总体具体，而且实际进入了 SA 的 HumanMessage。不能归因为“没有告诉 SA 错在哪里”。实际混合了：SA 只完成部分要求、工具阅读契约容易误解、结构验收允许漏项、审计责任归属不稳定、引用回填覆盖临床修订，以及后期源修订预算耗尽。不能从黑盒记录判断模型心理上是否“不会改”；可确认的是它具体执行和遗漏了哪些动作。

## 实际修订链

- 第1轮定向修订：药学和分子病理各一次。
- 分子病理更新后触发药学上下文失效重审。
- 第2轮定向修订：仅分子病理。
- 分子病理再次更新后又触发药学上下文失效重审。
- 因而：定向修订计数是2轮；药学实际有初稿+3份更新，分子病理初稿+2份更新。药学后两次更新只是上下文同步，不应称为两次额外的定向缺陷修复。
- 随后4次报告草稿及Gate1审计；中间一次失败仲裁选择 revise_report，未再派原SA；最终预算耗尽停止。

## 逐项证据

| 对象 | 反馈是否明确 | 实际变化 | 未闭环部分 |
|---|---|---|---|
| 药学 | 首轮明确要求每个方案、三联各组件填写 evidence_support_matrix；核对成分/产品/途径/地区/章节/receipt；未核实义务降级；处理标签时点 | 首轮确实把多项 fulfilled 降成 partial_content/attempted_failed，补充美国静脉 trastuzumab-strf 与未知本地/皮下制剂区别，披露后续版本与相互作用未知 | 四份原始 Output 调用参数均没有 evidence_support_matrix 字段，解析后始终为0行。不是矩阵写出后被formatter丢失；schema default_factory=list 允许省略。全部药学修订未增加证据工具调用 |
| 分子病理第1轮 | 明确要求补指南支持，重新评估ER-/PR-/HER2+背景下ESR1/PIK3CA/AKT1/PTEN等是否优先 | 调目录、3次检索、3次passage工具；确实把广泛NGS/不适用检测从首要建议降为选择性考虑 | 6条新引用均没填handle/receipt，触发missing_execution_handle；用2025版本未充分处理时点 |
| 分子病理第2轮 | 明确要求列收据、逐条读原段、填handle/receipt；取不到则收窄结论 | 没有新增工具调用，直接提交修订；3条引用补入现有段落handle，降低推荐强度并披露非同期 | 最终仍有3条read_truncated_passage_then_cite_read_handle和1条missing_execution_handle。直接补搜索/段落句柄不等于完成要求的receipt正文读取 |
| 独立审计 | 多轮点名po_e01、po_e02、ns_indication_01；具体要求删“NCCN Category 2A-equivalent”、不把共识摘要标Oxford 1b、限制未定性占位的手术外推 | 指令会进入主席下一轮remediation_block，并非完全没传递 | 同一等级错误起初归orchestrator，最后归python；实际源claim来自primary-oncology-specialist。手术问题后来归神外，但已无普通SA修订预算 |

## 工程根因

### 1. 引用回填会恢复旧的临床内容，不止物理来源

当次冻结代码 `core/v9_orchestrator_graph.py::_restore_ref_citations_and_substitute`（约3750行）最终以 `deepcopy(ref_map[ref_id])` 重建整条claim，草稿中的claim文字和evidence_level修改被舍弃。

已用AST单独加载当次冻结代码的4个相关函数，构造“源claim/等级错误，草稿claim/等级已修正”的最小输入。输出恢复原claim和错误等级，且errors为空。复现文件位于本地trace目录的 `citation_restore_reproduction.json`。

这证明存在覆盖修正的确定性机制；没有捕获主席后处理前的原始结构化响应，因此不能断言主席每一轮都曾正确改写。实际可见的是po_e01在第1/2/4次审计仍有原等级错误，ns_indication_01四次仍为同一源claim。第3次不使用po_e01/po_e02，末轮重新选择后旧错误再次出现；不是全部未引用来源自动并回。

建议：拆分不可改写的来源摘录/物理provenance与可修订的report claim、支持关系及等级判断；由原SA修订源claim，或建立明确的派生claim/version关系。Python不自行做临床等级判断。

### 2. “返回结构化输出”不等于“本次修订通过”

药学matrix是默认空列表；SA completion验证结构成功，不逐项核对本次repair_instruction的完成情况。工作流扫描确实发现空矩阵，但前置主席选择继续条件性报告，未再次定向要求药学修复。上下文重审的消息只说replace entire review/new context hash，缺少逐条未完成缺陷列表。

建议：持久化finding_id、owner、目标字段、必需动作、验收条件；修订后对该问题标记resolved/unresolved/blocked。矩阵可填partial/unsupported/uncertain及下一步，不能因患者资料缺而省略；未修好保持未解决并交主席仲裁，不把结构成功当修复成功，也不把普通缺口升级成全局一键停机。

### 3. 第二次分子修订没有执行所需工具动作，且阅读接口给出混合信号

原passage响应正文约2.8–3.3k字符，hit只显示1400字符，嵌套hit提示truncated/read_instruction；顶层保留truncated=false。绑定器要求超过1400字符的来源先做fetch_evidence_receipt，再引用返回的read handle。修订消息要求读取，但SA只补了旧handle；不能说系统没有提供工具，也不能说它确实重新读过原文。

建议：使用一致、明确的preview/read_required语义和可直接执行的下一步参数；给每条缺陷附对应source handle；修订后校验实际read receipt。engineering.7.1已调整传输窗及部分读取兼容，完整Case2闭环效果仍待重跑，不能据本回放宣布修复。

### 4. 审计能指出错误，但修订归属和验收口径不稳定

证据等级和主张适用性属于临床语义，不应归python让它自行改判。现有路由只把major且owner以-specialist结尾的finding派SA；错误owner会直接进入主席改报告。后续正确归神外时又受到共享两轮预算限制。仲裁仍可选择revise_sa，本次实际选择revise_report；因此不是代码绝对不支持再次派SA。

审计自由文本EGR/SCR算式和Python逐claim指标多次不一致；如末轮文本称EGR=.667、SCR=.80，实际Python为1.0、.50。最终Gate使用程序指标，但自由文本仍进入下一轮修订反馈，容易误导。应只由程序生成汇总分数，审计输出逐claim判断和依据。

另有安全技能读取被运行allowlist阻止，返回tool_not_in_run_allowlist；这是审计执行环境问题，不能要求临床SA靠改文案解决。

建议：按source_agent与错误字段校验owner，区分来源语义/报告表达/物理引用；为正式审计源修订保留预算；重复失败时改变修复路径或记录外部阻塞，不能仅重复生成报告。

### 5. 临床时点和证据截止在本次反馈中混用

运行契约为clinical_as_of=null、knowledge_cutoff=2026-10-19。前置复核却把病历入院日2024-04-23当作必须取得同期标签/指南的边界。这确实识别了“不能伪称资料在当时已知”，但不能据此断言后续证据对当前回顾性讨论完全不可用。应先明确是重建2024当时决策，还是使用截至2026的知识回顾旧病例；随后统一SA与审计口径。这个边界不清造成部分修订转向增加限制/删减建议，而非补强实施证据。

## 本次交付与限制

只做本地trace回放、冻结函数的合成最小复现及本说明；没有修改runtime、重新跑API、提交或上传。私人逐消息提取文件在 `workspace/traces/evidence_reliability_20261019/case2/revision_replay_private.json`，包含原始病例和内部上下文，不进入公开文档。缺失的患者值和未取得的当地/历史标签不能靠prompt编造。
