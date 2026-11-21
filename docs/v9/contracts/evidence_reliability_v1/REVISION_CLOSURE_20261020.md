# 审计修订闭环补丁

日期：2026-10-20。依据 CASE2_REVISION_REPLAY_20261019；在现有未提交工程上增量实施，历史冻结源码与trace不变。

## 实施前约定

1. 引用回填保护执行来源和原始摘录；主席填写的非空claim和evidence_level保留，差异记录source_claim/source_evidence_level/source_claim_id。claim_id保持稳定，report_claim_revision_id单独标记修订版本。保留物理可追溯不表示改写后的语义通过审计。
2. 修订任务按finding_id、owner持久化，包含目标字段、动作、可机械验收条件、提交版本和未完成原因。机械条件通过只能进入awaiting_clinical_review；临床解决须独立审计明确逐问题确认，缺失确认不默认解决。
3. 审计对未改写的上游claim发现source_plan、missing_evidence或语义/适用性问题时，依据唯一source_agent纠正错误责任归属；歧义保留交主席。报告改写的问题仍由主席处理，物理显示问题仍由Python处理。
4. 总常规修订上限仍为2；启用药学工作流时前置复核最多花1轮，为正式审计保留1轮。结构崩溃修复和既有一次仲裁override边界保持。
5. 药学上下文更新仍携带未关闭任务。无checkpoint恢复也必须获得原修订指令与上一版输出。
6. 阅读统一公开read_required、truncated、next_read工具参数；不能绑定被总传输窗口省略的hit。读回执仅为实际可见窗口授权。
7. clinical_as_of是显式临床时点，knowledge_cutoff是证据截止；缺clinical_as_of不能以病历日期自动替代。所有SA、前置主席、总报告和审计收到同一时间说明。

普通未完成问题继续作为主席仲裁信号，不自动升级为结构失败或全局停机。此补丁的本地回归和历史回放不构成临床验收；完整病例运行另记录。

## 实施内容

- `core/revision_tracking.py`：任务登记、按新输出版本验收、逐option/联合方案组件矩阵覆盖、真实claim绑定检查、独立审计确认、责任归属对账。
- `core/v9_state.py`：显式dict merge的sa_revision_tasks和前置修订计数；任务不因completion gate清空本轮requests而丢失。
- `core/v9_orchestrator_graph.py`：前置/仲裁保留结构化修订要求；同一SA多个请求合并一次派发；无checkpoint及direct fallback也传递修订指令和旧输出；药学重审继续携带未关闭任务。
- 引用：源摘录、工具、参数、句柄、receipt、provenance、source_agent由缓存保护；临床claim/等级改写保留原claim_id，以report_claim_revision_id记录report_版本ID，并记录原claim/等级。不对改写自动作语义判断；未经使用的来源仍仅在证据池保留（v1）。legacy的二次merge也不得恢复旧claim；schema读写保留版本关系，claim内的REF也需替换。
- 审计：新增revision_resolutions，每个owner/finding_id显式给状态和依据；机械失败不能被直接标resolved。缺少逐问题确认仍保持开放。
- 责任对账：要求证据IDs完整、来源唯一、报告claim与等级未改写。即使误标citation_display，当结构化semantic_support为partial/unsupported时也应回源SA。纯显示/direct、报告改写、无来源或多来源歧义不猜归属。
- 药学：evidence_support_matrix增加可兼容的component_names；核对源option的确切drug_name。名称覆盖不等于各组件的临床证据充分，后者仍由审计判断。
- 无法取证时可撤回unsupported claim并删除全部结构化引用关联，机械检查只记withdrawn_claim_ids和待临床复核；悬空evidence_ids仍失败。失败查询、标签缺口、DDI unknown写入义务/限制等字段，不包装成正面CitedClaim。
- 阅读：统一read_required/truncated和可执行next_read；根句柄、被总窗口省略的hit、长PubMed等非hit工具正文也不能授权未显示全文。正文read句柄只绑定本次实际返回文字，并保留source_is_excerpt/continuation。
- 时间：同一temporal_context进入各SA、前置主席、失败仲裁、总报告与审计；不把clinical_as_of缺失转成病历入院日。
- 安全技能：审计器system prompt直接注入已登记的完整safety_invariants_audit_skill，保持原工具allowlist，无需放开主机文件访问；该文件加入源码fingerprint。

## 本地验证

2026-10-20全套定向工程测试：**718 passed, 1 skipped**，17.78秒。包含AGENTS.md要求的主席、formatter、state和GPA测试，以及全部tests/unit、node单元测试、triage/SA单元测试、完整PDF和证据可靠性测试。跳过项是既有测试；5条警告来自Swig类型的弃用提示。

新增19个合成闭环测试和3个真实Case2离线回放测试。离线回放确认：

1. 历史audit_po_e01/po_e02虽然被标成python/citation_display，仍根据partial语义判断及唯一来源退回primary oncology；神外问题保留源SA责任。
2. 历史药学三份“成功结构化修订”全部保持矩阵未完成，累计3次提交，不会按Output成功自动关闭。
3. 对真实源citation构造的工程修订能保留报告claim/等级，同时原有物理来源逐字段保持。

另通过LangGraph编译、严格工具schema转换及git diff --check。这里的“通过”仅指工程行为，不表示Case2治疗建议已获临床认证。

## 真实运行登记

病例与证据截止沿用历史Case2：独立病例、doctor-full-v1全库、pharmacy-review-v1、handoff v1、knowledge_cutoff=2026-10-19、clinical_as_of未设。使用新thread与独立SQLite目录，不恢复旧会话。

- r1：准备期间中止，53.0秒，无最终报告；随后修正历史错误kind归属的边界。执行回执标记源码变化，不用于效果结论。
- r2：准备期间中止，46.8秒，无最终报告，源码一致；随后补全非passage长正文的可见性校验。不用于效果结论。
- r3：859.0秒，在首份报告正式审计后主动中止，源码指纹一致，无最终报告。药学首稿已输出5行矩阵；第一轮前置修订保留了正式审计预算，正式审计实际派回第2轮源修订。但改写claim使用新ID造成审计混用源/报告ID、6条漏审，其EGR/SCR不能用于临床效果结论。随后修复为稳定claim_id＋独立report_claim_revision_id，并补足schema往返、claim内REF、撤回不支持声明的回归。
- r4：engineering.8完成1054.7秒完整运行，exit=0，源码指纹一致。常规修订2轮，其中前置1轮、正式审计源修订1轮；另1次失败仲裁选择带警示继续。任务最终2项resolved、20项unresolved，机械通过没有自动变成临床关闭。药学最终5行矩阵，曾因步数上限未取得fresh Output，后续上下文重审恢复有效输出；取证缺口仍保留。Gate1=false、Gate2/3=true；EGR=1.0、SCR=0.5833，最终仍漏2条逐claim判断。报告completion_status=research_report_saved_with_unresolved_gates，不是完整临床验收通过。产物仅保留在workspace/traces/revision_closure_20261020/case2_r4/；保存本轮源码副本（配置文件只留hash，不复制）。

不更改已冻结的历史contract/manifest/source diff。本补丁为rc1.engineering.8增量；contract1.1.0-rc.1、payload3.1.0、handoff1.0.0继续兼容，新增字段与解释性来源关系由独立版本清单记录。

后续rc1.engineering.8.1针对r4暴露的聚合ID/漏审增加一次有界补审，详见[AUDIT_IDENTITY_REPAIR_20261020.md](AUDIT_IDENTITY_REPAIR_20261020.md)。723项工程测试通过，真实定向补审补齐2条判断，但SCR仍为0.5833。不能据此宣称患者资料、药品标签或主张支持不足已经解决。
